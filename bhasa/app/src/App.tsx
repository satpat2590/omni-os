import { useCallback, useEffect, useRef, useState } from "react";
import { NavShell } from "./components/NavShell";
import { OfflineStudy } from "./components/OfflineStudy";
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

  return (
    <NavShell
      route={route}
      phase={session.phase}
      mounted={session.mounted}
      hostLabel={session.connection?.bridge ?? null}
      refreshing={refreshing}
      onRefresh={() => void refresh()}
    >
      {route.name === "packs" && <PacksScreen session={session} onRetry={() => void refresh()} />}
      {route.name === "pack" && (
        <PackDetailScreen onSaved={refresh} packId={route.packId} session={session} />
      )}
      {route.name === "connect" && (
        <ConnectScreen
          session={session}
          onConnected={refresh}
          onNavigatePacks={() => navigate({ name: "packs" })}
        />
      )}
      {route.name === "about" && <AboutScreen />}
      {(route.name === "packs" || route.name === "pack") && (
        <OfflineStudy
          key={JSON.stringify([
            session.connection?.bridge,
            session.connection?.connectionId,
            session.diagnostics?.owner_id,
          ])}
          session={session}
          refresh={refresh}
        />
      )}
    </NavShell>
  );
}
