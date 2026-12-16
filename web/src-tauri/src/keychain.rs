//! OS Keychain secret storage for Omni host profiles.
//!
//! Credentials live exclusively in the operating system's secure vault
//! (macOS Keychain, Windows Credential Manager, or Linux Secret Service)
//! under service `org.omnios.omni`. Secrets are never logged or echoed in
//! error messages.

pub const KEYCHAIN_SERVICE: &str = "org.omnios.omni";
pub const MAX_PROFILE_ID_LEN: usize = 64;
pub const MAX_SECRET_BYTES: usize = 16 * 1024;

/// Strictly validate a host profile identifier before using it as a keychain
/// account name or profile key.
pub fn validate_profile_id(profile_id: &str) -> Result<&str, String> {
    if profile_id.is_empty() || profile_id.len() > MAX_PROFILE_ID_LEN {
        return Err(format!(
            "Profile ID must be between 1 and {MAX_PROFILE_ID_LEN} characters"
        ));
    }
    if !profile_id
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    {
        return Err(
            "Profile ID may contain only ASCII letters, digits, hyphens, and underscores".into(),
        );
    }
    Ok(profile_id)
}

/// Validate that a secret payload is non-empty and within a reasonable size cap.
pub fn validate_secret(secret: &str) -> Result<&str, String> {
    if secret.trim().is_empty() {
        return Err("Secret must not be empty".into());
    }
    if secret.len() > MAX_SECRET_BYTES {
        return Err("Secret exceeds maximum allowed size".into());
    }
    Ok(secret)
}

fn account_key(profile_id: &str) -> Result<String, String> {
    let id = validate_profile_id(profile_id)?;
    Ok(format!("profile:{id}"))
}

/// Storage abstraction so unit tests can verify profile/secret lifecycle
/// without mutating the developer's real OS Keychain.
pub trait SecretStore {
    fn get(&self, profile_id: &str) -> Result<Option<String>, String>;
    fn set(&self, profile_id: &str, secret: &str) -> Result<(), String>;
    fn delete(&self, profile_id: &str) -> Result<(), String>;
}

/// Native OS Keychain / Credential Manager store backed by `keyring`.
#[derive(Debug, Default, Clone, Copy)]
pub struct OsKeyringStore;

impl SecretStore for OsKeyringStore {
    fn get(&self, profile_id: &str) -> Result<Option<String>, String> {
        let account = account_key(profile_id)?;
        let entry = keyring::Entry::new(KEYCHAIN_SERVICE, &account)
            .map_err(|_| "Could not open OS keychain entry".to_string())?;
        match entry.get_password() {
            Ok(secret) => Ok(Some(secret)),
            Err(keyring::Error::NoEntry) => Ok(None),
            Err(_) => Err("Could not read credential from OS keychain".into()),
        }
    }

    fn set(&self, profile_id: &str, secret: &str) -> Result<(), String> {
        let account = account_key(profile_id)?;
        let validated = validate_secret(secret)?;
        let entry = keyring::Entry::new(KEYCHAIN_SERVICE, &account)
            .map_err(|_| "Could not open OS keychain entry".to_string())?;
        entry
            .set_password(validated)
            .map_err(|_| "Could not store credential in OS keychain".to_string())
    }

    fn delete(&self, profile_id: &str) -> Result<(), String> {
        let account = account_key(profile_id)?;
        let entry = keyring::Entry::new(KEYCHAIN_SERVICE, &account)
            .map_err(|_| "Could not open OS keychain entry".to_string())?;
        match entry.delete_credential() {
            Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
            Err(_) => Err("Could not delete credential from OS keychain".into()),
        }
    }
}

#[tauri::command]
pub fn keychain_get_secret(profile_id: String) -> Result<Option<String>, String> {
    OsKeyringStore.get(&profile_id)
}

#[tauri::command]
pub fn keychain_set_secret(profile_id: String, secret: String) -> Result<(), String> {
    OsKeyringStore.set(&profile_id, &secret)
}

#[tauri::command]
pub fn keychain_delete_secret(profile_id: String) -> Result<(), String> {
    OsKeyringStore.delete(&profile_id)
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use std::collections::HashMap;
    use std::sync::Mutex;

    #[derive(Default)]
    pub struct MemorySecretStore {
        entries: Mutex<HashMap<String, String>>,
    }

    impl SecretStore for MemorySecretStore {
        fn get(&self, profile_id: &str) -> Result<Option<String>, String> {
            let key = account_key(profile_id)?;
            Ok(self.entries.lock().unwrap().get(&key).cloned())
        }

        fn set(&self, profile_id: &str, secret: &str) -> Result<(), String> {
            let key = account_key(profile_id)?;
            let validated = validate_secret(secret)?;
            self.entries
                .lock()
                .unwrap()
                .insert(key, validated.to_string());
            Ok(())
        }

        fn delete(&self, profile_id: &str) -> Result<(), String> {
            let key = account_key(profile_id)?;
            self.entries.lock().unwrap().remove(&key);
            Ok(())
        }
    }

    #[test]
    fn accepts_valid_profile_ids() {
        assert_eq!(validate_profile_id("home-mac_01").unwrap(), "home-mac_01");
        let max_id = "a".repeat(MAX_PROFILE_ID_LEN);
        assert_eq!(validate_profile_id(&max_id).unwrap(), max_id.as_str());
    }

    #[test]
    fn rejects_invalid_profile_ids() {
        for bad in [
            "",
            "has space",
            "../escape",
            "host.local",
            "slash/id",
            "back\\slash",
            "null\0byte",
            "emoji-🔑",
            &"x".repeat(MAX_PROFILE_ID_LEN + 1),
        ] {
            assert!(
                validate_profile_id(bad).is_err(),
                "expected rejection for {bad:?}"
            );
        }
    }

    #[test]
    fn validates_secrets_without_echoing() {
        assert!(validate_secret("").is_err());
        assert!(validate_secret("   \t\n").is_err());
        let huge = "s".repeat(MAX_SECRET_BYTES + 1);
        let err = validate_secret(&huge).unwrap_err();
        assert!(!err.contains(&huge));
        assert_eq!(validate_secret("atma_tok_valid").unwrap(), "atma_tok_valid");
    }

    #[test]
    fn memory_secret_store_round_trip() {
        let store = MemorySecretStore::default();
        assert_eq!(store.get("primary").unwrap(), None);
        store.set("primary", "tok-example-123").unwrap();
        assert_eq!(
            store.get("primary").unwrap().as_deref(),
            Some("tok-example-123")
        );
        store.delete("primary").unwrap();
        assert_eq!(store.get("primary").unwrap(), None);
        // Deleting a missing entry is idempotent.
        store.delete("primary").unwrap();
    }
}
