//! Bhasa Desktop Tauri 2 library entrypoint (`org.omnios.bhasa`).

pub mod host;
pub mod http;
pub mod keychain;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![
            http::bhasa_fetch,
            host::bhasa_launcher_host,
            host::bhasa_validate_bridge_origin,
            keychain::bhasa_keychain_available,
            keychain::bhasa_keychain_get,
            keychain::bhasa_keychain_set,
            keychain::bhasa_keychain_delete,
        ])
        .run(tauri::generate_context!())
        .expect("Bhasa Desktop failed to start");
}
