import { useCallback, useEffect, useRef, useState } from "react";
import { NavShell } from "./components/NavShell";
import { UnitSession } from "./components/UnitSession";
import { isLocalConnection } from "./lib/api";
import { useHashRoute } from "./lib/router";
import { loadSessionState, type SessionState } from "./lib/session";
import { AboutScreen } from "./screens/AboutScreen";
import { ConnectScreen } from "./screens/ConnectScreen";
import { PackDetailScreen } from "./screens/PackDetailScreen";
import { PacksScreen } from "./screens/PacksScreen";

const INITIAL_STATE: SessionState = {
  phase: "loading",
  mounted: false,
  desktop: false,
  launcherHostUrl: null,
  launcherError: null,
  connection: null,
  packs: [],
  diagnostics: null,
  dharmaTasks: [],
  pendingLocalSessions: 0,
  error: null,
  cachedAt: null,
};

export function App() {
  const [route, navigate] = useHashRoute();
  const [session, setSession] = useState<SessionState>(INITIAL_STATE);
  const [refreshing, setRefreshing] = useState(false);

  const sequence = useRef(0);
  const refresh = useCallback(async () => {
    const request = ++sequence.current;
    setRefreshing(true);
    const next = await loadSessionState();
    if (request !== sequence.current) return;
    setSession(next);
    setRefreshing(false);
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const hostLabel =
    session.connection && !isLocalConnection(session.connection) ? session.connection.bridge : null;

  return (
    <NavShell
      packs={session.packs}
      route={route}
      phase={session.phase}
      mounted={session.mounted}
      hostLabel={hostLabel}
      connection={session.connection}
      pendingLocalSessions={session.pendingLocalSessions}
      refreshing={refreshing}
      onRefresh={() => void refresh()}
      onSynced={() => void refresh()}
    >
      {route.name === "packs" && <PacksScreen session={session} onRetry={() => void refresh()} />}
      {route.name === "pack" && (
        <PackDetailScreen key={route.packId} onSaved={refresh} packId={route.packId} session={session} />
      )}
      {route.name === "unit" && (
        <UnitSession
          packId={route.packId}
          unitId={route.unitId}
          session={session}
          onSaved={refresh}
          onNavigatePack={(packId) => navigate({ name: "pack", packId })}
          onNavigateUnit={(packId, unitId) => navigate({ name: "unit", packId, unitId })}
        />
      )}
      {route.name === "connect" && (
        <ConnectScreen
          session={session}
          onConnected={refresh}
          onNavigatePacks={() => navigate({ name: "packs" })}
        />
      )}
      {route.name === "about" && <AboutScreen />}
    </NavShell>
  );
}
