// Addresses in the hash, because the server serves only the files of the build.

import { useSyncExternalStore } from "react";
import { flushSync } from "react-dom";

export type Route = { page: "home" } | { page: "subject"; subject: string } | { page: "session" };

const listeners = new Set<() => void>();
const notify = () => listeners.forEach((listener) => listener());
window.addEventListener("hashchange", notify);

export const HOME = "#/";
export const SESSION = "#/sesja";
export const subjectHash = (subject: string) => `#/przedmiot/${encodeURIComponent(subject)}`;

export function parse(hash: string): Route {
  if (hash === SESSION) return { page: "session" };
  const name = /^#\/przedmiot\/(.+)$/.exec(hash)?.[1];
  try {
    return name ? { page: "subject", subject: decodeURIComponent(name) } : { page: "home" };
  } catch {
    return { page: "home" };
  }
}

export const useHash = (): string =>
  useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => location.hash,
  );

/** Bring the address of the page that is still shown back. */
export function stay(hash: string): void {
  history.pushState(null, "", hash);
  notify();
}

/** Change the page; `also` is what has to change together with the address. */
type Change = { replace?: boolean; also?: () => void };
export function go(hash: string, { replace = false, also }: Change = {}): void {
  const change = () =>
    flushSync(() => {
      also?.();
      if (hash !== location.hash) history[replace ? "replaceState" : "pushState"](null, "", hash);
      notify();
    });
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (calm || !document.startViewTransition) change();
  else document.startViewTransition(change);
}
