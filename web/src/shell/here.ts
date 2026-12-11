import { useCallback } from "react";
import { type NavigateOptions, type SetURLSearchParams, type To, useLocation, useNavigate, useSearchParams } from "react-router-dom";

// The router moves the browser's address first and draws the new page after. A page still drawn, or one an answer
// comes back to after it is gone, may already have been left: what it writes to the address then takes the user back
// to it, and their click elsewhere is lost. The browser's address says whether the page is still the one shown.
function stillHere(pathname: string): boolean {
  return window.location.pathname === pathname;
}

/** useSearchParams whose setter does nothing once the user has left the page. */
export function useSearchParamsHere(): [URLSearchParams, SetURLSearchParams] {
  const [params, setParams] = useSearchParams();
  const { pathname } = useLocation();
  const set = useCallback<SetURLSearchParams>((next, options) => {
    if (stillHere(pathname)) setParams(next, options);
  }, [setParams, pathname]);
  return [params, set];
}

/** useNavigate for after an answer: it does nothing once the user has left the page. */
export function useNavigateHere(): (to: To, options?: NavigateOptions) => void {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  return useCallback((to: To, options?: NavigateOptions) => {
    if (stillHere(pathname)) void navigate(to, options);
  }, [navigate, pathname]);
}
