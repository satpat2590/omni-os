import {
  Bot,
  Laptop,
  LogOut,
  Moon,
  Shield,
  SlidersHorizontal,
  Sun,
  UserPlus,
  Users,
  XCircle,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { api, type Connection, type ConnectionSummary, can, type WebUser } from "../api/client";
import { Plugins } from "./Plugins";

interface Props {
  conn: Connection;
  theme: "dark" | "light";
  onThemeChange: (theme: "dark" | "light") => void;
  onSignOut: () => Promise<void> | void;
  onFlash: (message: string | null) => void;
}

function formatDate(iso: string | null | undefined): string {
  if (!iso) return "Never";
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function isWebSessionName(name: string): boolean {
  return name.trim().toLowerCase().startsWith("web:");
}

export function Settings({ conn, theme, onThemeChange, onSignOut, onFlash }: Props) {
  const isOwner = can(conn, "manage") && can(conn, "confirm");
  const roleLabel = conn.role ?? (isOwner ? "owner" : "viewer");
  const identityLabel = conn.displayName || conn.username || conn.name;

  const [signingOut, setSigningOut] = useState(false);
  const [confirmSignOut, setConfirmSignOut] = useState(false);

  // Connected Guides & Devices
  const [connections, setConnections] = useState<ConnectionSummary[] | null>(null);
  const [connError, setConnError] = useState<string | null>(null);
  const [revokingId, setRevokingId] = useState<string | null>(null);

  // Invited Viewers & Accounts (owner-only)
  const [users, setUsers] = useState<WebUser[] | null>(null);
  const [usersError, setUsersError] = useState<string | null>(null);
  const [newUsername, setNewUsername] = useState("");
  const [newDisplayName, setNewDisplayName] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [newRole, setNewRole] = useState<"viewer" | "owner">("viewer");
  const [savingUser, setSavingUser] = useState(false);
  const [disablingUser, setDisablingUser] = useState<string | null>(null);

  const loadConnections = useCallback(async () => {
    try {
      const list = await api.listConnections(conn);
      setConnections(list);
      setConnError(null);
    } catch (err) {
      setConnError((err as Error).message);
      setConnections([]);
    }
  }, [conn]);

  const loadUsers = useCallback(async () => {
    if (!isOwner) return;
    try {
      const list = await api.listWebUsers(conn);
      setUsers(list);
      setUsersError(null);
    } catch (err) {
      setUsersError((err as Error).message);
      setUsers([]);
    }
  }, [conn, isOwner]);

  useEffect(() => {
    loadConnections();
  }, [loadConnections]);

  useEffect(() => {
    if (isOwner) loadUsers();
  }, [isOwner, loadUsers]);

  async function handleSignOut() {
    setSigningOut(true);
    try {
      await onSignOut();
    } finally {
      setSigningOut(false);
    }
  }

  async function handleRevoke(target: ConnectionSummary) {
    setRevokingId(target.id);
    try {
      await api.revokeConnection(conn, target.id);
      onFlash(`Revoked “${target.name}”.`);
      await loadConnections();
    } catch (err) {
      onFlash((err as Error).message);
    } finally {
      setRevokingId(null);
    }
  }

  async function handleCreateUser(event: FormEvent) {
    event.preventDefault();
    if (!newUsername.trim() || !newPassword) return;
    setSavingUser(true);
    setUsersError(null);
    try {
      const created = await api.upsertWebUser(conn, {
        username: newUsername.trim(),
        display_name: newDisplayName.trim(),
        password: newPassword,
        role: newRole,
      });
      onFlash(`Saved account “${created.username}” (${created.role}).`);
      setNewUsername("");
      setNewDisplayName("");
      setNewPassword("");
      setNewRole("viewer");
      await loadUsers();
    } catch (err) {
      setUsersError((err as Error).message);
    } finally {
      setSavingUser(false);
    }
  }

  async function handleDisableUser(username: string) {
    setDisablingUser(username);
    setUsersError(null);
    try {
      await api.disableWebUser(conn, username);
      onFlash(`Disabled account “${username}” and revoked its web sessions.`);
      await Promise.all([loadUsers(), loadConnections()]);
    } catch (err) {
      setUsersError((err as Error).message);
    } finally {
      setDisablingUser(null);
    }
  }

  const activeConnections = (connections ?? []).filter((c) => c.active);
  const externalGuides = activeConnections.filter((c) => !isWebSessionName(c.name));
  const webSessions = activeConnections.filter((c) => isWebSessionName(c.name));

  return (
    <section
      aria-labelledby="settings-title"
      className="mx-auto max-w-4xl space-y-8 px-4 py-6 pb-24 sm:px-6 md:pb-12"
    >
      <div>
        <p className="sanctuary-section-label mb-1 inline-flex items-center gap-1.5">
          <SlidersHorizontal className="h-3 w-3" style={{ color: "var(--accent-emerald)" }} />
          Sanctuary Control
        </p>
        <h1 id="settings-title" className="font-display text-3xl font-semibold tracking-tight">
          Settings
        </h1>
      </div>

      {/* 1. Account & Appearance */}
      <section aria-labelledby="account-heading" className="sanctuary-glass space-y-6 rounded-2xl p-5 sm:p-6">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <h2 id="account-heading" className="font-display text-xl font-semibold">
              Account &amp; Appearance
            </h2>
            <p className="text-sm" style={{ color: "var(--ink-secondary)" }}>
              Your active session on this device and the sanctuary atmosphere.
            </p>
          </div>
          <span
            className="sanctuary-pill"
            style={{
              background: isOwner ? "var(--accent-emerald-soft)" : "var(--accent-sapphire-soft)",
              borderColor: isOwner
                ? "color-mix(in srgb, var(--accent-emerald) 40%, transparent)"
                : "color-mix(in srgb, var(--accent-sapphire) 40%, transparent)",
              color: isOwner ? "var(--accent-emerald)" : "var(--accent-sapphire)",
            }}
          >
            <Shield className="h-3 w-3" aria-hidden="true" />
            {roleLabel}
          </span>
        </div>

        <dl className="grid gap-3 text-sm sm:grid-cols-[max-content_1fr] sm:gap-x-6 sm:gap-y-3">
          <dt style={{ color: "var(--ink-muted)" }}>Signed in as</dt>
          <dd className="font-medium" style={{ color: "var(--ink-primary)" }}>
            {identityLabel}
            {conn.name !== identityLabel && (
              <span className="ml-2 font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
                ({conn.name})
              </span>
            )}
          </dd>
          <dt style={{ color: "var(--ink-muted)" }}>Bridge</dt>
          <dd className="break-all font-mono text-xs sm:text-sm" style={{ color: "var(--ink-primary)" }}>
            {conn.bridge}
          </dd>
          <dt style={{ color: "var(--ink-muted)" }}>Permissions</dt>
          <dd className="flex flex-wrap gap-1.5">
            {conn.permissions.map((perm) => (
              <span key={perm} className="sanctuary-pill font-mono text-[11px]">
                {perm}
              </span>
            ))}
          </dd>
        </dl>

        {/* Theme Switcher */}
        <fieldset className="space-y-2.5 border-t pt-5" style={{ borderColor: "var(--border-subtle)" }}>
          <legend className="sanctuary-section-label">Atmosphere</legend>
          <div className="grid gap-3 sm:grid-cols-2">
            <button
              type="button"
              aria-pressed={theme === "dark"}
              onClick={() => onThemeChange("dark")}
              className="flex items-center gap-3 rounded-xl p-3.5 text-left transition-all"
              style={{
                background: theme === "dark" ? "var(--accent-emerald-soft)" : "var(--surface-2)",
                border: `1px solid ${theme === "dark" ? "var(--accent-emerald)" : "var(--border-subtle)"}`,
              }}
            >
              <span
                className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg"
                style={{
                  background: "#080d0c",
                  color: "#34d399",
                  border: "1px solid rgba(214,232,224,0.16)",
                }}
              >
                <Moon className="h-4 w-4" />
              </span>
              <span className="min-w-0">
                <span className="block text-sm font-semibold" style={{ color: "var(--ink-primary)" }}>
                  Twilight Sanctuary
                </span>
                <span className="block text-xs" style={{ color: "var(--ink-secondary)" }}>
                  Deep nocturnal conservatory
                </span>
              </span>
            </button>

            <button
              type="button"
              aria-pressed={theme === "light"}
              onClick={() => onThemeChange("light")}
              className="flex items-center gap-3 rounded-xl p-3.5 text-left transition-all"
              style={{
                background: theme === "light" ? "var(--accent-emerald-soft)" : "var(--surface-2)",
                border: `1px solid ${theme === "light" ? "var(--accent-emerald)" : "var(--border-subtle)"}`,
              }}
            >
              <span
                className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg"
                style={{ background: "#f4f1e8", color: "#059669", border: "1px solid rgba(22,36,28,0.14)" }}
              >
                <Sun className="h-4 w-4" />
              </span>
              <span className="min-w-0">
                <span className="block text-sm font-semibold" style={{ color: "var(--ink-primary)" }}>
                  Sunlit Conservatory
                </span>
                <span className="block text-xs" style={{ color: "var(--ink-secondary)" }}>
                  Warm daylight botanical paper
                </span>
              </span>
            </button>
          </div>
        </fieldset>

        {/* Sign out */}
        <div
          className="flex flex-wrap items-center justify-between gap-3 border-t pt-5"
          style={{ borderColor: "var(--border-subtle)" }}
        >
          <p className="max-w-md text-xs leading-relaxed" style={{ color: "var(--ink-muted)" }}>
            Signing out revokes this browser&apos;s session on the bridge and clears local cached data and any
            unsent check-ins from this device.
          </p>
          {confirmSignOut ? (
            <div className="flex items-center gap-2">
              <button
                type="button"
                className="sanctuary-btn-danger"
                disabled={signingOut}
                onClick={handleSignOut}
              >
                <LogOut className="h-4 w-4" />
                {signingOut ? "Signing out…" : "Yes, sign out"}
              </button>
              <button
                type="button"
                className="sanctuary-btn-ghost"
                disabled={signingOut}
                onClick={() => setConfirmSignOut(false)}
              >
                Cancel
              </button>
            </div>
          ) : (
            <button type="button" className="sanctuary-btn-ghost" onClick={() => setConfirmSignOut(true)}>
              <LogOut className="h-4 w-4" />
              Sign out
            </button>
          )}
        </div>
      </section>

      {/* 2. Connected Guides & Devices */}
      <section aria-labelledby="connections-heading" className="space-y-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Bot className="h-4 w-4" style={{ color: "var(--accent-sapphire)" }} aria-hidden="true" />
            <h2 id="connections-heading" className="font-display text-xl font-semibold">
              Connected Guides &amp; Devices
            </h2>
          </div>
          <p className="text-sm" style={{ color: "var(--ink-secondary)" }}>
            External AI guides (MCP agents, bots) and signed-in web devices connected to your Atma bridge.
          </p>
        </div>

        {connError && (
          <p
            role="alert"
            className="rounded-xl px-4 py-3 text-sm"
            style={{
              background: "var(--accent-rose-soft)",
              border: "1px solid color-mix(in srgb, var(--accent-rose) 38%, transparent)",
              color: "var(--accent-rose)",
            }}
          >
            {connError}
          </p>
        )}

        {connections === null ? (
          <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
            Loading connections…
          </p>
        ) : activeConnections.length === 0 ? (
          <div className="sanctuary-card p-5 text-sm" style={{ color: "var(--ink-secondary)" }}>
            No active connections found.
          </div>
        ) : (
          <div className="space-y-4">
            {[
              { label: "External guides & agents", items: externalGuides, kind: "guide" as const },
              { label: "Web sessions & devices", items: webSessions, kind: "web" as const },
            ]
              .filter((group) => group.items.length > 0)
              .map((group) => (
                <div key={group.label} className="space-y-2">
                  <h3 className="sanctuary-section-label">{group.label}</h3>
                  <ul className="space-y-2">
                    {group.items.map((item) => (
                      <li
                        key={item.id}
                        className="sanctuary-card flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between"
                      >
                        <div className="min-w-0 space-y-1.5">
                          <div className="flex flex-wrap items-center gap-2">
                            {group.kind === "guide" ? (
                              <Bot className="h-4 w-4 shrink-0" style={{ color: "var(--accent-sapphire)" }} />
                            ) : (
                              <Laptop
                                className="h-4 w-4 shrink-0"
                                style={{ color: "var(--accent-emerald)" }}
                              />
                            )}
                            <span className="font-semibold" style={{ color: "var(--ink-primary)" }}>
                              {item.name}
                            </span>
                            {item.is_current && (
                              <span
                                className="sanctuary-pill"
                                style={{
                                  background: "var(--accent-emerald-soft)",
                                  borderColor: "color-mix(in srgb, var(--accent-emerald) 40%, transparent)",
                                  color: "var(--accent-emerald)",
                                }}
                              >
                                This device
                              </span>
                            )}
                          </div>
                          <div className="flex flex-wrap items-center gap-1.5 text-xs">
                            <span className="font-mono-num" style={{ color: "var(--ink-muted)" }}>
                              Last used: {formatDate(item.last_used_at)}
                            </span>
                            {item.permissions.map((perm) => (
                              <span key={perm} className="sanctuary-pill font-mono text-[11px]">
                                {perm}
                              </span>
                            ))}
                          </div>
                        </div>

                        {isOwner && !item.is_current && item.active && (
                          <button
                            type="button"
                            className="sanctuary-btn-danger shrink-0 px-3 py-1.5 text-xs"
                            disabled={revokingId === item.id}
                            onClick={() => handleRevoke(item)}
                            aria-label={`Revoke ${item.name}`}
                          >
                            <XCircle className="h-3.5 w-3.5" />
                            {revokingId === item.id ? "Revoking…" : "Revoke"}
                          </button>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
          </div>
        )}
      </section>

      {/* 3. Invited Viewers & Accounts (owner-only) */}
      {isOwner && (
        <section aria-labelledby="accounts-heading" className="space-y-4">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <Users className="h-4 w-4" style={{ color: "var(--accent-amber)" }} aria-hidden="true" />
              <h2 id="accounts-heading" className="font-display text-xl font-semibold">
                Invited Viewers &amp; Accounts
              </h2>
            </div>
            <p className="text-sm" style={{ color: "var(--ink-secondary)" }}>
              Share a read-only viewer login for accountability partners, or manage your owner web accounts.
            </p>
          </div>

          {usersError && (
            <p
              role="alert"
              className="rounded-xl px-4 py-3 text-sm"
              style={{
                background: "var(--accent-rose-soft)",
                border: "1px solid color-mix(in srgb, var(--accent-rose) 38%, transparent)",
                color: "var(--accent-rose)",
              }}
            >
              {usersError}
            </p>
          )}

          {/* Existing users list */}
          {users === null ? (
            <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
              Loading accounts…
            </p>
          ) : users.length > 0 ? (
            <ul className="space-y-2">
              {users.map((user) => (
                <li
                  key={user.id}
                  className="sanctuary-card flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold" style={{ color: "var(--ink-primary)" }}>
                        {user.display_name || user.username}
                      </span>
                      <span className="font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
                        @{user.username}
                      </span>
                      <span
                        className="sanctuary-pill"
                        style={
                          user.role === "owner"
                            ? {
                                background: "var(--accent-emerald-soft)",
                                borderColor: "color-mix(in srgb, var(--accent-emerald) 40%, transparent)",
                                color: "var(--accent-emerald)",
                              }
                            : {
                                background: "var(--accent-sapphire-soft)",
                                borderColor: "color-mix(in srgb, var(--accent-sapphire) 40%, transparent)",
                                color: "var(--accent-sapphire)",
                              }
                        }
                      >
                        {user.role}
                      </span>
                      {!user.is_active && (
                        <span
                          className="sanctuary-pill"
                          style={{
                            background: "var(--accent-rose-soft)",
                            borderColor: "color-mix(in srgb, var(--accent-rose) 38%, transparent)",
                            color: "var(--accent-rose)",
                          }}
                        >
                          Disabled
                        </span>
                      )}
                    </div>
                    <p className="font-mono-num text-xs" style={{ color: "var(--ink-muted)" }}>
                      Last sign-in: {formatDate(user.last_login_at)}
                    </p>
                  </div>

                  {user.is_active && user.username !== conn.username && (
                    <button
                      type="button"
                      className="sanctuary-btn-danger shrink-0 px-3 py-1.5 text-xs"
                      disabled={disablingUser === user.username}
                      onClick={() => handleDisableUser(user.username)}
                      aria-label={`Disable ${user.username}`}
                    >
                      {disablingUser === user.username ? "Disabling…" : "Disable"}
                    </button>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <div className="sanctuary-card p-5 text-sm" style={{ color: "var(--ink-secondary)" }}>
              No web accounts configured yet. Add an owner or viewer login below.
            </div>
          )}

          {/* Add / Update account form */}
          <form onSubmit={handleCreateUser} className="sanctuary-card space-y-4 p-5">
            <h3
              className="flex items-center gap-2 text-sm font-semibold"
              style={{ color: "var(--ink-primary)" }}
            >
              <UserPlus className="h-4 w-4" style={{ color: "var(--accent-emerald)" }} aria-hidden="true" />
              Add or update a login
            </h3>

            <div className="grid gap-3.5 sm:grid-cols-2">
              <label
                className="block space-y-1 text-xs font-medium"
                style={{ color: "var(--ink-secondary)" }}
              >
                <span>Username</span>
                <input
                  className="sanctuary-input text-sm"
                  value={newUsername}
                  onChange={(e) => setNewUsername(e.target.value)}
                  placeholder="partner"
                  autoCapitalize="none"
                  spellCheck={false}
                  required
                />
              </label>

              <label
                className="block space-y-1 text-xs font-medium"
                style={{ color: "var(--ink-secondary)" }}
              >
                <span>Display name</span>
                <input
                  className="sanctuary-input text-sm"
                  value={newDisplayName}
                  onChange={(e) => setNewDisplayName(e.target.value)}
                  placeholder="Optional label"
                />
              </label>

              <label
                className="block space-y-1 text-xs font-medium"
                style={{ color: "var(--ink-secondary)" }}
              >
                <span>Password</span>
                <input
                  type="password"
                  className="sanctuary-input text-sm"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  placeholder="At least 8 characters"
                  minLength={8}
                  required
                />
              </label>

              <label
                className="block space-y-1 text-xs font-medium"
                style={{ color: "var(--ink-secondary)" }}
              >
                <span>Role</span>
                <select
                  className="sanctuary-input text-sm"
                  value={newRole}
                  onChange={(e) => setNewRole(e.target.value as "viewer" | "owner")}
                >
                  <option value="viewer">Viewer (read-only Soul Tree &amp; History)</option>
                  <option value="owner">Owner (full access)</option>
                </select>
              </label>
            </div>

            <div>
              <button
                type="submit"
                className="sanctuary-btn-primary text-xs"
                disabled={savingUser || !newUsername.trim() || newPassword.length < 8}
              >
                <UserPlus className="h-3.5 w-3.5" />
                {savingUser ? "Saving…" : "Add account"}
              </button>
            </div>
          </form>
        </section>
      )}

      {/* 4. Plugins */}
      <div className="border-t pt-8" style={{ borderColor: "var(--border-subtle)" }}>
        <Plugins conn={conn} canManage={can(conn, "manage")} onFlash={onFlash} embedded />
      </div>
    </section>
  );
}
