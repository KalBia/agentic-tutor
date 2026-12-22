import { Toast } from "@base-ui/react/toast";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AppContext, findSubject, toast, toasts, type App as AppValue, type Draft, type DraftFile } from "./app";
import { Confirm } from "./components/Bits";
import { Home, LoadError } from "./components/Home";
import { Palette } from "./components/Palette";
import { SessionPage } from "./components/SessionPage";
import { MobileBar, Side } from "./components/Side";
import { SubjectPage } from "./components/SubjectPage";
import { accentOf, giveMarks, usePrefs } from "./prefs";
import { fetchSubjects, MAX_FILES, MAX_UPLOAD_MB, uploadFile, type Subject } from "./protocol";
import { go, HOME, parse, SESSION, stay, subjectHash, useHash } from "./route";
import type { Session } from "./session";
import { sourceLabel, touch } from "./text";
import { useSession } from "./useSession";
import { waitingText } from "./wording";

export function App() {
  const hash = useHash();
  const route = parse(hash);
  const library = useLibrary();
  const [draft, setDraft, addFiles] = useDraft();
  const controls = useSession();
  const { session, start, drop } = controls;
  const [searching, setSearching] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const before = useRef(HOME); // the page a session was started from

  const learn = useCallback(
    (request: Pick<Session, "subject" | "goal" | "isNew" | "files">) => {
      if (location.hash !== SESSION) before.current = location.hash || HOME;
      go(SESSION, { also: () => start(request) });
    },
    [start],
  );

  const app = useMemo<AppValue>(
    () => ({
      library,
      draft,
      setDraft,
      addFiles,
      search: () => setSearching(true),
      goHome: (change) =>
        go(HOME, {
          also: () => {
            drop();
            if (change) setDraft(change);
          },
        }),
      goSubject: (subject) => go(subjectHash(subject), { also: drop }),
      learnNew: (subject, goal, files) => {
        learn({ subject, goal, isNew: true, files });
        setDraft({ subject }); // the rest stays until its materials are ready
      },
      learnAgain: (subject, goal) => learn({ subject, goal, isNew: false, files: [] }),
    }),
    [library, draft, setDraft, addFiles, setSearching, drop, learn],
  );

  const ready = session?.isNew === true && session.phase !== "materials";
  const filesGone = session?.ending === "missing_files";
  useEffect(() => {
    if (ready) setDraft({ subject: "", text: "", files: [] });
    else if (filesGone) setDraft({ files: [] });
  }, [ready, filesGone, setDraft]);

  // Back in the browser: a session that is running is not dropped without a question.
  const onSessionPage = route.page === "session";
  const running = session !== null && session.ending === null;
  const safeToDrop = !running || session.phase === "mode"; // nothing was said yet, the goal is remembered
  if (leaving && safeToDrop) setLeaving(false); // the question is out of date
  useEffect(() => {
    if (onSessionPage && !session) go(HOME, { replace: true }); // after a reload
    if (onSessionPage || !session) return;
    if (safeToDrop) drop();
    else {
      stay(SESSION);
      // oxlint-disable-next-line react/set-state-in-effect -- the browser has already gone back
      setLeaving(true);
    }
  }, [onSessionPage, session, safeToDrop, drop]);

  useEffect(() => {
    if (!running) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [running]);

  const reload = library.reload;
  useEffect(() => {
    if (!running) reload(); // goals are remembered during a session
  }, [running, onSessionPage, reload]);

  useEffect(() => {
    const open = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "k") return;
      event.preventDefault();
      if (!onSessionPage) setSearching(true);
    };
    window.addEventListener("keydown", open);
    return () => window.removeEventListener("keydown", open);
  }, [onSessionPage]);

  const subject =
    route.page === "subject" ? findSubject(library.subjects, route.subject) : undefined;
  useAccent(session?.subject ?? subject?.subject ?? (route.page === "home" ? draft.subject : ""));
  useTitle(session, subject);
  useNotifications(session);

  return (
    <AppContext value={app}>
      <Toast.Provider toastManager={toasts} limit={1}>
        {session && (onSessionPage || !safeToDrop) ? (
          <SessionPage
            session={session}
            controls={controls}
            onEnd={() => setLeaving(true)}
            onBack={() => go(before.current, { also: drop })}
            onClose={() => app.goHome()}
          />
        ) : (
          <div className="shell">
            <Side />
            <MobileBar />
            <main className="page">
              <div className="wrap" key={hash}>
                <Page route={route.page} subject={subject} state={library.state} />
              </div>
            </main>
          </div>
        )}
        <Palette open={searching} onOpenChange={setSearching} />
        <Confirm
          open={leaving}
          onOpenChange={setLeaving}
          title="Zakończyć sesję?"
          confirm="Zakończ sesję"
          onConfirm={controls.end}
        >
          {session?.phase === "materials"
            ? "Przerwiemy sprawdzanie. Opis celu i pliki zostaną w formularzu."
            : "Rozmowy nie da się wznowić, ale materiały zostaną i do celu wrócisz w każdej chwili."}
        </Confirm>
        <Toasts />
      </Toast.Provider>
    </AppContext>
  );
}

function Page({ route, subject, state }: { route: string; subject?: Subject; state: string }) {
  // The heading gets the focus, so a screen reader says where the student is now.
  const mounted = useRef(false);
  useEffect(() => {
    if (state === "loading" || mounted.current) return;
    mounted.current = true;
    const heading = document.querySelector<HTMLElement>(".wrap h1");
    (route === "home" && !touch ? document.getElementById("goal") : heading)?.focus({ preventScroll: true });
  }, [route, state]);
  if (state === "loading") return null; // a moment; a skeleton would only flash
  if (route !== "subject") return <Home />;
  if (subject) return <SubjectPage key={subject.subject} subject={subject} />;
  if (state === "failed") return <LoadError />;
  return (
    <header>
      <h1 className="hello" tabIndex={-1}>
        Nie ma takiego przedmiotu
      </h1>
      <p className="empty">Przedmiot pojawia się tutaj, gdy ma sprawdzone materiały.</p>
      <a className="btn main start" href={HOME}>
        Strona główna
      </a>
    </header>
  );
}

function useLibrary() {
  const [subjects, setSubjects] = useState<Subject[]>([]);
  const [state, setState] = useState<"loading" | "ready" | "failed">("loading");
  const reload = useCallback(() => {
    fetchSubjects().then(
      (found) => {
        const recent = found.sort((a, b) => b.goals[0].last_used.localeCompare(a.goals[0].last_used));
        giveMarks(recent.map((s) => s.subject)); // neighbours on the list get different colours
        setSubjects(recent);
        setState("ready");
      },
      () => setState("failed"),
    );
  }, []);
  return useMemo(() => ({ subjects, state, reload }), [subjects, state, reload]);
}

function useDraft() {
  const [draft, set] = useState<Draft>({ subject: "", text: "", files: [] });
  const keys = useRef(0);
  const setDraft = useCallback<AppValue["setDraft"]>(
    (change) => set((d) => ({ ...d, ...(typeof change === "function" ? change(d) : change) })),
    [],
  );
  const draftFiles = draft.files;
  const addFiles = useCallback(
    (files: File[]) => {
      const names = files.map((file) => file.name);
      const kept = draftFiles.filter((f) => (f.state === "ok" || f.state === "busy") && !names.includes(f.name));
      for (const [n, file] of files.entries()) {
        const key = ++keys.current;
        const tooLarge = file.size > MAX_UPLOAD_MB * 1024 * 1024;
        const tooMany = kept.length + n >= MAX_FILES;
        const state = tooMany ? "too_many" : tooLarge ? "too_large" : "busy";
        const added: DraftFile = { key, name: file.name, id: null, state };
        // The same file again replaces the earlier one.
        setDraft((d) => ({ files: [...d.files.filter((f) => f.name !== file.name), added] }));
        if (state !== "busy") continue;
        const update = (change: Partial<DraftFile>) =>
          setDraft((d) => ({ files: d.files.map((f) => (f.key === key ? { ...f, ...change } : f)) }));
        uploadFile(file).then(
          (report) => update({ id: report.id, state: report.code ?? "ok" }),
          () => update({ state: "failed" }),
        );
      }
    },
    [draftFiles, setDraft],
  );
  return [draft, setDraft, addFiles] as const;
}

/** Every subject colours the page a little. */
function useAccent(subject: string) {
  const { marks } = usePrefs();
  useEffect(() => {
    document.documentElement.style.setProperty("--h", String(subject ? accentOf(subject) : 256));
  }, [subject, marks]);
}

/** Says what is going on, for a student who is in another tab. */
function useTitle(s: Session | null, subject?: Subject) {
  let title = subject?.subject ?? "";
  if (s?.ending) title = "Koniec sesji";
  else if (s?.phase === "mode") title = "Materiały gotowe";
  else if (s?.waiting) title = waitingText(s);
  else if (s) title = s.phase === "asking" ? "Zadaj pytanie" : "Pytanie czeka";
  useEffect(() => {
    document.title = title ? `${title}, AASD Tutor` : "AASD Tutor";
  }, [title]);
}

function useNotifications(s: Session | null) {
  const news =
    !s?.isNew || (s.phase !== "mode" && s.phase !== "materials")
      ? null
      : s.phase === "mode"
        ? "Materiały są gotowe"
        : s.ending && s.ending !== "stopped"
          ? "Sprawdzanie materiałów się nie udało"
          : null;
  const goal = s?.goal;
  useEffect(() => {
    if (news && document.hidden && "Notification" in window && Notification.permission === "granted")
      try {
        new Notification(news, { body: goal });
      } catch {
        // Chrome on Android allows them only from a service worker; the title of the tab still changes
      }
  }, [news, goal]);

  // The result of a report comes while the student is reading something else.
  const reports = s?.reports;
  const seen = useRef<Session["reports"]>({});
  useEffect(() => {
    for (const [id, { state }] of Object.entries(reports ?? {})) {
      const was = seen.current[id]?.state;
      if (was !== "checking" || state === "checking" || s?.ending) continue;
      // One fragment may be the source of several steps.
      const chips = [...document.querySelectorAll<HTMLElement>(`[data-fragment="${CSS.escape(id)}"]`)];
      if (chips.some(isInView)) continue; // the source itself shows the result
      const sources = s?.entries.flatMap((e) => (e.kind === "tutor" ? e.sources : [])) ?? [];
      const name = sourceLabel(sources.find((x) => x.id === id)?.source ?? "");
      const result = { withdrawn: "Wycofano", refused: "Już wycofane", kept: "Bez zmian", failed: "Nie udało się sprawdzić" };
      toast(`${result[state]}: ${name}`, {
        label: "Zobacz",
        run: () => {
          chips.at(-1)?.scrollIntoView({ block: "center" });
          chips.at(-1)?.click();
        },
      });
    }
    seen.current = reports ?? {};
  }, [reports, s?.ending, s?.entries]);
}

function isInView(element: HTMLElement): boolean {
  const { top, bottom } = element.getBoundingClientRect();
  const view = element.closest(".scroll")?.getBoundingClientRect();
  return !!view && top >= view.top && bottom <= view.bottom;
}

function Toasts() {
  const { toasts: shown } = Toast.useToastManager();
  return (
    <Toast.Portal>
      <Toast.Viewport className="toasts">
        {shown.map((item) => (
          <Toast.Root key={item.id} toast={item} className="toast">
            <Toast.Title render={<span />} />
            {item.actionProps && <Toast.Action />}
          </Toast.Root>
        ))}
      </Toast.Viewport>
    </Toast.Portal>
  );
}
