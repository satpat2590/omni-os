//! Native Domain App Launcher for Omni Desktop.
//!
//! Strictly allowlists bundle identifiers under `org.omnios.*` to prevent
//! arbitrary command or application execution. Never invokes a shell.

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use serde::{Deserialize, Serialize};

use crate::lan_http::validate_bridge_url;

const ALLOWED_BUNDLE_PREFIX: &str = "org.omnios.";
const MAX_SUFFIX_LEN: usize = 64;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct DomainAppStatus {
    pub installed: bool,
    pub path: Option<String>,
    pub platform: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct LaunchResult {
    pub launched: bool,
    pub detail: Option<String>,
}

/// Strictly validate that `bundle_id` belongs to the `org.omnios.*` namespace
/// and contains no path traversal, whitespace, or metacharacters.
pub fn validate_bundle_id(bundle_id: &str) -> Result<&str, String> {
    let suffix = bundle_id
        .strip_prefix(ALLOWED_BUNDLE_PREFIX)
        .ok_or_else(|| "Bundle ID must start with 'org.omnios.'".to_string())?;
    if suffix.is_empty() || suffix.len() > MAX_SUFFIX_LEN {
        return Err("Bundle ID suffix must be between 1 and 64 characters".into());
    }
    if suffix.contains("..") {
        return Err("Bundle ID must not contain consecutive dots".into());
    }
    let bytes = suffix.as_bytes();
    if !bytes.first().is_some_and(u8::is_ascii_alphanumeric)
        || !bytes.last().is_some_and(u8::is_ascii_alphanumeric)
    {
        return Err("Bundle ID suffix must start and end with an ASCII letter or digit".into());
    }
    if !bytes
        .iter()
        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'-' || *b == b'.')
    {
        return Err(
            "Bundle ID suffix may contain only lowercase ASCII letters, digits, hyphens, and dots"
                .into(),
        );
    }
    Ok(bundle_id)
}

/// Map a validated `org.omnios.<slug>` bundle ID to its expected application name.
pub fn app_display_name(bundle_id: &str) -> Result<String, String> {
    let valid = validate_bundle_id(bundle_id)?;
    let suffix = &valid[ALLOWED_BUNDLE_PREFIX.len()..];
    match suffix {
        "raga" => Ok("Raga".into()),
        "atma" => Ok("Atma".into()),
        "omni" => Ok("Omni".into()),
        other => {
            let segment = other.split('.').next().unwrap_or(other);
            let mut chars = segment.chars();
            let Some(first) = chars.next() else {
                return Err("Empty bundle ID suffix".into());
            };
            let mut out = String::with_capacity(segment.len());
            out.push(first.to_ascii_uppercase());
            out.push_str(chars.as_str());
            Ok(out)
        }
    }
}

/// Lowercase executable slug for Linux PATH / `~/.local/bin` lookup.
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub fn app_linux_slug(bundle_id: &str) -> Result<String, String> {
    let valid = validate_bundle_id(bundle_id)?;
    let suffix = &valid[ALLOWED_BUNDLE_PREFIX.len()..];
    Ok(suffix.split('.').next().unwrap_or(suffix).to_string())
}

pub fn current_platform() -> &'static str {
    std::env::consts::OS
}

#[cfg(target_os = "macos")]
fn bundle_matches_identifier(app_bundle: &Path, expected_bundle_id: &str) -> bool {
    let plist = app_bundle.join("Contents").join("Info.plist");
    if !plist.is_file() {
        return false;
    }
    let output = Command::new("/usr/libexec/PlistBuddy")
        .arg("-c")
        .arg("Print :CFBundleIdentifier")
        .arg(&plist)
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output();
    match output {
        Ok(out) if out.status.success() => {
            String::from_utf8_lossy(&out.stdout).trim() == expected_bundle_id
        }
        _ => false,
    }
}

#[cfg(target_os = "macos")]
fn find_domain_app_path(bundle_id: &str) -> Result<Option<PathBuf>, String> {
    let valid = validate_bundle_id(bundle_id)?;
    let app_name = app_display_name(valid)?;
    let bundle_filename = format!("{app_name}.app");

    let mut candidates = Vec::new();
    if let Ok(home) = std::env::var("HOME") {
        candidates.push(
            PathBuf::from(home)
                .join("Applications")
                .join(&bundle_filename),
        );
    }
    candidates.push(PathBuf::from("/Applications").join(&bundle_filename));

    for candidate in candidates {
        if candidate.is_dir() && bundle_matches_identifier(&candidate, valid) {
            return Ok(Some(candidate));
        }
    }

    // Fallback to Spotlight / LaunchServices metadata query with the strictly
    // validated org.omnios.* bundle ID.
    let query = format!("kMDItemCFBundleIdentifier == '{valid}'");
    if let Ok(out) = Command::new("mdfind")
        .arg(query)
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
    {
        if out.status.success() {
            for line in String::from_utf8_lossy(&out.stdout).lines() {
                let candidate = PathBuf::from(line.trim());
                if candidate.is_dir() && bundle_matches_identifier(&candidate, valid) {
                    return Ok(Some(candidate));
                }
            }
        }
    }

    Ok(None)
}

#[cfg_attr(not(target_os = "windows"), allow(dead_code))]
fn windows_candidate_paths(
    app_name: &str,
    local_app_data: Option<&str>,
    program_files: Option<&str>,
) -> Vec<PathBuf> {
    let exe = format!("{app_name}.exe");
    let mut candidates = Vec::new();
    if let Some(base) = local_app_data.filter(|s| !s.is_empty()) {
        candidates.push(
            PathBuf::from(base)
                .join("Programs")
                .join(app_name)
                .join(&exe),
        );
        candidates.push(PathBuf::from(base).join(app_name).join(&exe));
    }
    if let Some(pf) = program_files.filter(|s| !s.is_empty()) {
        candidates.push(PathBuf::from(pf).join(app_name).join(&exe));
    }
    candidates
}

#[cfg(target_os = "windows")]
fn find_domain_app_path(bundle_id: &str) -> Result<Option<PathBuf>, String> {
    let valid = validate_bundle_id(bundle_id)?;
    let app_name = app_display_name(valid)?;
    let local_app_data = std::env::var("LOCALAPPDATA").ok();
    let program_files = std::env::var("ProgramFiles").ok();
    for candidate in windows_candidate_paths(
        &app_name,
        local_app_data.as_deref(),
        program_files.as_deref(),
    ) {
        if candidate.is_file() {
            return Ok(Some(candidate));
        }
    }
    Ok(None)
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
fn is_executable_file(path: &Path) -> bool {
    if !path.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        path.metadata()
            .map(|m| (m.permissions().mode() & 0o111) != 0)
            .unwrap_or(false)
    }
    #[cfg(not(unix))]
    {
        true
    }
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
fn find_domain_app_path(bundle_id: &str) -> Result<Option<PathBuf>, String> {
    let valid = validate_bundle_id(bundle_id)?;
    let slug = app_linux_slug(valid)?;

    if let Ok(home) = std::env::var("HOME") {
        let local_bin = PathBuf::from(home).join(".local").join("bin").join(&slug);
        if is_executable_file(&local_bin) {
            return Ok(Some(local_bin));
        }
    }

    if let Ok(path_var) = std::env::var("PATH") {
        for dir in std::env::split_paths(&path_var) {
            let candidate = dir.join(&slug);
            if is_executable_file(&candidate) {
                return Ok(Some(candidate));
            }
        }
    }

    Ok(None)
}

#[tauri::command]
pub fn check_domain_app(bundle_id: String) -> Result<DomainAppStatus, String> {
    let valid = validate_bundle_id(&bundle_id)?;
    let found = find_domain_app_path(valid)?;
    Ok(DomainAppStatus {
        installed: found.is_some(),
        path: found.map(|p| p.to_string_lossy().into_owned()),
        platform: current_platform().to_string(),
    })
}

#[tauri::command]
pub fn launch_domain_app(
    bundle_id: String,
    host_url: Option<String>,
) -> Result<LaunchResult, String> {
    let valid_bundle = validate_bundle_id(&bundle_id)?;
    let validated_host = match host_url.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        Some(url) => Some(validate_bridge_url(url)?),
        None => None,
    };

    let Some(app_path) = find_domain_app_path(valid_bundle)? else {
        let app_name = app_display_name(valid_bundle)?;
        return Ok(LaunchResult {
            launched: false,
            detail: Some(format!(
                "{app_name} ({valid_bundle}) is not installed on this machine"
            )),
        });
    };

    launch_verified_app(&app_path, valid_bundle, validated_host.as_deref())
}

#[cfg(target_os = "macos")]
fn launch_verified_app(
    app_path: &Path,
    _bundle_id: &str,
    host_url: Option<&str>,
) -> Result<LaunchResult, String> {
    let mut cmd = Command::new("/usr/bin/open");
    if let Some(url) = host_url {
        cmd.arg("--env").arg(format!("OMNI_HOST_URL={url}"));
    }
    let status = cmd
        .arg("-a")
        .arg(app_path)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map_err(|e| format!("Failed to invoke macOS launcher: {e}"))?;

    if status.success() {
        Ok(LaunchResult {
            launched: true,
            detail: Some(app_path.to_string_lossy().into_owned()),
        })
    } else {
        Ok(LaunchResult {
            launched: false,
            detail: Some("macOS could not open the domain application".into()),
        })
    }
}

#[cfg(not(target_os = "macos"))]
fn launch_verified_app(
    app_path: &Path,
    _bundle_id: &str,
    host_url: Option<&str>,
) -> Result<LaunchResult, String> {
    let mut cmd = Command::new(app_path);
    if let Some(url) = host_url {
        cmd.env("OMNI_HOST_URL", url);
    }
    cmd.stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| format!("Failed to launch domain application: {e}"))?;

    Ok(LaunchResult {
        launched: true,
        detail: Some(app_path.to_string_lossy().into_owned()),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn allowlists_only_valid_org_omnios_bundle_ids() {
        assert_eq!(
            validate_bundle_id("org.omnios.raga").unwrap(),
            "org.omnios.raga"
        );
        assert_eq!(
            validate_bundle_id("org.omnios.atma").unwrap(),
            "org.omnios.atma"
        );
        assert_eq!(
            validate_bundle_id("org.omnios.studio-v2").unwrap(),
            "org.omnios.studio-v2"
        );

        assert_eq!(app_display_name("org.omnios.raga").unwrap(), "Raga");
        assert_eq!(app_display_name("org.omnios.atma").unwrap(), "Atma");
        assert_eq!(app_linux_slug("org.omnios.raga").unwrap(), "raga");
    }

    #[test]
    fn rejects_non_omni_and_malformed_bundle_ids() {
        for bad in [
            "",
            "com.apple.Terminal",
            "org.omnios.",
            "org.omnios..raga",
            "org.omnios.raga;rm -rf /",
            "org.omnios.raga$(whoami)",
            "org.omnios.raga/../../bin/sh",
            "org.omnios.Raga",
            "org.omnios.-bad",
            "org.omnios.bad.",
            "org.omnios.with space",
            "org.omnios.quote'inject",
        ] {
            assert!(
                validate_bundle_id(bad).is_err(),
                "expected rejection for {bad:?}"
            );
        }
    }

    #[test]
    fn launch_rejects_disallowed_bundle_and_bad_host_url() {
        assert!(launch_domain_app("com.apple.Calculator".into(), None).is_err());
        assert!(launch_domain_app(
            "org.omnios.raga".into(),
            Some("http://example.test:8765".into())
        )
        .is_err());
        assert!(
            launch_domain_app("org.omnios.raga".into(), Some("file:///etc/passwd".into())).is_err()
        );
    }

    #[test]
    fn check_returns_not_installed_for_unknown_omni_domain() {
        let status = check_domain_app("org.omnios.nonexistent-domain-xyz".into()).unwrap();
        assert!(!status.installed);
        assert!(status.path.is_none());
        assert_eq!(status.platform, current_platform());
    }

    #[test]
    fn windows_candidate_paths_cover_nsis_install_locations() {
        let paths =
            windows_candidate_paths("Raga", Some(r"C:\AppData\Local"), Some(r"C:\Program Files"));
        assert_eq!(paths.len(), 3);
        assert!(paths[0].ends_with(Path::new("Programs").join("Raga").join("Raga.exe")));
        assert!(paths[1].ends_with(Path::new("Raga").join("Raga.exe")));
        assert!(paths[2].ends_with(Path::new("Raga").join("Raga.exe")));
    }
}
