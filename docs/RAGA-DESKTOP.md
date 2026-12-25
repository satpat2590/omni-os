# Raga desktop distribution

Raga runs independently. On Windows, extract the Windows artifact and run the setup executable. Launch Raga and start in Producer without signing in. Choose **Omni** only if you want to pair with an existing [Raga host](RAGA-HOST.md). A desktop client can use an HTTPS host on a different machine, including a Mac running Omni. **Use this computer** selects the default loopback address on a machine already running the host. Installing the desktop app does not install a host.

On macOS, Raga is also an optional Omni domain. Adding `raga` through **Omni → Domains → Add domain** makes **Open Raga** available in the Omni application's Domains section. Install the Raga bundle in the current user's Applications directory, or register it with Launch Services by opening it once. The launcher checks the bundle identifier before opening. The installation never enrolls a device, enables Spotify, starts a tunnel or migrates a database.

## Desktop builds

The Raga desktop packages workflow runs on desktop and engine pull requests and on manual dispatch. Each runner checks the frontend, runs the native tests and packages the app using Tauri. Download the matching workflow artifact within seven days. CI produces a locally signed Mac application in a ZIP, a Windows NSIS installer and a Linux Debian package. These are development artifacts. Review the producing commit before opening them. External release requires separate signing and distribution review.

To build on a Mac follow the desktop README. To exercise the launcher without affecting a live installation, build the Omni profile in an isolated test home with a registered raga domain and place the signed app in that home's Applications directory. Confirm Open Raga starts the application. Remove it from the test home and confirm an unavailable application is reported without changing the registry.

## Dedicated HTTPS ingress

Only configure public access after host security review and explicit deployment approval. Keep the host bound to loopback. The example in `scripts/raga-nginx.example.conf` is an HTTP-context include for an isolated Nginx origin. Supply a dedicated hostname, trusted full certificate chain and key managed by the TLS terminator. Adjust the loopback upstream port only if the host service uses a different port. Never publish port 8614.

The example limits pairing and API requests separately, disables caching and request logging, bounds uploads, supports WebSocket upgrades and streams byte ranges. Apply the per-client limits at the outer edge if another proxy sits ahead of the origin. Never trust a client-supplied address header. Protect the route from shared caches, redirects and request logging at every hop. Run configuration validation before a separately approved reload.

Check the external route from an authorized test machine. An unauthenticated library request must return 401, a path outside the API must return 404, a paired stream range must return 206, and a revoked token must fail. Validate certificate renewal, connection limits and the absence of tokens, invitation codes and library data in logs. Monitor aggregate status codes and authenticated health. To withdraw access, revoke devices and disable the dedicated route with owner approval.
