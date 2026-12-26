//! Multi-host profile metadata persistence for Omni Desktop.
//!
//! Profiles are stored as JSON in `<app_config_dir>/profiles.json` using atomic
//! temp-file rename writes. This file contains ONLY non-secret metadata — bearer
//! credentials and pairing secrets live strictly in the OS Keychain
//! (`crate::keychain`).

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Manager, State};

use crate::keychain::{validate_profile_id, PlatformSecretStore, SecretStore};
use crate::lan_http::{
    atomic_write_private, format_fingerprint, normalize_fingerprint, validate_bridge_url,
};

const PROFILES_FILE: &str = "profiles.json";
const MAX_LABEL_LEN: usize = 120;

/// Managed mutex serializing read-modify-write updates to `profiles.json`.
#[derive(Default)]
pub struct ProfileLock(pub Mutex<()>);

/// Non-secret metadata for a connected Omni host.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct HostProfile {
    pub id: String,
    pub label: String,
    pub bridge: String,
    #[serde(default)]
    pub ca_fingerprint: Option<String>,
    #[serde(default)]
    pub username: Option<String>,
    #[serde(default)]
    pub display_name: Option<String>,
    #[serde(default)]
    pub role: Option<String>,
    #[serde(default)]
    pub connection_id: Option<String>,
    #[serde(default)]
    pub permissions: Vec<String>,
    #[serde(default)]
    pub is_active: bool,
}

fn profiles_path(config_dir: &Path) -> PathBuf {
    config_dir.join(PROFILES_FILE)
}

fn validate_and_normalize_profile(mut profile: HostProfile) -> Result<HostProfile, String> {
    validate_profile_id(&profile.id)?;

    let label = profile.label.trim().to_string();
    if label.is_empty() || label.len() > MAX_LABEL_LEN {
        return Err(format!(
            "Profile label must be between 1 and {MAX_LABEL_LEN} characters"
        ));
    }
    profile.label = label;

    profile.bridge = validate_bridge_url(&profile.bridge)?;

    profile.ca_fingerprint = match profile
        .ca_fingerprint
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        Some(fp) => {
            if !profile.bridge.starts_with("https://") {
                return Err("CA fingerprint pinning requires an https:// bridge URL".into());
            }
            let digest = normalize_fingerprint(fp)?;
            Some(format_fingerprint(&digest))
        }
        None => None,
    };

    profile.username = normalize_opt(profile.username);
    profile.display_name = normalize_opt(profile.display_name);
    profile.role = normalize_opt(profile.role);
    profile.connection_id = normalize_opt(profile.connection_id);
    profile.permissions = profile
        .permissions
        .into_iter()
        .map(|p| p.trim().to_string())
        .filter(|p| !p.is_empty())
        .collect();

    Ok(profile)
}

fn normalize_opt(value: Option<String>) -> Option<String> {
    value
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
}

fn read_profiles(config_dir: &Path) -> Result<Vec<HostProfile>, String> {
    let path = profiles_path(config_dir);
    if !path.exists() {
        return Ok(Vec::new());
    }
    let raw =
        fs::read_to_string(&path).map_err(|e| format!("Failed to read profiles.json: {e}"))?;
    if raw.trim().is_empty() {
        return Ok(Vec::new());
    }
    serde_json::from_str(&raw).map_err(|e| format!("Invalid profiles.json format: {e}"))
}

fn write_profiles(config_dir: &Path, profiles: &[HostProfile]) -> Result<(), String> {
    let mut json = serde_json::to_vec_pretty(profiles)
        .map_err(|e| format!("Failed to serialize profiles: {e}"))?;
    json.push(b'\n');
    atomic_write_private(&profiles_path(config_dir), &json)
}

pub fn list_in_dir(config_dir: &Path) -> Result<Vec<HostProfile>, String> {
    read_profiles(config_dir)
}

pub fn upsert_in_dir(config_dir: &Path, profile: HostProfile) -> Result<Vec<HostProfile>, String> {
    let mut normalized = validate_and_normalize_profile(profile)?;
    let mut profiles = read_profiles(config_dir)?;

    let existing_idx = profiles.iter().position(|p| p.id == normalized.id);
    let has_other_active = profiles
        .iter()
        .enumerate()
        .any(|(i, p)| p.is_active && Some(i) != existing_idx);

    if normalized.is_active {
        for p in &mut profiles {
            p.is_active = false;
        }
    } else if !has_other_active {
        normalized.is_active = true;
    }

    if let Some(idx) = existing_idx {
        profiles[idx] = normalized;
    } else {
        profiles.push(normalized);
    }

    write_profiles(config_dir, &profiles)?;
    Ok(profiles)
}

pub fn delete_in_dir(
    config_dir: &Path,
    secrets: &dyn SecretStore,
    profile_id: &str,
) -> Result<Vec<HostProfile>, String> {
    let id = validate_profile_id(profile_id)?;
    // Remove matching keychain secret first so orphaned credentials never linger.
    secrets.delete(id)?;

    let mut profiles = read_profiles(config_dir)?;
    let was_active = profiles
        .iter()
        .find(|p| p.id == id)
        .map(|p| p.is_active)
        .unwrap_or(false);
    profiles.retain(|p| p.id != id);

    if was_active {
        if let Some(first) = profiles.first_mut() {
            first.is_active = true;
        }
    }

    write_profiles(config_dir, &profiles)?;
    Ok(profiles)
}

pub fn set_active_in_dir(config_dir: &Path, profile_id: &str) -> Result<Vec<HostProfile>, String> {
    let id = validate_profile_id(profile_id)?;
    let mut profiles = read_profiles(config_dir)?;
    if !profiles.iter().any(|p| p.id == id) {
        return Err(format!("Host profile '{id}' does not exist"));
    }
    for p in &mut profiles {
        p.is_active = p.id == id;
    }
    write_profiles(config_dir, &profiles)?;
    Ok(profiles)
}

fn resolve_config_dir(app: &AppHandle) -> Result<PathBuf, String> {
    app.path()
        .app_config_dir()
        .map_err(|e| format!("Could not resolve app config directory: {e}"))
}

#[tauri::command]
pub fn profiles_list(
    app: AppHandle,
    lock: State<'_, ProfileLock>,
) -> Result<Vec<HostProfile>, String> {
    let _guard = lock.0.lock().map_err(|_| "Profile lock poisoned")?;
    list_in_dir(&resolve_config_dir(&app)?)
}

#[tauri::command]
pub fn profiles_upsert(
    app: AppHandle,
    lock: State<'_, ProfileLock>,
    profile: HostProfile,
) -> Result<Vec<HostProfile>, String> {
    let _guard = lock.0.lock().map_err(|_| "Profile lock poisoned")?;
    upsert_in_dir(&resolve_config_dir(&app)?, profile)
}

#[tauri::command]
pub fn profiles_delete(
    app: AppHandle,
    lock: State<'_, ProfileLock>,
    profile_id: String,
) -> Result<Vec<HostProfile>, String> {
    let _guard = lock.0.lock().map_err(|_| "Profile lock poisoned")?;
    delete_in_dir(
        &resolve_config_dir(&app)?,
        &PlatformSecretStore::default(),
        &profile_id,
    )
}

#[tauri::command]
pub fn profiles_set_active(
    app: AppHandle,
    lock: State<'_, ProfileLock>,
    profile_id: String,
) -> Result<Vec<HostProfile>, String> {
    let _guard = lock.0.lock().map_err(|_| "Profile lock poisoned")?;
    set_active_in_dir(&resolve_config_dir(&app)?, &profile_id)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::keychain::tests::MemorySecretStore;
    use std::sync::atomic::{AtomicU64, Ordering};

    static DIR_SEQ: AtomicU64 = AtomicU64::new(0);

    fn temp_config_dir() -> PathBuf {
        std::env::temp_dir().join(format!(
            "omni-profiles-test-{}-{}",
            std::process::id(),
            DIR_SEQ.fetch_add(1, Ordering::Relaxed)
        ))
    }

    fn sample_profile(id: &str, bridge: &str, is_active: bool) -> HostProfile {
        HostProfile {
            id: id.into(),
            label: format!("Host {id}"),
            bridge: bridge.into(),
            ca_fingerprint: None,
            username: Some("owner".into()),
            display_name: Some("Studio Host".into()),
            role: Some("owner".into()),
            connection_id: Some("conn-1".into()),
            permissions: vec!["read".into(), "manage".into(), "confirm".into()],
            is_active,
        }
    }

    #[test]
    fn upsert_list_switch_active_and_delete_clears_keychain() {
        let dir = temp_config_dir();
        let secrets = MemorySecretStore::default();

        assert!(list_in_dir(&dir).unwrap().is_empty());

        // First profile automatically becomes active even if is_active=false.
        let p1 = sample_profile("studio-local", "http://127.0.0.1:8765/", false);
        secrets.set("studio-local", "secret-token-1").unwrap();
        let after_p1 = upsert_in_dir(&dir, p1).unwrap();
        assert_eq!(after_p1.len(), 1);
        assert!(after_p1[0].is_active);
        assert_eq!(after_p1[0].bridge, "http://127.0.0.1:8765");

        // Second profile with canonicalized CA fingerprint becomes active.
        let mut p2 = sample_profile("lan-host", "https://lan.example.test:8766/", true);
        p2.ca_fingerprint =
            Some("sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef".into());
        secrets.set("lan-host", "secret-token-2").unwrap();
        let after_p2 = upsert_in_dir(&dir, p2).unwrap();
        assert_eq!(after_p2.len(), 2);
        assert!(!after_p2[0].is_active);
        assert!(after_p2[1].is_active);
        assert!(after_p2[1]
            .ca_fingerprint
            .as_deref()
            .unwrap()
            .starts_with("SHA256:01:23:45:"));

        // Ensure profiles.json on disk never contains any secret tokens.
        let raw_json = fs::read_to_string(profiles_path(&dir)).unwrap();
        assert!(!raw_json.contains("secret-token-1"));
        assert!(!raw_json.contains("secret-token-2"));

        // Switch active back to studio-local.
        let switched = set_active_in_dir(&dir, "studio-local").unwrap();
        assert!(
            switched
                .iter()
                .find(|p| p.id == "studio-local")
                .unwrap()
                .is_active
        );
        assert!(
            !switched
                .iter()
                .find(|p| p.id == "lan-host")
                .unwrap()
                .is_active
        );

        // Deleting active profile deletes its keychain secret and promotes the remaining profile.
        let remaining = delete_in_dir(&dir, &secrets, "studio-local").unwrap();
        assert_eq!(remaining.len(), 1);
        assert_eq!(remaining[0].id, "lan-host");
        assert!(remaining[0].is_active);
        assert_eq!(secrets.get("studio-local").unwrap(), None);
        assert_eq!(
            secrets.get("lan-host").unwrap().as_deref(),
            Some("secret-token-2")
        );

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_invalid_profile_urls_ids_and_fingerprints() {
        let dir = temp_config_dir();

        // Remote plain HTTP rejected.
        let bad_http = sample_profile("remote", "http://example.test:8765", true);
        assert!(upsert_in_dir(&dir, bad_http).is_err());

        // Bad profile ID rejected.
        let bad_id = sample_profile("../evil", "https://example.test", true);
        assert!(upsert_in_dir(&dir, bad_id).is_err());

        // CA fingerprint on HTTP rejected.
        let mut bad_fp_http = sample_profile("local", "http://127.0.0.1:8765", true);
        bad_fp_http.ca_fingerprint =
            Some("SHA256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef".into());
        assert!(upsert_in_dir(&dir, bad_fp_http).is_err());

        // Unknown profile on set_active rejected.
        assert!(set_active_in_dir(&dir, "missing").is_err());

        let _ = fs::remove_dir_all(&dir);
    }
}
