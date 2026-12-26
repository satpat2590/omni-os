//! Omni Desktop Tauri 2 library entrypoint.

pub mod keychain;
pub mod lan_http;
pub mod launcher;
pub mod notifications;
pub mod profiles;
pub mod updater;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let context = tauri::generate_context!();
    // Release CI adds plugins.updater (public key and endpoint); other builds don't update themselves.
    let can_update = updater::configured(&context.config().plugins);
    let mut builder = tauri::Builder::default().plugin(tauri_plugin_notification::init());
    if can_update {
        builder = builder.plugin(tauri_plugin_updater::Builder::new().build());
    }
    builder
        .manage(lan_http::LanClients::default())
        .manage(profiles::ProfileLock::default())
        .manage(updater::UpdaterEnabled(can_update))
        .invoke_handler(tauri::generate_handler![
            keychain::keychain_available,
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
            updater::updater_check,
            updater::updater_install,
            notifications::notify_show,
        ])
        .run(context)
        .expect("Omni Desktop failed to start");
}
