import { useCallback, useEffect, useState } from "react";

function readHash(ids, fallback) {
  const id = window.location.hash.replace(/^#\/?/, "");
  return ids.includes(id) ? id : fallback;
}

/** Keeps the active tab in the URL hash so a reload (or a shared link) lands on the same tab. */
export function useHashTab(ids, fallback) {
  const [tab, setTabState] = useState(() => readHash(ids, fallback));

  useEffect(() => {
    const onHashChange = () => setTabState(readHash(ids, fallback));
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, [ids, fallback]);

  const setTab = useCallback((id) => {
    setTabState(id);
    window.history.replaceState(null, "", `#${id}`);
  }, []);

  return [tab, setTab];
}
