# Shadowing permissions

Use HTTPS or localhost for browser microphone capture. The desktop wrapper needs microphone permission for its webview. On macOS include NSMicrophoneUsageDescription and enable audio input for sandboxed or hardened builds. On Windows verify microphone access for desktop apps and WebView2. Allow only the bundled app origin to request input.

Verify that opening the pack and playing reference tones require no microphone. Choose Try with microphone, then test permission denial, silence, Stop and skip, navigation away and automatic completion. The input indicator should clear after capture. Network inspection should show only pack and reference reads during shadowing. No voice samples or pitch measurements are uploaded.
