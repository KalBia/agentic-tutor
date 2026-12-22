// What the pages share. The provider is in App.tsx.

import { Toast } from "@base-ui/react/toast";
import { createContext, useContext } from "react";
import type { FileError, Subject } from "./protocol";
import { sameName } from "./search";

export type DraftFile = { key: number; name: string; id: string | null; state: "busy" | "ok" | "failed" | "too_many" | FileError };
/** A goal being written. It outlives the page it was started on. */
export type Draft = { subject: string; text: string; files: DraftFile[] };
export type Library = { subjects: Subject[]; state: "loading" | "ready" | "failed"; reload: () => void };

export type App = {
  library: Library;
  draft: Draft;
  setDraft: (change: Partial<Draft> | ((draft: Draft) => Partial<Draft>)) => void;
  addFiles: (files: File[]) => void;
  search: () => void;
  goHome: (draft?: Partial<Draft>) => void;
  goSubject: (subject: string) => void;
  learnNew: (subject: string, goal: string, files: { id: string; name: string }[]) => void;
  learnAgain: (subject: string, goal: string) => void;
};

export const AppContext = createContext<App | null>(null);
export function useApp(): App {
  const app = useContext(AppContext);
  if (!app) throw new Error("useApp outside of App");
  return app;
}

/** The exact name first: an old file may hold two spellings of one subject, each with its own goals. */
export const findSubject = (subjects: Subject[], name: string): Subject | undefined =>
  subjects.find((s) => s.subject === name) ?? subjects.find((s) => sameName(s.subject, name));

export const toasts = Toast.createToastManager();

/** The text, optionally with a button. */
export const toast = (title: string, action?: { label: string; run: () => void }) => {
  const id: string = toasts.add({
    title,
    timeout: action ? 9000 : 2500,
    actionProps: action && {
      children: action.label,
      onClick: () => {
        action.run();
        toasts.close(id);
      },
    },
  });
};
