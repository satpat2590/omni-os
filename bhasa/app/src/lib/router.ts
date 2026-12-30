import { useCallback, useEffect, useState } from "react";

export type Route =
  | { name: "packs" }
  | { name: "pack"; packId: string }
  | { name: "connect" }
  | { name: "about" };

export function parseHashRoute(hash: string): Route {
  const cleaned = hash.replace(/^#\/?/, "").trim();
  if (!cleaned || cleaned === "packs") return { name: "packs" };
  if (cleaned === "connect") return { name: "connect" };
  if (cleaned === "about") return { name: "about" };
  if (cleaned.startsWith("packs/")) {
    const rawId = cleaned.slice("packs/".length).split("/")[0] ?? "";
    const packId = decodeURIComponent(rawId).trim();
    if (packId) return { name: "pack", packId };
  }
  return { name: "packs" };
}

export function hashForRoute(route: Route): string {
  switch (route.name) {
    case "packs":
      return "#/packs";
    case "pack":
      return `#/packs/${encodeURIComponent(route.packId)}`;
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
