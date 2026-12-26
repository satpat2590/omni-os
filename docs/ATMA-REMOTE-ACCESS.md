# Remote Atma UI access

The Atma web app can be opened off the LAN. Two layers can sit in front of it. They solve different problems.

## Cloudflare Access vs app-managed WebAuthn

| | Cloudflare Access (or another reverse-proxy login) | App-managed WebAuthn (this change) |
|---|---|---|
| What it gates | Who may reach the HTTPS origin at all | Which verified device may use `/app/` after the origin is reachable |
| Identity | The proxy's IdP, service tokens, device posture | A passkey bound to one `atma_connections` row |
| REST / MCP | Unchanged: still needs `Authorization: Bearer` | Unchanged: cookie sessions are refused on `/mcp` and as bearer tokens |
| Works offline on the host LAN | Only if the proxy is not required for that path | Yes: leave `ATMA_PASSKEY_ORIGIN` unset and keep pairing or password sign-in |
| Stolen laptop with a live proxy cookie | Proxy session may still open the origin | Passkey user verification is required again after the eight-hour app session |
| Lost phone | Revoke the proxy identity | Revoke that one connection; other devices keep working |

Use Access when the origin should not be world-reachable. Use WebAuthn when a person opening `/app/` on a phone or laptop must prove a previously approved authenticator. The two stack: Access can sit in front, and the bridge still requires its own bearer credential or passkey session.

Password sign-in (`026_web_auth`) remains for hosts that want a username and password. Pairing codes remain for first-time bearer clients. MCP OAuth (`030_oauth_clients`) issues bearer access tokens for agents; it does not open a browser session for `/app/`.

## Device-bound vs synced passkeys

Atma accepts only **device-bound** credentials (`singleDevice`, backup-eligible false). A synced passkey (iCloud Keychain, Google Password Manager, 1Password) can appear on a device the owner never enrolled, so registration and sign-in both refuse it.

A physical FIDO2 key is device-bound and can be carried between computers. Each approved authenticator gets its own invite (`atma_agent.py invite NAME --passkey`) and its own connection, so one lost key can be revoked without touching the others.

## Browser and PWA support

Passkeys need a current browser, HTTPS (HTTP loopback is allowed for tests), discoverable credentials, and user verification (PIN, biometric, or security-key touch with UV).

| Surface | Enroll and sign in | Notes |
|---|---|---|
| Chromium desktop (Chrome, Edge) | Yes | Platform authenticator or USB/NFC key |
| Safari macOS / iOS 16+ | Yes | Installed PWA uses the same origin cookie |
| Firefox desktop | Yes | Platform authenticator or security key |
| Installed PWA | Yes | Same origin as the tab that enrolled |
| Omni desktop (Tauri) | No | Keeps bearer credentials in the OS keychain |
| Older browsers without `PublicKeyCredential` JSON helpers | No | Pair or use password sign-in |

The relying-party ID is the hostname of `ATMA_PASSKEY_ORIGIN`. The app must be opened at that exact origin.

## Session, CSRF, and revocation

1. The owner issues a passkey-only invite. `POST /api/pair` cannot redeem it.
2. The browser creates a key on the configured origin. The public key is stored against a scoped connection. The invite is consumed.
3. Sign-in uses a fresh one-time challenge and requires user verification.
4. Success sets `__Host-atma-session`: Secure, HttpOnly, SameSite=Strict, eight hours. The page stores only the connection id, name and permissions.
5. Cookie-authenticated writes must come from that origin (`Origin` header). Reads send `X-Atma-Connection` so a cookie cannot be pointed at another connection.
6. Settings lists each passkey device. Revoking the connection ends its sessions immediately. Sign-out deletes only the current session cookie.

Bearer REST and MCP clients, ordinary pairing, password sessions, and the offline check-in queue are unchanged. After a passkey session expires, queued check-ins stay until the same connection signs in again.

## UAT verification

Run these on a host with `ATMA_PASSKEY_ORIGIN` set to the public HTTPS app origin. Use a phone and a laptop that are not on the LAN.

- [ ] Fresh phone, off LAN: enroll with a new `--passkey` invite, open Today, add a task.
- [ ] Fresh laptop, off LAN: enroll a second invite; both devices appear in Settings and can be revoked separately.
- [ ] Browser restart: reopen `/app/`; the session cookie restores access without a new invite.
- [ ] Signed-out return: Sign out, then **Sign in with a passkey**; queued check-ins replay once.
- [ ] Expired invite: wait past `--minutes` (or use a spent code); enrollment fails with the same pairing error.
- [ ] Replayed invite: enroll once, try the same code again; refused.
- [ ] Unapproved device: a browser with no enrolled key cannot sign in; a syncable passkey is refused.
- [ ] Stolen session: copy is impossible from script (HttpOnly); after eight hours the cookie is refused; a write with a foreign `Origin` is 403.
- [ ] Lost-device revocation: revoke the phone connection in Settings or `atma_agent.py revoke`; the next phone request is 401; the laptop still works.
- [ ] Offline queue replay: queue a check-in offline, let the session expire, sign in with the same passkey; the check-in sends once with its original request id.
- [ ] REST/MCP compatibility: an ordinary invite still pairs; `Authorization: Bearer` still works for `/api` and `/mcp`; a passkey session cookie is not accepted as a bearer token.
