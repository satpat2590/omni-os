//! OS Keychain / Credential Manager storage for Bhasa Desktop (`org.omnios.bhasa`).
//!
//! Credentials live exclusively in the OS vault and are never logged or echoed in errors.

pub const KEYCHAIN_SERVICE: &str = "org.omnios.bhasa";
pub const MAX_ACCOUNT_LEN: usize = 64;
pub const MAX_SECRET_BYTES: usize = 16 * 1024;

pub fn validate_account_id(account_id: &str) -> Result<&str, String> {
    if account_id.is_empty() || account_id.len() > MAX_ACCOUNT_LEN {
        return Err(format!(
            "Account ID must be between 1 and {MAX_ACCOUNT_LEN} characters"
        ));
    }
    if !account_id
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    {
        return Err(
            "Account ID may contain only ASCII letters, digits, hyphens, and underscores".into(),
        );
    }
    Ok(account_id)
}

pub fn validate_secret(secret: &str) -> Result<&str, String> {
    if secret.trim().is_empty() {
        return Err("Secret must not be empty".into());
    }
    if secret.len() > MAX_SECRET_BYTES {
        return Err("Secret exceeds maximum allowed size".into());
    }
    Ok(secret)
}

pub trait SecretStore {
    fn get(&self, account_id: &str) -> Result<Option<String>, String>;
    fn set(&self, account_id: &str, secret: &str) -> Result<(), String>;
    fn delete(&self, account_id: &str) -> Result<(), String>;
}

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
const DESKTOP_KEYCHAIN: bool = true;
#[cfg(not(any(target_os = "macos", target_os = "windows", target_os = "linux")))]
const DESKTOP_KEYCHAIN: bool = false;

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
#[derive(Debug, Default, Clone, Copy)]
pub struct OsKeyringStore;

#[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
impl SecretStore for OsKeyringStore {
    fn get(&self, account_id: &str) -> Result<Option<String>, String> {
        let key = format!("bhasa:{}", validate_account_id(account_id)?);
        let entry = keyring::Entry::new(KEYCHAIN_SERVICE, &key)
            .map_err(|_| "Could not open OS keychain entry".to_string())?;
        match entry.get_password() {
            Ok(secret) => Ok(Some(secret)),
            Err(keyring::Error::NoEntry) => Ok(None),
            Err(_) => Err("Could not read credential from OS keychain".into()),
        }
    }

    fn set(&self, account_id: &str, secret: &str) -> Result<(), String> {
        let key = format!("bhasa:{}", validate_account_id(account_id)?);
        let valid = validate_secret(secret)?;
        let entry = keyring::Entry::new(KEYCHAIN_SERVICE, &key)
            .map_err(|_| "Could not open OS keychain entry".to_string())?;
        entry
            .set_password(valid)
            .map_err(|_| "Could not store credential in OS keychain".into())
    }

    fn delete(&self, account_id: &str) -> Result<(), String> {
        let key = format!("bhasa:{}", validate_account_id(account_id)?);
        let entry = keyring::Entry::new(KEYCHAIN_SERVICE, &key)
            .map_err(|_| "Could not open OS keychain entry".to_string())?;
        match entry.delete_credential() {
            Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
            Err(_) => Err("Could not remove credential from OS keychain".into()),
        }
    }
}

#[tauri::command]
pub fn bhasa_keychain_available() -> bool {
    DESKTOP_KEYCHAIN
}

#[tauri::command]
pub fn bhasa_keychain_get(account_id: String) -> Result<Option<String>, String> {
    #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
    {
        OsKeyringStore.get(&account_id)
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows", target_os = "linux")))]
    {
        let _ = account_id;
        Err("OS keychain is unavailable on this platform".into())
    }
}

#[tauri::command]
pub fn bhasa_keychain_set(account_id: String, secret: String) -> Result<(), String> {
    #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
    {
        OsKeyringStore.set(&account_id, &secret)
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows", target_os = "linux")))]
    {
        let _ = (account_id, secret);
        Err("OS keychain is unavailable on this platform".into())
    }
}

#[tauri::command]
pub fn bhasa_keychain_delete(account_id: String) -> Result<(), String> {
    #[cfg(any(target_os = "macos", target_os = "windows", target_os = "linux"))]
    {
        OsKeyringStore.delete(&account_id)
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows", target_os = "linux")))]
    {
        let _ = account_id;
        Err("OS keychain is unavailable on this platform".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;
    use std::sync::Mutex;

    #[derive(Default)]
    struct MockStore(Mutex<HashMap<String, String>>);

    impl SecretStore for MockStore {
        fn get(&self, account_id: &str) -> Result<Option<String>, String> {
            let id = validate_account_id(account_id)?;
            Ok(self.0.lock().unwrap().get(id).cloned())
        }
        fn set(&self, account_id: &str, secret: &str) -> Result<(), String> {
            let id = validate_account_id(account_id)?;
            let val = validate_secret(secret)?;
            self.0
                .lock()
                .unwrap()
                .insert(id.to_string(), val.to_string());
            Ok(())
        }
        fn delete(&self, account_id: &str) -> Result<(), String> {
            let id = validate_account_id(account_id)?;
            self.0.lock().unwrap().remove(id);
            Ok(())
        }
    }

    #[test]
    fn round_trips_secrets_and_rejects_bad_inputs() {
        let store = MockStore::default();
        assert_eq!(store.get("conn_1").unwrap(), None);
        store.set("conn_1", "tok-secret").unwrap();
        assert_eq!(store.get("conn_1").unwrap().as_deref(), Some("tok-secret"));
        store.delete("conn_1").unwrap();
        assert_eq!(store.get("conn_1").unwrap(), None);

        assert!(store.set("", "tok").is_err());
        assert!(store.set("../bad", "tok").is_err());
        assert!(store.set("conn_1", "   ").is_err());
    }
}
