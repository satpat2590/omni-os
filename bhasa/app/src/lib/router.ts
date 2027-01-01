import { useCallback, useEffect, useState } from "react";

export type Route =
  | { name: "packs" }
  | { name: "pack"; packId: string }
  | { name: "unit"; packId: string; unitId: string }
  | { name: "connect" }
  | { name: "about" };

export function parseHashRoute(hash: string): Route {
  const cleaned = hash.replace(/^#\/?/, "").trim();
  if (!cleaned || cleaned === "packs" || cleaned === "languages") return { name: "packs" };
  if (cleaned === "connect") return { name: "connect" };
  if (cleaned === "about") return { name: "about" };
  for (const prefix of ["languages/", "packs/"]) {
    if (cleaned.startsWith(prefix)) {
      const parts = cleaned.slice(prefix.length).split("/");
      const packId = decodeURIComponent(parts[0] ?? "").trim();
      if (!packId) continue;
      if (parts[1] === "unit" && parts[2]) {
        const unitId = decodeURIComponent(parts[2]).trim();
        if (unitId) return { name: "unit", packId, unitId };
      }
      return { name: "pack", packId };
    }
  }
  return { name: "packs" };
}

export function hashForRoute(route: Route): string {
  switch (route.name) {
    case "packs":
      return "#/languages";
    case "pack":
      return `#/languages/${encodeURIComponent(route.packId)}`;
    case "unit":
      return `#/languages/${encodeURIComponent(route.packId)}/unit/${encodeURIComponent(route.unitId)}`;
    case "connect":
      return "#/connect";
    case "about":
      return "#/about";
  }
}

export function useHashRoute(): [Route, (next: Route) => void] {
  const [route, setRoute] = useState<Route>(() =>
    parseHashRoute(typeof window !== "undefined" ? window.location.hash : ""),
  );

  useEffect(() => {
    const onHashChange = () => setRoute(parseHashRoute(window.location.hash));
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  const navigate = useCallback((next: Route) => {
    const target = hashForRoute(next);
    if (window.location.hash !== target) {
      window.location.hash = target;
    }
    setRoute(next);
  }, []);

  return [route, navigate];
}
