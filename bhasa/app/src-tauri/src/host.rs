//! Bridge origin validation and Omni Desktop launcher (`OMNI_HOST_URL`) handoff.

use serde::{Deserialize, Serialize};
use url::Url;

pub const LAUNCHER_ENV_VAR: &str = "OMNI_HOST_URL";

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct LauncherHostInfo {
    pub host_url: Option<String>,
    pub error: Option<String>,
    pub launched_from_omni: bool,
}

fn is_loopback_host(host: &str) -> bool {
    matches!(host, "localhost" | "127.0.0.1" | "::1" | "[::1]")
}

/// Strictly validate an Omni bridge origin:
/// - `https://` allowed for any host
/// - `http://` allowed ONLY for loopback (`localhost`, `127.0.0.1`, `[::1]`)
/// - No embedded username/password
/// - Returns canonical origin (`scheme://host[:port]`) with no path/query/fragment.
pub fn validate_bridge_origin(raw: &str) -> Result<String, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err("Omni host URL must not be empty".into());
    }
    let parsed = Url::parse(trimmed).map_err(|_| "Invalid Omni host URL".to_string())?;
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err("Omni host URL must not contain embedded credentials".into());
    }
    let host = parsed
        .host_str()
        .ok_or_else(|| "Omni host URL is missing a host".to_string())?;
    match parsed.scheme() {
        "https" => {}
        "http" if is_loopback_host(host) => {}
        "http" => {
            return Err("Remote Omni hosts must use https:// (http:// is loopback-only)".into());
        }
        _ => {
            return Err("Omni host URL must use https:// or loopback http://".into());
        }
    }
    let mut origin = format!("{}://{}", parsed.scheme(), host);
    if let Some(port) = parsed.port() {
        origin.push_str(&format!(":{port}"));
    }
    Ok(origin)
}

pub fn resolve_launcher_host_from_value(raw: Option<&str>) -> LauncherHostInfo {
    match raw.map(str::trim).filter(|s| !s.is_empty()) {
        None => LauncherHostInfo {
            host_url: None,
            error: None,
            launched_from_omni: false,
        },
        Some(value) => match validate_bridge_origin(value) {
            Ok(origin) => LauncherHostInfo {
                host_url: Some(origin),
                error: None,
                launched_from_omni: true,
            },
            Err(err) => LauncherHostInfo {
                host_url: None,
                error: Some(err),
                launched_from_omni: true,
            },
        },
    }
}

#[tauri::command]
pub fn bhasa_launcher_host() -> LauncherHostInfo {
    let raw = std::env::var(LAUNCHER_ENV_VAR).ok();
    resolve_launcher_host_from_value(raw.as_deref())
}

#[tauri::command]
pub fn bhasa_validate_bridge_origin(url: String) -> Result<String, String> {
    validate_bridge_origin(&url)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_https_and_loopback_http_origins() {
        assert_eq!(
            validate_bridge_origin("https://omni.example.test:8765/domains/bhasa/").unwrap(),
            "https://omni.example.test:8765"
        );
        assert_eq!(
            validate_bridge_origin("http://127.0.0.1:8765/").unwrap(),
            "http://127.0.0.1:8765"
        );
        assert_eq!(
            validate_bridge_origin("http://localhost:8765").unwrap(),
            "http://localhost:8765"
        );
        assert_eq!(
            validate_bridge_origin("http://[::1]:8765").unwrap(),
            "http://[::1]:8765"
        );
    }

    #[test]
    fn rejects_invalid_non_loopback_http_and_embedded_credentials() {
        for bad in [
            "",
            "   ",
            "not-a-url",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "http://example.test:8765",
        ] {
            assert!(
                validate_bridge_origin(bad).is_err(),
                "expected error for {bad:?}"
            );
        }
        let with_creds = format!("https://{}:{}@omni.example.test:8765", "u", "p");
        assert!(validate_bridge_origin(&with_creds).is_err());
    }

    #[test]
    fn resolves_launcher_host_contract() {
        let missing = resolve_launcher_host_from_value(None);
        assert!(!missing.launched_from_omni);
        assert!(missing.host_url.is_none());
        assert!(missing.error.is_none());

        let valid = resolve_launcher_host_from_value(Some("https://omni.example.test:8765/api"));
        assert!(valid.launched_from_omni);
        assert_eq!(
            valid.host_url.as_deref(),
            Some("https://omni.example.test:8765")
        );
        assert!(valid.error.is_none());

        let invalid = resolve_launcher_host_from_value(Some("http://remote.example.test:8765"));
        assert!(invalid.launched_from_omni);
        assert!(invalid.host_url.is_none());
        assert!(invalid.error.is_some());
    }
}
