//! Local notifications for due routines. The webview never talks to the OS
//! notification center directly; it asks the shell, which uses the official
//! Tauri notification plugin.

use tauri::AppHandle;
use tauri_plugin_notification::NotificationExt;

const MAX_TITLE: usize = 120;
const MAX_BODY: usize = 240;

fn clip(value: &str, max: usize) -> String {
    value.chars().take(max).collect()
}

/// Show one local notification. Empty titles are refused so a caller cannot
/// fire a blank banner.
#[tauri::command]
pub fn notify_show(app: AppHandle, title: String, body: String) -> Result<(), String> {
    let title = title.trim();
    if title.is_empty() {
        return Err("Notification title must not be empty".into());
    }
    app.notification()
        .builder()
        .title(clip(title, MAX_TITLE))
        .body(clip(body.trim(), MAX_BODY))
        .show()
        .map_err(|_| "Could not show a local notification".to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clips_long_notification_text() {
        assert_eq!(clip("abcd", 3), "abc");
        assert_eq!(clip("ok", 10), "ok");
    }
}
