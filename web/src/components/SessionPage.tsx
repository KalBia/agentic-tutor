import { ArrowLeft, ArrowRight, Bell, Check, CircleAlert, FileText, LoaderCircle, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { Progress } from "../protocol";
import type { Session } from "../session";
import { sourceLabels } from "../text";
import type { SessionControls } from "../useSession";
import { Orb } from "./Bits";
import { Conversation, Elapsed } from "./Conversation";

type Props = {
  session: Session;
  controls: SessionControls;
  onEnd: () => void; // asks first
  onBack: () => void;
  onClose: () => void;
};

export function SessionPage({ session: s, controls, onEnd, onBack, onClose }: Props) {
  const choosing = s.phase === "mode" && !s.ending;
  const [full, setFull] = useState(false);
  const goal = (
    <button type="button" className="cutoff" title={s.goal} aria-expanded={full} onClick={() => setFull(!full)}>
      {s.goal}
    </button>
  );
  const talking = !s.ending && s.phase !== "materials" && s.phase !== "mode";
  return (
    <div className="session">
      <header className="top">
        <div className={`where ${full ? "full" : ""}`}>
          {choosing && (
            <button type="button" className="icon" onClick={onBack} aria-label="Wróć">
              <ArrowLeft size={20} />
            </button>
          )}
          <Orb name={s.subject} size={34} />
          <span>
            {/* The other screens of a session have a heading of their own. */}
            {talking ? <h1>{goal}</h1> : <b>{goal}</b>}
            <small className="cutoff">{s.subject}</small>
          </span>
        </div>
        <Stages session={s} />
        {s.ending ? (
          <button type="button" className="btn quiet" onClick={onClose}>
            Zamknij
          </button>
        ) : choosing ? (
          <span />
        ) : (
          <button type="button" className="btn line" onClick={onEnd} disabled={s.requestedEnd}>
            {s.requestedEnd ? "Kończymy…" : "Zakończ"}
          </button>
        )}
      </header>
      <main>
        {s.phase === "materials" && !s.ending ? (
          <CheckingMaterials session={s} />
        ) : choosing ? (
          <ModeChoice onChoose={controls.choose} />
        ) : (
          <Conversation session={s} controls={controls} />
        )}
      </main>
    </div>
  );
}

function Stages({ session: s }: { session: Session }) {
  const names = ["Materiały", "Tryb"];
  const chosen = s.phase !== "materials" && s.phase !== "mode";
  if (s.phase === "interview" || s.phase === "learning") names.push("Diagnoza");
  names.push(s.phase === "asking" ? "Pytania" : "Nauka");
  const now = { materials: 0, mode: 1, interview: 2, learning: 3, asking: 2 }[s.phase];
  return (
    <ol className="steps" aria-label="Etapy sesji">
      {names.map((name, n) => {
        const done = n < now || s.ending === "achieved";
        return (
          <li
            key={name}
            className={`${done ? "done" : ""} ${n === now ? "now" : ""} ${s.waiting && !s.ending ? "busy" : ""}`}
            aria-current={n === now ? "step" : undefined}
            data-t={chosen ? `${name}, etap ${n + 1} z ${names.length}` : name} // their number depends on the mode
          >
            {name}
          </li>
        );
      })}
    </ol>
  );
}

const PROGRESS: Record<Progress, { text: string; look: string; Icon: typeof Check }> = {
  checking: { text: "sprawdzany", look: "busy", Icon: LoaderCircle },
  accepted: { text: "przyjęty", look: "yes", Icon: Check },
  rejected: { text: "odrzucony", look: "no", Icon: X },
  failed: { text: "błąd", look: "no", Icon: CircleAlert },
};

function CheckingMaterials({ session: s }: { session: Session }) {
  const heading = useHeadingFocus();
  const names = sourceLabels(s.progress.map(({ source }) => source));
  if (!s.isNew)
    return (
      <div className="center">
        <span className="ring">
          <Orb name={s.subject} size={72} />
        </span>
        <h1 tabIndex={-1} ref={heading}>
          Otwieramy Twój cel
        </h1>
      </div>
    );
  return (
    <div className="center">
      <span className="ring">
        <Orb name={s.subject} size={72} />
      </span>
      <div>
        <h1 tabIndex={-1} ref={heading}>
          Sprawdzamy materiały
        </h1>
        <p className="sub">
          Szukamy źródeł do Twojego celu i sprawdzamy każde z nich. To może potrwać kilka minut.
        </p>
      </div>
      {s.progress.length > 0 && (
        <ul className="feed" aria-label="Sprawdzane materiały">
          {s.progress.map(({ source, status }, n) => {
            const { text, look, Icon } = PROGRESS[status];
            return (
              <li key={source} className={look}>
                <Icon size={18} aria-hidden="true" />
                <span className="cutoff" title={names[n]}>
                  {names[n]}
                </span>
                <small>{text}</small>
              </li>
            );
          })}
        </ul>
      )}
      <Notify />
    </div>
  );
}

/** Checking takes minutes, so the student may want to do something else meanwhile. */
function Notify() {
  const supported = "Notification" in window;
  const [permission, setPermission] = useState(supported ? Notification.permission : "denied");
  return (
    <div className="wait">
      <div className="acts">
        {permission === "default" && (
          <button
            type="button"
            className="btn line"
            onClick={() => void Notification.requestPermission().then(setPermission)}
          >
            <Bell size={18} aria-hidden="true" />
            Powiadom mnie, gdy będą gotowe
          </button>
        )}
        <Elapsed />
      </div>
      <p className="meta" role="status">
        {permission === "granted"
          ? "Damy Ci znać, gdy będą gotowe. Możesz przejść do innej karty, tylko tej nie zamykaj."
          : "Możesz przejść do innej karty, tylko tej nie zamykaj."}
      </p>
    </div>
  );
}

function ModeChoice({ onChoose }: { onChoose: (mode: "TUT" | "MUT") => void }) {
  const heading = useHeadingFocus();
  return (
    <div className="center">
      <div>
        <h1 tabIndex={-1} ref={heading}>
          Jak chcesz się uczyć?
        </h1>
        <p className="sub">Tryb wybierasz na całą sesję. W następnej możesz wziąć drugi.</p>
      </div>
      <div className="modes">
        <button type="button" className="mode" onClick={() => onChoose("TUT")}>
          <span className="pic" aria-hidden="true">
            <span className="ln">Krótkie wyjaśnienie</span>
            <span className="ln">Pytanie na sprawdzenie</span>
            <span className="tag">
              <Check size={13} />
              Ocena odpowiedzi
            </span>
          </span>
          <span>
            <b>
              Prowadź mnie
              <ArrowRight size={20} aria-hidden="true" />
            </b>
            <span className="about">
              Tutor sprawdzi, co już umiesz, i przeprowadzi Cię przez resztę małymi krokami.
            </span>
          </span>
        </button>
        <button type="button" className="mode" onClick={() => onChoose("MUT")}>
          <span className="pic" aria-hidden="true">
            <span className="bub">Twoje pytanie</span>
            <span className="ln">Odpowiedź tutora</span>
            <span className="tag s">
              <FileText size={13} />
              Źródło
            </span>
          </span>
          <span>
            <b>
              Mam pytania
              <ArrowRight size={20} aria-hidden="true" />
            </b>
            <span className="about">
              Pytasz, o co chcesz, a tutor odpowiada na podstawie sprawdzonych źródeł.
            </span>
          </span>
        </button>
      </div>
    </div>
  );
}

function useHeadingFocus() {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus({ preventScroll: true }), []);
  return heading;
}
