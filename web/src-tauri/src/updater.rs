//! Desktop self-update through `tauri-plugin-updater`.
//!
//! A build carries the updater only when release CI gave it a public key and an endpoint
//! (`plugins.updater` in the merged Tauri config). Local and fork builds have neither, so the
//! plugin is not registered and these commands report `configured: false`. The plugin verifies
//! every download against the build's public key, and `requireSignedVersion` binds each
//! signature to the version it was made for, so a forged manifest can't roll the app back.

use serde::Serialize;
use tauri::{AppHandle, Runtime, State};
use tauri_plugin_updater::UpdaterExt;

/// Whether this build registered the updater plugin.
pub struct UpdaterEnabled(pub bool);

/// True when the merged Tauri config has an updater section with a public key.
pub fn configured(plugins: &tauri::utils::config::PluginConfig) -> bool {
    plugins
        .0
        .get("updater")
        .and_then(|cfg| cfg.get("pubkey"))
        .and_then(|key| key.as_str())
        .is_some_and(|key| !key.trim().is_empty())
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct AvailableUpdate {
    pub version: String,
    pub notes: Option<String>,
    pub date: Option<String>,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct UpdateStatus {
    pub configured: bool,
    pub current_version: String,
    pub available: Option<AvailableUpdate>,
}

fn current_version<R: Runtime>(app: &AppHandle<R>) -> String {
    app.package_info().version.to_string()
}

/// Ask the release endpoint whether a newer signed build exists. Never downloads anything.
#[tauri::command]
pub async fn updater_check<R: Runtime>(
    app: AppHandle<R>,
    enabled: State<'_, UpdaterEnabled>,
) -> Result<UpdateStatus, String> {
    let current = current_version(&app);
    if !enabled.0 {
        return Ok(UpdateStatus {
            configured: false,
            current_version: current,
            available: None,
        });
    }
    let updater = app
        .updater()
        .map_err(|e| format!("Updater unavailable: {e}"))?;
    let update = updater
        .check()
        .await
        .map_err(|e| format!("Could not check for updates: {e}"))?;
    Ok(UpdateStatus {
        configured: true,
        current_version: current,
        available: update.map(|u| AvailableUpdate {
            version: u.version.clone(),
            notes: u.body.clone(),
            date: u.date.map(|d| d.to_string()),
        }),
    })
}

/// Download the newer build, verify its signature, install it, and restart into it.
/// On Windows the installer closes the app itself; elsewhere the app restarts here.
#[tauri::command]
pub async fn updater_install<R: Runtime>(
    app: AppHandle<R>,
    enabled: State<'_, UpdaterEnabled>,
) -> Result<(), String> {
    if !enabled.0 {
        return Err("This build of Omni can't update itself.".into());
    }
    let updater = app
        .updater()
        .map_err(|e| format!("Updater unavailable: {e}"))?;
    let update = updater
        .check()
        .await
        .map_err(|e| format!("Could not check for updates: {e}"))?
        .ok_or_else(|| "Omni is already up to date.".to_string())?;
    update
        .download_and_install(|_, _| {}, || {})
        .await
        .map_err(|e| format!("Could not install the update: {e}"))?;
    app.restart();
}

#[cfg(test)]
mod tests {
    use super::*;
    use tauri::utils::config::PluginConfig;

    fn plugins(value: serde_json::Value) -> PluginConfig {
        serde_json::from_value(value).unwrap()
    }

    #[test]
    fn registers_the_updater_only_with_a_public_key() {
        assert!(!configured(&plugins(serde_json::json!({}))));
        assert!(!configured(&plugins(serde_json::json!({ "updater": {} }))));
        assert!(!configured(&plugins(
            serde_json::json!({ "updater": { "pubkey": "  " } })
        )));
        assert!(configured(&plugins(serde_json::json!({
            "updater": { "pubkey": "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWdu", "endpoints": [] }
        }))));
    }
}
