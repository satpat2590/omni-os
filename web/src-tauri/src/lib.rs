//! Omni Desktop Tauri 2 library entrypoint.

pub mod keychain;
pub mod lan_http;
pub mod launcher;
pub mod profiles;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .manage(profiles::ProfileLock::default())
        .invoke_handler(tauri::generate_handler![
            keychain::keychain_get_secret,
            keychain::keychain_set_secret,
            keychain::keychain_delete_secret,
            profiles::profiles_list,
            profiles::profiles_upsert,
            profiles::profiles_delete,
            profiles::profiles_set_active,
            lan_http::lan_fetch,
            launcher::check_domain_app,
            launcher::launch_domain_app,
        ])
        .run(tauri::generate_context!())
        .expect("Omni Desktop failed to start");
}
