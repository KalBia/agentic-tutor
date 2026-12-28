// What only this browser remembers: there are no accounts.

import { useSyncExternalStore } from "react";

type Prefs = { pins: string[]; archive: string[]; theme: "light" | "dark" | null; marks: string[] };

const KEY = "aasd-tutor"; // the theme is also read in index.html
const listeners = new Set<() => void>();
let prefs = load();

function load(): Prefs {
  const empty: Prefs = { pins: [], archive: [], theme: null, marks: [] };
  try {
    return { ...empty, ...(JSON.parse(localStorage.getItem(KEY) ?? "{}") as Partial<Prefs>) };
  } catch {
    return empty; // blocked or damaged storage must not stop the page
  }
}

export function setPrefs(change: Partial<Prefs>): void {
  prefs = { ...prefs, ...change };
  try {
    localStorage.setItem(KEY, JSON.stringify(prefs));
  } catch {
    // kept until the page is closed
  }
  listeners.forEach((listener) => listener());
}

export const usePrefs = (): Prefs =>
  useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => prefs,
  );

const without = (names: string[], name: string) => names.filter((n) => n !== name);

export const togglePin = (name: string) =>
  setPrefs({ pins: prefs.pins.includes(name) ? without(prefs.pins, name) : [...prefs.pins, name] });

export const setArchived = (name: string, archived: boolean) =>
  setPrefs({
    archive: archived ? [...without(prefs.archive, name), name] : without(prefs.archive, name),
    pins: without(prefs.pins, name),
  });

// Marks take ten hues in turn, so neighbours differ, and a subject keeps its own.
const HUES = [226, 325, 45, 275, 170, 5, 250, 300, 130, 200];

export function giveMarks(names: string[]): void {
  const fresh = names.filter((name) => !prefs.marks.includes(name));
  if (fresh.length) setPrefs({ marks: [...prefs.marks, ...fresh] });
}

export function hueOf(name: string): number {
  const at = prefs.marks.indexOf(name);
  return HUES[(at < 0 ? prefs.marks.length : at) % HUES.length];
}

/** Red, orange and green mean something in a conversation, so such a subject works in blue. */
export function accentOf(name: string): number {
  const hue = hueOf(name);
  return hue < 185 || hue > 340 ? 256 : hue;
}

export const isDark = () => document.documentElement.dataset.theme === "dark";
export function toggleTheme(): void {
  const theme = isDark() ? "light" : "dark";
  document.documentElement.dataset.theme = theme;
  setPrefs({ theme });
}
