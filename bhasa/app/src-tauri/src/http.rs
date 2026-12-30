//! Native HTTP client for calls to the Omni host.
//!
//! The webview's own `fetch` would be a cross-origin request from `tauri://localhost`
//! (`http://tauri.localhost` on Windows), which a host refuses unless it widens its CORS
//! allowlist. Requests go through this command instead:
//! - `https://` anywhere, `http://` on loopback only, no credentials in the URL.
//! - Only the host's `/api/` surface.
//! - No redirects, so an `Authorization` header never reaches another origin.
//! - TLS is always verified, against the public roots and the roots the OS trusts.

use std::collections::HashMap;
use std::sync::OnceLock;
use std::time::Duration;

use base64::{engine::general_purpose::STANDARD, Engine};
use reqwest::{redirect::Policy, Client, Method};
use serde::{Deserialize, Serialize};
use url::Url;

use crate::host::validate_bridge_origin;

const DEFAULT_TIMEOUT_MS: u64 = 12_000;
const MIN_TIMEOUT_MS: u64 = 1_000;
const MAX_TIMEOUT_MS: u64 = 60_000;
const MAX_RESPONSE_BYTES: usize = 16 * 1024 * 1024;
const USER_AGENT: &str = concat!("bhasa-desktop/", env!("CARGO_PKG_VERSION"));

#[derive(Debug, Clone, Deserialize)]
pub struct FetchRequest {
    pub url: String,
    pub method: String,
    #[serde(default)]
    pub headers: HashMap<String, String>,
    pub body: Option<String>,
    pub timeout_ms: Option<u64>,
}

#[derive(Debug, Clone, Serialize)]
pub struct FetchResponse {
    pub status: u16,
    pub headers: HashMap<String, String>,
    /// Base64, because pack audio is binary.
    pub body_base64: String,
}

fn validate_request_url(raw: &str) -> Result<Url, String> {
    // Scheme, loopback and embedded-credential rules are the same as for a bridge origin.
    validate_bridge_origin(raw)?;
    let url = Url::parse(raw.trim()).map_err(|_| "Invalid request URL".to_string())?;
    if !url.path().starts_with("/api/") {
        return Err("Only the host's /api/ paths can be requested".into());
    }
    Ok(url)
}

fn client() -> Result<&'static Client, String> {
    static CLIENT: OnceLock<Client> = OnceLock::new();
    if let Some(client) = CLIENT.get() {
        return Ok(client);
    }
    let built = Client::builder()
        .use_rustls_tls()
        .redirect(Policy::none())
        .user_agent(USER_AGENT)
        .build()
        .map_err(|_| "Could not start the HTTP client".to_string())?;
    Ok(CLIENT.get_or_init(|| built))
}

pub async fn execute(req: FetchRequest) -> Result<FetchResponse, String> {
    let url = validate_request_url(&req.url)?;
    let method = Method::from_bytes(req.method.to_ascii_uppercase().as_bytes())
        .map_err(|_| "Invalid HTTP method".to_string())?;
    let timeout = req
        .timeout_ms
        .unwrap_or(DEFAULT_TIMEOUT_MS)
        .clamp(MIN_TIMEOUT_MS, MAX_TIMEOUT_MS);

    let mut builder = client()?
        .request(method, url)
        .timeout(Duration::from_millis(timeout));
    for (name, value) in &req.headers {
        builder = builder.header(name, value);
    }
    if let Some(body) = req.body {
        builder = builder.body(body);
    }

    // Errors are fixed strings: a reqwest error prints the URL.
    let mut response = builder
        .send()
        .await
        .map_err(|_| "Host request failed".to_string())?;
    let status = response.status().as_u16();
    let headers = response
        .headers()
        .iter()
        .filter_map(|(k, v)| Some((k.as_str().to_string(), v.to_str().ok()?.to_string())))
        .collect();

    let mut body = Vec::new();
    while let Some(chunk) = response
        .chunk()
        .await
        .map_err(|_| "Could not read the host response".to_string())?
    {
        if body.len() + chunk.len() > MAX_RESPONSE_BYTES {
            return Err("Host response is too large".into());
        }
        body.extend_from_slice(&chunk);
    }

    Ok(FetchResponse {
        status,
        headers,
        body_base64: STANDARD.encode(body),
    })
}

#[tauri::command]
pub async fn bhasa_fetch(req: FetchRequest) -> Result<FetchResponse, String> {
    execute(req).await
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    fn get(url: String) -> FetchRequest {
        FetchRequest {
            url,
            method: "GET".into(),
            headers: HashMap::new(),
            body: None,
            timeout_ms: Some(5_000),
        }
    }

    /// Answer one request with `reply`; resolves to what the client sent.
    async fn serve_once(reply: Vec<u8>) -> (String, tokio::task::JoinHandle<String>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let origin = format!("http://{}", listener.local_addr().unwrap());
        let seen = tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut buf = [0u8; 4096];
            let read = socket.read(&mut buf).await.unwrap();
            socket.write_all(&reply).await.unwrap();
            String::from_utf8_lossy(&buf[..read]).into_owned()
        });
        (origin, seen)
    }

    #[test]
    fn allows_only_api_paths_on_https_or_loopback() {
        assert!(validate_request_url("https://omni.example.test/api/bhasa/packs?x=1").is_ok());
        assert!(validate_request_url("http://127.0.0.1:8765/api/whoami").is_ok());
        for bad in [
            "http://omni.example.test/api/whoami",
            "https://omni.example.test/mcp",
            "https://omni.example.test/api/../mcp",
            "file:///api/whoami",
        ] {
            assert!(
                validate_request_url(bad).is_err(),
                "expected error for {bad}"
            );
        }
    }

    #[tokio::test]
    async fn returns_binary_bodies_intact_and_sends_no_origin() {
        let bytes = [0u8, 159, 146, 150, 255];
        let mut reply =
            b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\n".to_vec();
        reply.extend_from_slice(&bytes);
        let (origin, seen) = serve_once(reply).await;

        let mut req = get(format!("{origin}/api/bhasa/packs/ja/assets/a.wav"));
        req.headers
            .insert("Authorization".into(), "Bearer test-token".into());
        let response = execute(req).await.unwrap();

        assert_eq!(STANDARD.decode(response.body_base64).unwrap(), bytes);
        let sent = seen.await.unwrap().to_ascii_lowercase();
        assert!(sent.contains("authorization: bearer test-token"));
        assert!(!sent.contains("\norigin:"), "{sent}");
    }

    #[tokio::test]
    async fn does_not_follow_redirects() {
        let reply = b"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:9/api/x\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
        let (origin, _seen) = serve_once(reply.to_vec()).await;
        let response = execute(get(format!("{origin}/api/whoami"))).await.unwrap();
        assert_eq!(response.status, 302);
    }

    /// Against a real host: `BHASA_E2E_BRIDGE`, `_USER` and `_PASSWORD`, then `-- --ignored`.
    #[tokio::test]
    #[ignore = "needs a running Omni host with a test account"]
    async fn signs_in_to_a_host() {
        let var = |name: &str| std::env::var(name).expect(name);
        let origin = var("BHASA_E2E_BRIDGE");
        let mut login = get(format!("{origin}/api/auth/login"));
        login.method = "POST".into();
        login
            .headers
            .insert("Content-Type".into(), "application/json".into());
        login.body = Some(
            serde_json::json!({
                "username": var("BHASA_E2E_USER"),
                "password": var("BHASA_E2E_PASSWORD"),
                "device": "Bhasa test",
            })
            .to_string(),
        );
        let response = execute(login).await.unwrap();
        assert_eq!(response.status, 200);
        let body: serde_json::Value =
            serde_json::from_slice(&STANDARD.decode(response.body_base64).unwrap()).unwrap();

        let mut packs = get(format!("{origin}/api/bhasa/packs"));
        let token = body["credential"].as_str().expect("credential");
        packs
            .headers
            .insert("Authorization".into(), format!("Bearer {token}"));
        assert_eq!(execute(packs).await.unwrap().status, 200);
    }
}
