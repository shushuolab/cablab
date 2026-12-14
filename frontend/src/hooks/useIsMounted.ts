import { useEffect, useRef } from "react";

/**
 * Returns a ref that stays true while the component is mounted.
 *
 * Used in async page handlers: after an `await`, check `isMounted.current`
 * before navigating or running other page-level side effects. A wizard step
 * component only exists on its own route, so "still mounted" means "the user
 * is still on exactly the page that fired the request" — a stale API response
 * from an abandoned flow (user went back, switched tabs, or started a second
 * creation) must never yank the user away from whatever page they are on now.
 */
export function useIsMounted() {
  const isMounted = useRef(true);
  useEffect(() => {
    isMounted.current = true;
    return () => {
      isMounted.current = false;
    };
  }, []);
  return isMounted;
}
