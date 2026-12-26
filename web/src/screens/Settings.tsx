import {
  Bot,
  CalendarDays,
  Laptop,
  LogOut,
  Moon,
  Plus,
  Server,
  Shield,
  SlidersHorizontal,
  Sun,
  Trash2,
  UserPlus,
  Users,
  XCircle,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { api, type Connection, type ConnectionSummary, can, type WebUser } from "../api/client";
import { notificationsEnabled, setNotificationsEnabled } from "../dueRoutines";
import { type HostProfile, platform } from "../platform";
import { CalendarFeed } from "./CalendarFeed";
import { Plugins } from "./Plugins";

interface Props {
  conn: Connection;
  theme: "dark" | "light";
  onThemeChange: (theme: "dark" | "light") => void;
  onSignOut: () => Promise<void> | void;
  onFlash: (message: string | null) => void;
  showPlugins?: boolean;
  profiles?: HostProfile[];
  onSwitchProfile?: (profileId: string) => void;
  onDeleteProfile?: (profileId: string) => void;
  onAddHostProfile?: () => void;
}

function formatDate(iso: string | null | undefined): string {
  if (!iso) return "Never";
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function isWebSessionName(name: string): boolean {
  return name.trim().toLowerCase().startsWith("web:");
}

export function Settings({
  conn,
  theme,
  onThemeChange,
  onSignOut,
  onFlash,
  showPlugins = true,
  profiles = [],
  onSwitchProfile,
  onDeleteProfile,
  onAddHostProfile,
}: Props) {
  const isOwner = can(conn, "manage") && can(conn, "confirm");
  const isDesktopMultiHost = platform.capabilities.multiHost;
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
  const [dueNotices, setDueNotices] = useState(() => notificationsEnabled());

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
  const isFeed = (c: ConnectionSummary) => c.permissions.includes("calendar_feed");
  const calendarFeeds = activeConnections.filter(isFeed);
  const externalGuides = activeConnections.filter(
    (c) => !isWebSessionName(c.name) && !isFeed(c) && !c.passkey,
  );
  const webSessions = activeConnections.filter((c) => isWebSessionName(c.name) || Boolean(c.passkey));

  return (
    <section
      aria-labelledby="settings-title"
      className="mx-auto max-w-4xl space-y-8 px-4 py-6 pb-24 sm:px-6 md:pb-12"
    >
      <div className="border-b pb-5" style={{ borderColor: "var(--border-subtle)" }}>
        <p className="studio-cap mb-1.5 inline-flex items-center gap-1.5">
          <SlidersHorizontal className="h-3 w-3" style={{ color: "var(--lime)" }} />
          Omni Host
        </p>
        <h1 id="settings-title" className="font-display text-3xl font-semibold tracking-tight">
          Settings
        </h1>
      </div>

      {/* 1. Account & Appearance */}
      <section aria-labelledby="account-heading" className="sanctuary-card space-y-6 p-5 sm:p-6">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <h2 id="account-heading" className="font-display text-xl font-semibold">
              Account &amp; Appearance
            </h2>
            <p className="text-sm" style={{ color: "var(--ink-secondary)" }}>
              Your active session on this device and studio theme preference.
            </p>
          </div>
          <span
            className="sanctuary-pill"
            style={{
              background: isOwner ? "var(--surface-active)" : "var(--accent-sapphire-soft)",
              borderColor: isOwner
                ? "color-mix(in srgb, var(--lime) 42%, transparent)"
                : "color-mix(in srgb, var(--accent-sapphire) 40%, transparent)",
              color: isOwner ? "var(--lime)" : "var(--accent-sapphire)",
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
          {conn.caFingerprint && (
            <>
              <dt style={{ color: "var(--ink-muted)" }}>Pinned LAN CA</dt>
              <dd className="break-all font-mono text-xs" style={{ color: "var(--lime)" }}>
                {conn.caFingerprint}
              </dd>
            </>
          )}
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
          <legend className="studio-cap">Studio Theme</legend>
          <div className="grid gap-3 sm:grid-cols-2">
            <button
              type="button"
              aria-pressed={theme === "dark"}
              onClick={() => onThemeChange("dark")}
              className="flex items-center gap-3 rounded-lg p-3.5 text-left transition-all"
              style={{
                background: theme === "dark" ? "var(--surface-active)" : "var(--surface-2)",
                border: `1px solid ${theme === "dark" ? "var(--lime)" : "var(--border-subtle)"}`,
              }}
            >
              <span
                className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md"
                style={{
                  background: "#101110",
                  color: "#c8fa84",
                  border: "1px solid #292c2b",
                }}
              >
                <Moon className="h-4 w-4" />
              </span>
              <span className="min-w-0">
                <span className="block text-sm font-semibold" style={{ color: "var(--ink-primary)" }}>
                  Omni Obsidian
                </span>
                <span className="block text-xs" style={{ color: "var(--ink-secondary)" }}>
                  Matte obsidian dark studio
                </span>
              </span>
            </button>

            <button
              type="button"
              aria-pressed={theme === "light"}
              onClick={() => onThemeChange("light")}
              className="flex items-center gap-3 rounded-lg p-3.5 text-left transition-all"
              style={{
                background: theme === "light" ? "var(--surface-active)" : "var(--surface-2)",
                border: `1px solid ${theme === "light" ? "var(--lime)" : "var(--border-subtle)"}`,
              }}
            >
              <span
                className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md"
                style={{ background: "#f5f5f0", color: "#3f6d13", border: "1px solid #dadcd7" }}
              >
                <Sun className="h-4 w-4" />
              </span>
              <span className="min-w-0">
                <span className="block text-sm font-semibold" style={{ color: "var(--ink-primary)" }}>
                  Omni Daylight
                </span>
                <span className="block text-xs" style={{ color: "var(--ink-secondary)" }}>
                  Crisp daylight studio paper
                </span>
              </span>
            </button>
          </div>
        </fieldset>

        {platform.capabilities.localNotifications && (
          <label
            className="flex items-center justify-between gap-3 border-t pt-5 text-sm"
            style={{ borderColor: "var(--border-subtle)" }}
          >
            <span>
              <span className="block font-medium" style={{ color: "var(--ink-primary)" }}>
                Due routine notifications
              </span>
              <span className="block text-xs" style={{ color: "var(--ink-secondary)" }}>
                Local notices when a routine still needs a check-in today.
              </span>
            </span>
            <input
              type="checkbox"
              checked={dueNotices}
              onChange={(event) => {
                setDueNotices(event.target.checked);
                setNotificationsEnabled(event.target.checked);
              }}
            />
          </label>
        )}

        {/* Sign out */}
        <div
          className="flex flex-wrap items-center justify-between gap-3 border-t pt-5"
          style={{ borderColor: "var(--border-subtle)" }}
        >
          <p className="max-w-md text-xs leading-relaxed" style={{ color: "var(--ink-muted)" }}>
            {conn.auth === "passkey"
              ? "Signing out ends this browser session and keeps saved check-ins for the next passkey sign-in. The owner can revoke a lost device from this list."
              : "Signing out revokes this browser's session on the bridge and clears local cached data and any unsent check-ins from this device."}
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

      {isOwner && <CalendarFeed conn={conn} onCreated={loadConnections} />}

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
              { label: "Calendar feeds", items: calendarFeeds, kind: "feed" as const },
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
                            {group.kind === "feed" ? (
                              <CalendarDays className="h-4 w-4 shrink-0" style={{ color: "var(--lime)" }} />
                            ) : group.kind === "guide" ? (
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
                            {item.passkey && (
                              <span className="sanctuary-pill font-mono text-[11px]">Passkey</span>
                            )}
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

      {/* Desktop Multi-Host Profiles */}
      {isDesktopMultiHost && (
        <section aria-labelledby="profiles-heading" className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <Server className="h-4 w-4" style={{ color: "var(--lime)" }} aria-hidden="true" />
                <h2 id="profiles-heading" className="font-display text-xl font-semibold">
                  Host Profiles
                </h2>
              </div>
              <p className="text-sm" style={{ color: "var(--ink-secondary)" }}>
                Switch between saved Omni Hosts. Credentials stay isolated in your system credential store.
              </p>
            </div>
            {onAddHostProfile && (
              <button type="button" className="sanctuary-btn-ghost text-xs" onClick={onAddHostProfile}>
                <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                Add host
              </button>
            )}
          </div>

          <ul className="space-y-2">
            {profiles.map((prof) => (
              <li
                key={prof.id}
                className="sanctuary-card flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold">{prof.label}</span>
                    {prof.is_active && (
                      <span
                        className="sanctuary-pill font-mono text-[10px]"
                        style={{
                          background: "var(--surface-active)",
                          borderColor: "color-mix(in srgb, var(--lime) 45%, transparent)",
                          color: "var(--lime)",
                        }}
                      >
                        active
                      </span>
                    )}
                    {prof.ca_fingerprint && (
                      <span className="sanctuary-pill font-mono text-[10px]">pinned LAN CA</span>
                    )}
                  </div>
                  <p className="truncate font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
                    {prof.bridge}
                  </p>
                </div>

                <div className="flex shrink-0 items-center gap-2">
                  {!prof.is_active && onSwitchProfile && (
                    <button
                      type="button"
                      className="sanctuary-btn-ghost px-3 py-1.5 text-xs"
                      onClick={() => onSwitchProfile(prof.id)}
                    >
                      Switch
                    </button>
                  )}
                  {!prof.is_active && onDeleteProfile && (
                    <button
                      type="button"
                      className="sanctuary-btn-danger px-2.5 py-1.5 text-xs"
                      aria-label={`Remove profile ${prof.label}`}
                      onClick={() => onDeleteProfile(prof.id)}
                    >
                      <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* 4. Plugins */}
      {showPlugins && (
        <div className="border-t pt-8" style={{ borderColor: "var(--border-subtle)" }}>
          <Plugins conn={conn} canManage={can(conn, "manage")} onFlash={onFlash} embedded />
        </div>
      )}
    </section>
  );
}
