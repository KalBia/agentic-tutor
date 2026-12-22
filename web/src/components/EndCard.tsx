import { Check, CircleAlert, Download, Flag, WifiOff, X, type LucideIcon } from "lucide-react";
import { useEffect, useRef, type ReactNode } from "react";
import { toast, useApp } from "../app";
import { saveNotes } from "../notes";
import type { Session } from "../session";
import { Rich } from "./Rich";

type End = {
  tone: "ok" | "warn" | "err" | "";
  icon: LucideIcon;
  title: string;
  text: string;
  buttons: [string, () => void][]; // the first one is the main one
};

export function EndCard({ session }: { session: Session }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus({ preventScroll: true }), []);
  const { tone, icon: Icon, title, text, buttons } = useEnd(session);
  const conversation = session.entries.some((entry) => entry.kind === "tutor");
  return (
    <div className={`end in ${tone}`}>
      <div>
        <span className="badge">
          <Icon size={24} aria-hidden="true" />
        </span>
        <h1 tabIndex={-1} ref={heading}>
          {title}
        </h1>
        <p>{text}</p>
      </div>
      <Summary session={session} />
      <div className="acts">
        {buttons.map(([label, run], n) => (
          <button key={label} type="button" className={`btn ${n ? "line" : "main"}`} onClick={run}>
            {label}
          </button>
        ))}
      </div>
      {conversation && (
        <div className="keep">
          <button
            type="button"
            className="btn quiet"
            onClick={() => {
              saveNotes(session);
              toast("Notatki zapisane");
            }}
          >
            <Download size={17} aria-hidden="true" />
            Pobierz notatki
          </button>
          <p className="meta">Po zamknięciu nie wrócisz do tej rozmowy.</p>
        </div>
      )}
    </div>
  );
}

const masteredQuestions = (s: Session) => [
  ...new Set(s.entries.flatMap((e) => (e.kind === "feedback" && e.decision === "opanowana" ? [e.question] : []))),
];
const skippedTopics = (s: Session) => [
  ...new Set(s.entries.flatMap((e) => (e.kind === "gap" && e.cause !== "question" ? [e.topic] : []))),
];

/** The page knows questions and decisions; it is never told the names of mastered topics. */
function Summary({ session }: { session: Session }) {
  const { goHome } = useApp();
  const mastered = session.ending === "achieved" ? masteredQuestions(session) : [];
  const skipped = skippedTopics(session);
  if (!mastered.length && !skipped.length) return null;
  const item = (key: string, tone: string, Icon: LucideIcon, content: ReactNode, n: number) => (
    <li key={key} style={{ animationDelay: `${0.35 + Math.min(n, 6) * 0.06}s` }}>
      <Icon size={18} className={tone} aria-hidden="true" />
      <div>{content}</div>
    </li>
  );
  return (
    <ul className="sum">
      {mastered.map((question, n) => item(question, "is-ok", Check, <Rich text={question} />, n))}
      {skipped.map((topic, n) =>
        item(
          topic,
          "is-warn",
          Flag,
          <>
            Pominięty temat: {topic}.{" "}
            <button
              type="button"
              className="link"
              onClick={() => goHome({ subject: session.subject, text: `Zrozumieć temat: ${topic}`, files: [] })}
            >
              Ucz się go osobno
            </button>
          </>,
          mastered.length + n,
        ),
      )}
    </ul>
  );
}

function useEnd(s: Session): End {
  const { goHome, goSubject, learnAgain, learnNew } = useApp();
  const other: [string, () => void] = ["Wybierz inny cel", () => goSubject(s.subject)];
  const home: [string, () => void] = ["Strona główna", () => goHome()];
  const again = (label: string): [string, () => void] => [label, () => learnAgain(s.subject, s.goal)];
  const retry: [string, () => void] = ["Spróbuj ponownie", () => learnNew(s.subject, s.goal, s.files)];
  const edit = (label: string, files = s.files): [string, () => void] => [
    label,
    () =>
      goHome({
        subject: s.subject,
        text: s.goal,
        files: files.map((file, key) => ({ ...file, key: -1 - key, state: "ok" as const })),
      }),
  ];
  const change = edit("Zmień cel lub materiały");

  switch (s.ending!) {
    case "achieved": {
      const buttons: End["buttons"] = [["Wybierz kolejny cel", other[1]], home];
      if (masteredQuestions(s).length)
        return { tone: "ok", icon: Check, title: "Cel osiągnięty", text: "Na te pytania już umiesz odpowiedzieć:", buttons };
      if (skippedTopics(s).length)
        return {
          tone: "warn",
          icon: Flag,
          title: "To koniec planu nauki",
          text: "Tym razem nie udało się opanować żadnego tematu. Możesz wrócić do nich osobno.",
          buttons,
        };
      return {
        tone: "ok",
        icon: Check,
        title: "Cel osiągnięty",
        text: "Z Twoich odpowiedzi wynika, że już to umiesz.",
        buttons,
      };
    }
    case "finished":
      return {
        tone: "",
        icon: Check,
        title: "Sesja zakończona",
        text: `Materiały zostają w przedmiocie ${s.subject}. Możesz wrócić do tego celu w każdej chwili.`,
        buttons: [again("Wróć do tego celu"), other],
      };
    case "stopped":
      return s.isNew
        ? {
            tone: "",
            icon: X,
            title: "Sprawdzanie przerwane",
            text: "Ten cel nie ma jeszcze sprawdzonych materiałów. Opis celu i pliki czekają w formularzu.",
            buttons: [edit("Wróć do celu")],
          }
        : { tone: "", icon: X, title: "Sesja przerwana", text: "Do tego celu wrócisz w każdej chwili.", buttons: [other, home] };
    case "no_materials":
      return {
        tone: "warn",
        icon: Flag,
        title: "Nie znaleźliśmy sprawdzonych materiałów",
        text: "Opisz cel innymi słowami albo dodaj własne materiały z kursu, na przykład slajdy lub notatki.",
        buttons: [change],
      };
    case "broken":
      return {
        tone: "err",
        icon: CircleAlert,
        title: s.isNew ? "Nie udało się sprawdzić materiałów" : "Nie udało się zacząć sesji",
        text: s.isNew
          ? "To błąd techniczny, więc cel i pliki mogą zostać bez zmian."
          : "To błąd techniczny. Twoje materiały są bezpieczne.",
        buttons: s.isNew ? [retry, change] : [again("Spróbuj ponownie"), home],
      };
    case "crashed":
      return {
        tone: "err",
        icon: CircleAlert,
        title: "Sesję przerwał błąd techniczny",
        text: "Materiały są bezpieczne. Zacznij ten cel jeszcze raz, już bez ich szukania.",
        buttons: [again("Zacznij jeszcze raz"), home],
      };
    case "lost":
      if (s.phase === "materials")
        return {
          tone: "err",
          icon: WifiOff,
          title: "Nie mamy połączenia z serwerem",
          text: `Sprawdź, czy działa, i spróbuj ponownie.${s.isNew ? " Opis celu i pliki mogą zostać bez zmian." : ""}`,
          buttons: s.isNew ? [retry, change] : [again("Spróbuj ponownie"), home],
        };
      return {
        tone: "err",
        icon: WifiOff,
        title: "Straciliśmy połączenie",
        text: "Tej sesji nie da się wznowić, ale możesz ją przeczytać. Materiały są bezpieczne.",
        buttons: [again("Zacznij jeszcze raz"), home],
      };
    case "missing_files":
      return {
        tone: "err",
        icon: CircleAlert,
        title: "Dodaj pliki jeszcze raz",
        text: "Serwer nie ma już Twoich plików, najpewniej po ponownym uruchomieniu. Opis celu czeka w formularzu.",
        buttons: [edit("Dodaj pliki", [])],
      };
    case "missing_goal":
      return {
        tone: "warn",
        icon: Flag,
        title: "Nie ma już materiałów do tego celu",
        text: "Zacznij go od nowa, a poszukamy ich jeszcze raz.",
        buttons: [edit("Zacznij od nowa"), home],
      };
  }
}
