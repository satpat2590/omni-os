//! Pinned private-CA LAN HTTPS transport for Omni Desktop.
//!
//! Security model:
//! - Rejects every URL scheme except `https` and loopback-only `http`.
//! - Rejects embedded URL credentials (`user:pass@host`).
//! - Disables HTTP redirects so `Authorization` headers never leak across hosts.
//! - When `ca_fingerprint` is supplied for an `https` request, verifies the CA
//!   certificate's SHA-256 digest in constant time (`subtle::ConstantTimeEq`)
//!   before trusting ONLY that verified CA certificate as the root on the
//!   `reqwest::Client` (`tls_built_in_root_certs(false)`).
//! - API requests NEVER disable TLS verification. The only unverified fetch is
//!   an isolated bootstrap GET of `/.well-known/atma/ca.pem` (sending zero user
//!   headers, zero credentials, and zero redirects) when a pinned CA is not yet
//!   cached locally, and its PEM payload is rejected unless its SHA-256 matches
//!   the pinned fingerprint in constant time.

use std::collections::{hash_map::Entry, HashMap};
use std::fs;
use std::io::Write;
use std::net::IpAddr;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::Duration;

use reqwest::header::{HeaderMap, HeaderName, HeaderValue, USER_AGENT};
use reqwest::redirect::Policy;
use reqwest::{Certificate, Client, Method};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use subtle::ConstantTimeEq;
use tauri::{AppHandle, Manager, State};
use url::{Host, Url};

const DEFAULT_TIMEOUT_MS: u64 = 20_000;
const MIN_TIMEOUT_MS: u64 = 1_000;
const MAX_TIMEOUT_MS: u64 = 120_000;
const MAX_CA_PEM_BYTES: usize = 64 * 1024;
const MAX_RESPONSE_BYTES: usize = 16 * 1024 * 1024;
const OMNI_USER_AGENT: &str = concat!("omni-desktop/", env!("CARGO_PKG_VERSION"));

static TMP_COUNTER: AtomicU64 = AtomicU64::new(0);

#[derive(Debug, Clone, Deserialize)]
pub struct LanFetchRequest {
    pub url: String,
    pub method: String,
    #[serde(default)]
    pub headers: HashMap<String, String>,
    #[serde(default)]
    pub body: Option<String>,
    #[serde(default)]
    pub ca_fingerprint: Option<String>,
    #[serde(default)]
    pub ca_pem: Option<String>,
    #[serde(default)]
    pub timeout_ms: Option<u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct LanFetchResponse {
    pub status: u16,
    pub headers: HashMap<String, String>,
    pub body: String,
}

/// Returns true iff the parsed URL host points to the local loopback interface.
pub fn is_loopback_host(url: &Url) -> bool {
    match url.host() {
        Some(Host::Domain(domain)) => domain.eq_ignore_ascii_case("localhost"),
        Some(Host::Ipv4(addr)) => IpAddr::V4(addr).is_loopback(),
        Some(Host::Ipv6(addr)) => IpAddr::V6(addr).is_loopback(),
        None => false,
    }
}

/// Validate a base bridge URL stored in a host profile or passed to the launcher.
pub fn validate_bridge_url(raw: &str) -> Result<String, String> {
    let trimmed = raw.trim();
    let parsed = Url::parse(trimmed).map_err(|_| "Invalid host URL".to_string())?;
    enforce_transport_policy(&parsed)?;
    if parsed.query().is_some() || parsed.fragment().is_some() {
        return Err("Host bridge URL must not include a query string or fragment".into());
    }
    Ok(parsed.as_str().trim_end_matches('/').to_string())
}

/// Validate an API request URL for `lan_fetch`.
pub fn validate_request_url(raw: &str) -> Result<Url, String> {
    let parsed = Url::parse(raw.trim()).map_err(|_| "Invalid request URL".to_string())?;
    enforce_transport_policy(&parsed)?;
    if parsed.fragment().is_some() {
        return Err("Request URL must not include a fragment".into());
    }
    Ok(parsed)
}

fn enforce_transport_policy(parsed: &Url) -> Result<(), String> {
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err("URLs must not contain embedded credentials".into());
    }
    if parsed.host().is_none() {
        return Err("URL must include a hostname".into());
    }
    match parsed.scheme() {
        "https" => Ok(()),
        "http" => {
            if is_loopback_host(parsed) {
                Ok(())
            } else {
                Err("Plain HTTP is only allowed for loopback hosts (localhost, 127.0.0.1, ::1); use HTTPS for remote hosts".into())
            }
        }
        other => Err(format!(
            "Unsupported URL scheme '{other}'; only https and loopback http are permitted"
        )),
    }
}

/// Parse a SHA-256 fingerprint string (`SHA256:AA:BB:...` or 64 hex chars) into 32 raw bytes.
pub fn normalize_fingerprint(raw: &str) -> Result<[u8; 32], String> {
    let trimmed = raw.trim();
    let without_prefix = if trimmed.len() >= 7 && trimmed[..7].eq_ignore_ascii_case("SHA256:") {
        &trimmed[7..]
    } else {
        trimmed
    };
    let hex_only: String = without_prefix
        .chars()
        .filter(|c| *c != ':' && !c.is_ascii_whitespace())
        .collect();
    if hex_only.len() != 64 || !hex_only.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(
            "Invalid CA fingerprint: expected SHA256 followed by 64 hexadecimal characters".into(),
        );
    }
    let mut digest = [0u8; 32];
    for (idx, slot) in digest.iter_mut().enumerate() {
        let pair = &hex_only[idx * 2..idx * 2 + 2];
        *slot = u8::from_str_radix(pair, 16).map_err(|_| "Invalid hexadecimal fingerprint")?;
    }
    Ok(digest)
}

/// Format a 32-byte SHA-256 digest into canonical `SHA256:AA:BB:...` form.
pub fn format_fingerprint(digest: &[u8; 32]) -> String {
    let mut out = String::with_capacity(7 + 32 * 3 - 1);
    out.push_str("SHA256:");
    for (i, byte) in digest.iter().enumerate() {
        if i > 0 {
            out.push(':');
        }
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{byte:02X}");
    }
    out
}

/// Lowercase 64-char hex digest used as the cached CA filename (`<sha256>.pem`).
pub fn fingerprint_hex(digest: &[u8; 32]) -> String {
    let mut out = String::with_capacity(64);
    for byte in digest {
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{byte:02x}");
    }
    out
}

/// Extract DER bytes from a PEM `CERTIFICATE` block and compute its SHA-256 digest.
pub fn pem_cert_sha256(pem_text: &str) -> Result<[u8; 32], String> {
    if pem_text.len() > MAX_CA_PEM_BYTES {
        return Err("CA PEM exceeds maximum allowed size".into());
    }
    let parsed =
        pem::parse(pem_text.trim()).map_err(|_| "Invalid PEM certificate encoding".to_string())?;
    if parsed.tag() != "CERTIFICATE" {
        return Err(format!(
            "Expected PEM CERTIFICATE block, found '{}'",
            parsed.tag()
        ));
    }
    if parsed.contents().is_empty() {
        return Err("PEM CERTIFICATE block is empty".into());
    }
    let hash = Sha256::digest(parsed.contents());
    let mut out = [0u8; 32];
    out.copy_from_slice(&hash);
    Ok(out)
}

/// Constant-time comparison of two SHA-256 digests.
pub fn fingerprints_match(actual: &[u8; 32], expected: &[u8; 32]) -> bool {
    bool::from(actual.ct_eq(expected))
}

/// Verify a candidate PEM certificate against an expected SHA-256 digest using
/// constant-time comparison.
pub fn verify_pem_against_fingerprint(pem_text: &str, expected: &[u8; 32]) -> Result<(), String> {
    let actual = pem_cert_sha256(pem_text)?;
    if !fingerprints_match(&actual, expected) {
        return Err("Bridge CA certificate does not match the pinned SHA-256 fingerprint".into());
    }
    Ok(())
}

/// Ensure directory exists with private (0700 on Unix) permissions.
pub fn ensure_private_dir(dir: &Path) -> Result<(), String> {
    fs::create_dir_all(dir).map_err(|e| format!("Failed to create config directory: {e}"))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(dir, fs::Permissions::from_mode(0o700));
    }
    Ok(())
}

/// Atomically write a private file via temp-file + fsync + rename in the same directory.
pub fn atomic_write_private(path: &Path, bytes: &[u8]) -> Result<(), String> {
    let parent = path
        .parent()
        .ok_or_else(|| "Target file has no parent directory".to_string())?;
    ensure_private_dir(parent)?;

    let seq = TMP_COUNTER.fetch_add(1, Ordering::Relaxed);
    let file_name = path.file_name().and_then(|n| n.to_str()).unwrap_or("tmp");
    let tmp_path = parent.join(format!(".{file_name}.tmp.{}.{seq}", std::process::id()));

    let write_res = (|| -> Result<(), String> {
        let mut opts = fs::OpenOptions::new();
        opts.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            opts.mode(0o600);
        }
        let mut file = opts
            .open(&tmp_path)
            .map_err(|e| format!("Failed to create temporary file: {e}"))?;
        file.write_all(bytes)
            .map_err(|e| format!("Failed to write temporary file: {e}"))?;
        file.sync_all()
            .map_err(|e| format!("Failed to sync temporary file: {e}"))?;
        Ok(())
    })();

    if let Err(err) = write_res {
        let _ = fs::remove_file(&tmp_path);
        return Err(err);
    }

    if let Err(err) = fs::rename(&tmp_path, path) {
        let _ = fs::remove_file(&tmp_path);
        return Err(format!("Failed to finalize atomic write: {err}"));
    }

    Ok(())
}

pub fn cached_ca_path(config_dir: &Path, expected: &[u8; 32]) -> PathBuf {
    config_dir
        .join("trusted_cas")
        .join(format!("{}.pem", fingerprint_hex(expected)))
}

/// Resolve a verified CA PEM from provided PEM or on-disk cache without hitting the network.
pub fn resolve_local_verified_ca(
    config_dir: &Path,
    expected: &[u8; 32],
    provided_pem: Option<&str>,
) -> Result<Option<String>, String> {
    let cache_path = cached_ca_path(config_dir, expected);

    if let Some(pem_text) = provided_pem.map(str::trim).filter(|s| !s.is_empty()) {
        verify_pem_against_fingerprint(pem_text, expected)?;
        atomic_write_private(&cache_path, pem_text.as_bytes())?;
        return Ok(Some(pem_text.to_string()));
    }

    if cache_path.is_file() {
        let cached = fs::read_to_string(&cache_path)
            .map_err(|e| format!("Failed to read cached CA certificate: {e}"))?;
        if verify_pem_against_fingerprint(&cached, expected).is_ok() {
            return Ok(Some(cached));
        }
        // Cached file was corrupted or tampered with; drop it before re-bootstrapping.
        let _ = fs::remove_file(&cache_path);
    }

    Ok(None)
}

/// Read a response body incrementally, aborting as soon as the byte cap is exceeded.
///
/// Checking only after `Response::bytes()` would allocate the entire body first; a
/// malicious or misbehaving endpoint could force the desktop process to buffer an
/// unbounded response before the cap is enforced.
async fn read_limited_body(
    mut response: reqwest::Response,
    limit: usize,
    too_large: &str,
    read_error: &str,
) -> Result<Vec<u8>, String> {
    if let Some(declared) = response.content_length() {
        if declared > limit as u64 {
            return Err(too_large.to_string());
        }
    }
    let mut body = Vec::new();
    while let Some(chunk) = response
        .chunk()
        .await
        .map_err(|e| format!("{read_error}: {e}"))?
    {
        if body.len().saturating_add(chunk.len()) > limit {
            return Err(too_large.to_string());
        }
        body.extend_from_slice(&chunk);
    }
    Ok(body)
}

/// Download `/.well-known/atma/ca.pem` from the bridge origin and verify its SHA-256
/// digest in constant time before trusting or caching it.
///
/// This bootstrap request sends ZERO user headers, ZERO credentials, and disables
/// redirects. No API request ever uses an unverified client.
async fn bootstrap_and_verify_ca(
    origin: &Url,
    expected: &[u8; 32],
    config_dir: &Path,
    timeout: Duration,
) -> Result<String, String> {
    let mut ca_url = origin.clone();
    ca_url.set_path("/.well-known/atma/ca.pem");
    ca_url.set_query(None);
    ca_url.set_fragment(None);

    let bootstrap_client = Client::builder()
        .use_rustls_tls()
        .danger_accept_invalid_certs(true)
        .redirect(Policy::none())
        .timeout(timeout)
        .build()
        .map_err(|e| format!("Failed to initialize CA bootstrap client: {e}"))?;

    let response = bootstrap_client
        .get(ca_url)
        .header(USER_AGENT, OMNI_USER_AGENT)
        .send()
        .await
        .map_err(|e| format!("Failed to fetch bridge private CA: {e}"))?;

    if !response.status().is_success() {
        return Err(format!(
            "Bridge did not serve /.well-known/atma/ca.pem (HTTP {})",
            response.status().as_u16()
        ));
    }

    let bytes = read_limited_body(
        response,
        MAX_CA_PEM_BYTES,
        "Bridge CA certificate response exceeded maximum size",
        "Failed to read bridge CA certificate",
    )
    .await?;
    let pem_text = String::from_utf8(bytes)
        .map_err(|_| "Bridge CA certificate was not valid UTF-8 PEM".to_string())?;

    verify_pem_against_fingerprint(&pem_text, expected)?;
    let cache_path = cached_ca_path(config_dir, expected);
    atomic_write_private(&cache_path, pem_text.as_bytes())?;
    Ok(pem_text)
}

/// One connection pool per trust policy. None uses system roots. A pin trusts only
/// that CA, even if another profile connects to the same host with a different pin.
#[derive(Default)]
pub struct LanClients {
    clients: Mutex<HashMap<Option<[u8; 32]>, Client>>,
}

impl LanClients {
    fn get_or_build(
        &self,
        pin: Option<[u8; 32]>,
        build: impl FnOnce() -> Result<Client, String>,
    ) -> Result<Client, String> {
        // Serialize first use, then clone the shared pool handle. No lock spans network I/O.
        let mut clients = self
            .clients
            .lock()
            .map_err(|_| "HTTP client cache unavailable")?;
        let client = match clients.entry(pin) {
            Entry::Occupied(entry) => entry.into_mut(),
            Entry::Vacant(entry) => entry.insert(build()?),
        };
        Ok(client.clone())
    }
}

fn build_verified_client(verified_ca_pem: Option<&str>) -> Result<Client, String> {
    let mut builder = Client::builder().use_rustls_tls().redirect(Policy::none());

    if let Some(pem_text) = verified_ca_pem {
        let cert = Certificate::from_pem(pem_text.as_bytes())
            .map_err(|e| format!("Failed to parse verified CA certificate: {e}"))?;
        builder = builder
            .tls_built_in_root_certs(false)
            .add_root_certificate(cert);
    }

    builder
        .build()
        .map_err(|e| format!("Failed to build HTTPS client: {e}"))
}

fn build_headers(raw_headers: &HashMap<String, String>) -> Result<HeaderMap, String> {
    let mut headers = HeaderMap::new();
    let mut has_user_agent = false;
    for (k, v) in raw_headers {
        let name = HeaderName::from_bytes(k.as_bytes())
            .map_err(|_| format!("Invalid HTTP header name: {k}"))?;
        if name == USER_AGENT {
            has_user_agent = true;
        }
        let value =
            HeaderValue::from_str(v).map_err(|_| format!("Invalid HTTP header value for '{k}'"))?;
        headers.insert(name, value);
    }
    if !has_user_agent {
        headers.insert(USER_AGENT, HeaderValue::from_static(OMNI_USER_AGENT));
    }
    Ok(headers)
}

pub async fn execute_lan_fetch(
    config_dir: &Path,
    clients: &LanClients,
    req: LanFetchRequest,
) -> Result<LanFetchResponse, String> {
    let url = validate_request_url(&req.url)?;
    let method = Method::from_bytes(req.method.trim().to_ascii_uppercase().as_bytes())
        .map_err(|_| format!("Invalid HTTP method '{}'", req.method))?;
    let timeout = Duration::from_millis(
        req.timeout_ms
            .unwrap_or(DEFAULT_TIMEOUT_MS)
            .clamp(MIN_TIMEOUT_MS, MAX_TIMEOUT_MS),
    );

    let client = if let Some(fp_raw) = req
        .ca_fingerprint
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        if url.scheme() != "https" {
            return Err("ca_fingerprint pinning requires an https:// URL".into());
        }
        let expected = normalize_fingerprint(fp_raw)?;
        // Always verify supplied or cached PEM, including on a pool hit. Never
        // cache the unverified client used for a first-time CA download.
        let pem = match resolve_local_verified_ca(config_dir, &expected, req.ca_pem.as_deref())? {
            Some(pem) => pem,
            None => bootstrap_and_verify_ca(&url, &expected, config_dir, timeout).await?,
        };
        clients.get_or_build(Some(expected), || build_verified_client(Some(&pem)))?
    } else {
        if req.ca_pem.as_deref().is_some_and(|s| !s.trim().is_empty()) {
            return Err("ca_pem requires a matching ca_fingerprint".into());
        }
        clients.get_or_build(None, || build_verified_client(None))?
    };

    let headers = build_headers(&req.headers)?;

    let mut builder = client
        .request(method, url)
        .headers(headers)
        .timeout(timeout);
    if let Some(body) = req.body {
        builder = builder.body(body);
    }

    let response = builder
        .send()
        .await
        .map_err(|e| format!("Host request failed: {e}"))?;

    let status = response.status().as_u16();
    let mut resp_headers = HashMap::new();
    for (name, value) in response.headers() {
        if let Ok(text) = value.to_str() {
            resp_headers.insert(name.as_str().to_string(), text.to_string());
        }
    }

    let bytes = read_limited_body(
        response,
        MAX_RESPONSE_BYTES,
        "Host response body exceeded maximum allowed size",
        "Failed to read host response body",
    )
    .await?;
    let body = String::from_utf8_lossy(&bytes).into_owned();

    Ok(LanFetchResponse {
        status,
        headers: resp_headers,
        body,
    })
}

#[tauri::command]
pub async fn lan_fetch(
    app: AppHandle,
    clients: State<'_, LanClients>,
    req: LanFetchRequest,
) -> Result<LanFetchResponse, String> {
    let config_dir = app
        .path()
        .app_config_dir()
        .map_err(|e| format!("Could not resolve app config directory: {e}"))?;
    execute_lan_fetch(&config_dir, &clients, req).await
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_pem() -> String {
        // Synthetic DER bytes encoded as a PEM CERTIFICATE block for digest tests.
        let der = b"synthetic-omni-test-certificate-der-payload-0123456789";
        pem::encode(&pem::Pem::new("CERTIFICATE", der.to_vec()))
    }

    #[test]
    fn enforces_url_scheme_and_loopback_policy() {
        assert_eq!(
            validate_bridge_url("https://studio.example.test:8766/").unwrap(),
            "https://studio.example.test:8766"
        );
        assert_eq!(
            validate_bridge_url("http://127.0.0.1:8765/").unwrap(),
            "http://127.0.0.1:8765"
        );
        assert_eq!(
            validate_bridge_url("http://localhost:8765").unwrap(),
            "http://localhost:8765"
        );
        assert_eq!(
            validate_bridge_url("http://[::1]:8765/").unwrap(),
            "http://[::1]:8765"
        );

        // Plain HTTP on non-loopback hosts must be rejected.
        assert!(validate_bridge_url("http://studio.example.test:8765").is_err());
        assert!(validate_bridge_url("http://203.0.113.10:8765").is_err());

        // Non-HTTP(S) schemes must be rejected.
        assert!(validate_bridge_url("file:///etc/passwd").is_err());
        assert!(validate_bridge_url("ftp://example.test").is_err());
        assert!(validate_bridge_url("javascript:alert(1)").is_err());

        // Embedded credentials and query/fragment on bridge URLs must be rejected.
        let with_embedded_creds =
            ["https://", "user", ":", "secret", "@studio.example.test"].concat();
        assert!(validate_bridge_url(&with_embedded_creds).is_err());
        assert!(validate_bridge_url("https://studio.example.test?foo=1").is_err());
        assert!(validate_bridge_url("https://studio.example.test#frag").is_err());
    }

    #[test]
    fn request_url_allows_query_but_rejects_non_loopback_http() {
        assert!(
            validate_request_url("https://studio.example.test/api/host/ledger?limit=25").is_ok()
        );
        assert!(validate_request_url("http://127.0.0.1:8765/api/whoami").is_ok());
        assert!(validate_request_url("http://example.test/api/whoami").is_err());
        assert!(validate_request_url("https://studio.example.test/api/whoami#hash").is_err());
    }

    #[test]
    fn verifies_ca_fingerprint_in_constant_time_and_caches_atomically() {
        let pem_text = sample_pem();
        let digest = pem_cert_sha256(&pem_text).unwrap();
        let formatted = format_fingerprint(&digest);
        assert!(formatted.starts_with("SHA256:"));

        let parsed = normalize_fingerprint(&formatted).unwrap();
        assert!(fingerprints_match(&digest, &parsed));
        assert!(verify_pem_against_fingerprint(&pem_text, &parsed).is_ok());

        // Lowercase without prefix or colons also normalizes identically.
        let compact = fingerprint_hex(&digest);
        assert_eq!(normalize_fingerprint(&compact).unwrap(), digest);

        // Flipping one bit must fail verification.
        let mut wrong = digest;
        wrong[0] ^= 0x01;
        assert!(!fingerprints_match(&digest, &wrong));
        assert!(verify_pem_against_fingerprint(&pem_text, &wrong).is_err());

        // Reject non-CERTIFICATE PEM blocks.
        let wrong_tag = pem::encode(&pem::Pem::new("PUBLIC KEY", b"abc".to_vec()));
        assert!(pem_cert_sha256(&wrong_tag).is_err());

        // Verify local cache write + reload + tamper detection.
        let dir = std::env::temp_dir().join(format!(
            "omni-ca-test-{}-{}",
            std::process::id(),
            TMP_COUNTER.fetch_add(1, Ordering::Relaxed)
        ));
        let cached = resolve_local_verified_ca(&dir, &digest, Some(&pem_text))
            .unwrap()
            .unwrap();
        assert_eq!(cached.trim(), pem_text.trim());

        let path = cached_ca_path(&dir, &digest);
        assert!(path.is_file());

        // Reading back from cache succeeds.
        let reloaded = resolve_local_verified_ca(&dir, &digest, None)
            .unwrap()
            .unwrap();
        assert_eq!(reloaded.trim(), pem_text.trim());

        // Tampering with cached PEM causes it to be rejected and purged.
        let tampered = pem::encode(&pem::Pem::new("CERTIFICATE", b"tampered-bytes".to_vec()));
        fs::write(&path, tampered).unwrap();
        assert!(resolve_local_verified_ca(&dir, &digest, None)
            .unwrap()
            .is_none());
        assert!(!path.exists());

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_invalid_fingerprint_formats() {
        assert!(normalize_fingerprint("").is_err());
        assert!(normalize_fingerprint("SHA256:ZZZZ").is_err());
        assert!(normalize_fingerprint("SHA256:AA:BB:CC").is_err());
    }

    #[test]
    fn client_cache_separates_trust_policies_and_retries_failed_builds() {
        let clients = LanClients::default();
        let pin = pem_cert_sha256(&sample_pem()).unwrap();
        let compact = normalize_fingerprint(&fingerprint_hex(&pin)).unwrap();
        let mut other = pin;
        other[0] ^= 1;

        // A failed construction must leave the slot empty. Use a dummy client
        // to exercise cache keys without requiring a live private CA.
        assert!(clients
            .get_or_build(Some(pin), || Err("build failed".into()))
            .is_err());
        let dummy = build_verified_client(None).unwrap();
        let mut builds = 0;
        for key in [
            Some(pin),
            None,
            Some(other),
            Some(compact),
            None,
            Some(other),
        ] {
            clients
                .get_or_build(key, || {
                    builds += 1;
                    Ok(dummy.clone())
                })
                .unwrap();
        }
        assert_eq!(builds, 3);
    }

    #[tokio::test]
    async fn cached_client_does_not_bypass_pem_verification() {
        let clients = LanClients::default();
        let pin = [7; 32];
        clients
            .get_or_build(Some(pin), || build_verified_client(None))
            .unwrap();
        let req = LanFetchRequest {
            url: "https://127.0.0.1/api/tasks".into(),
            method: "GET".into(),
            headers: HashMap::new(),
            body: None,
            ca_fingerprint: Some(format_fingerprint(&pin)),
            ca_pem: Some(sample_pem()),
            timeout_ms: Some(MIN_TIMEOUT_MS),
        };
        let err = execute_lan_fetch(&std::env::temp_dir(), &clients, req)
            .await
            .unwrap_err();
        assert!(err.contains("does not match the pinned"), "{err}");
    }

    #[tokio::test]
    async fn reused_connection_keeps_headers_and_timeouts_request_local() {
        use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
        use tokio::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = async {
            // Accept exactly one socket. Reply only to the first request.
            let (socket, _) = listener.accept().await.unwrap();
            let mut socket = BufReader::new(socket);
            for first in [true, false] {
                let mut headers = String::new();
                while !headers.ends_with("\r\n\r\n") {
                    assert_ne!(socket.read_line(&mut headers).await.unwrap(), 0);
                }
                assert_eq!(headers.contains("first-only"), first);
                if first {
                    socket
                        .get_mut()
                        .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                        .await
                        .unwrap();
                }
            }
            // Keep the stream open while the second request reaches its own timeout.
            socket
        };
        let clients = LanClients::default();
        let requests = async {
            let mut req = LanFetchRequest {
                url: format!("http://{addr}/api/tasks"),
                method: "GET".into(),
                headers: HashMap::from([("X-Test".into(), "first-only".into())]),
                body: None,
                ca_fingerprint: None,
                ca_pem: None,
                timeout_ms: Some(20_000),
            };
            let dir = std::env::temp_dir();
            assert_eq!(
                execute_lan_fetch(&dir, &clients, req.clone())
                    .await
                    .unwrap()
                    .body,
                "ok"
            );
            req.headers.clear();
            req.timeout_ms = Some(MIN_TIMEOUT_MS);
            let err = execute_lan_fetch(&dir, &clients, req).await.unwrap_err();
            assert!(err.contains("Host request failed"), "{err}");
        };
        tokio::time::timeout(Duration::from_secs(5), async {
            tokio::join!(server, requests)
        })
        .await
        .expect("the second request inherited the first timeout or opened a new socket");
    }

    #[tokio::test]
    async fn execute_lan_fetch_loopback_round_trip_and_no_redirect() {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        use tokio::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();

        let server = tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut req_buf = [0u8; 2048];
            let _ = socket.read(&mut req_buf).await.unwrap();
            let reply = concat!(
                "HTTP/1.1 200 OK\r\n",
                "Content-Type: application/json\r\n",
                "X-Omni-Test: ok\r\n",
                "Content-Length: 11\r\n",
                "Connection: close\r\n\r\n",
                "{\"ok\":true}"
            );
            socket.write_all(reply.as_bytes()).await.unwrap();
        });

        let dir = std::env::temp_dir().join(format!(
            "omni-lan-fetch-test-{}-{}",
            std::process::id(),
            TMP_COUNTER.fetch_add(1, Ordering::Relaxed)
        ));

        let clients = LanClients::default();
        let resp = execute_lan_fetch(
            &dir,
            &clients,
            LanFetchRequest {
                url: format!("http://{addr}/api/host/overview"),
                method: "GET".into(),
                headers: HashMap::from([("Accept".into(), "application/json".into())]),
                body: None,
                ca_fingerprint: None,
                ca_pem: None,
                timeout_ms: Some(5_000),
            },
        )
        .await
        .unwrap();

        server.await.unwrap();
        assert_eq!(resp.status, 200);
        assert_eq!(resp.body, "{\"ok\":true}");
        assert_eq!(
            resp.headers.get("x-omni-test").map(String::as_str),
            Some("ok")
        );

        // Pinning a CA fingerprint on plain HTTP must be rejected.
        let bad = execute_lan_fetch(
            &dir,
            &clients,
            LanFetchRequest {
                url: format!("http://{addr}/api/host/overview"),
                method: "GET".into(),
                headers: HashMap::new(),
                body: None,
                ca_fingerprint: Some(
                    "SHA256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
                        .into(),
                ),
                ca_pem: None,
                timeout_ms: Some(5_000),
            },
        )
        .await;
        assert!(bad.is_err());

        // Supplying ca_pem without a pinned ca_fingerprint must be rejected.
        let unpinned_pem = execute_lan_fetch(
            &dir,
            &clients,
            LanFetchRequest {
                url: "https://studio.example.test/api/host/overview".into(),
                method: "GET".into(),
                headers: HashMap::new(),
                body: None,
                ca_fingerprint: None,
                ca_pem: Some(sample_pem()),
                timeout_ms: Some(5_000),
            },
        )
        .await;
        assert!(unpinned_pem.is_err());

        let _ = fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn read_limited_body_stops_at_limit_for_known_and_streamed_lengths() {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        use tokio::net::TcpListener;

        // Content-Length longer than the cap is rejected before reading any body bytes.
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut req_buf = [0u8; 2048];
            let _ = socket.read(&mut req_buf).await.unwrap();
            let reply = "HTTP/1.1 200 OK\r\nContent-Length: 999\r\nConnection: close\r\n\r\n";
            socket.write_all(reply.as_bytes()).await.unwrap();
        });
        let client = Client::builder().redirect(Policy::none()).build().unwrap();
        let response = client
            .get(format!("http://{addr}/large"))
            .send()
            .await
            .unwrap();
        let err = read_limited_body(response, 64, "too large", "read failed")
            .await
            .unwrap_err();
        assert_eq!(err, "too large");
        server.await.unwrap();

        // A chunked response with no Content-Length is stopped once the cap is crossed,
        // without waiting for the server to finish or buffering the whole body.
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut req_buf = [0u8; 2048];
            let _ = socket.read(&mut req_buf).await.unwrap();
            let head = "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n";
            socket.write_all(head.as_bytes()).await.unwrap();
            let chunk = format!("{:x}\r\n{}\r\n", 40, "a".repeat(40));
            // Two 40-byte chunks exceed the 64-byte cap; the client must return after the second.
            for _ in 0..2 {
                if socket.write_all(chunk.as_bytes()).await.is_err() {
                    return;
                }
            }
            let _ = socket.write_all(b"0\r\n\r\n").await;
        });
        let client = Client::builder().redirect(Policy::none()).build().unwrap();
        let response = client
            .get(format!("http://{addr}/chunked"))
            .send()
            .await
            .unwrap();
        let err = read_limited_body(response, 64, "too large", "read failed")
            .await
            .unwrap_err();
        assert_eq!(err, "too large");
        server.await.unwrap();
    }

    #[tokio::test]
    async fn execute_lan_fetch_rejects_oversized_response_without_buffering() {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        use tokio::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut req_buf = [0u8; 2048];
            let _ = socket.read(&mut req_buf).await.unwrap();
            let head = format!(
                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                MAX_RESPONSE_BYTES + 1
            );
            let _ = socket.write_all(head.as_bytes()).await;
        });

        let dir = std::env::temp_dir().join(format!(
            "omni-lan-fetch-limit-test-{}-{}",
            std::process::id(),
            TMP_COUNTER.fetch_add(1, Ordering::Relaxed)
        ));
        let clients = LanClients::default();
        let err = execute_lan_fetch(
            &dir,
            &clients,
            LanFetchRequest {
                url: format!("http://{addr}/api/host/overview"),
                method: "GET".into(),
                headers: HashMap::new(),
                body: None,
                ca_fingerprint: None,
                ca_pem: None,
                timeout_ms: Some(5_000),
            },
        )
        .await
        .unwrap_err();
        assert!(err.contains("exceeded maximum allowed size"), "{err}");
        server.await.unwrap();
        let _ = fs::remove_dir_all(&dir);
    }
}
