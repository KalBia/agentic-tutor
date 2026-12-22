import { ArrowUp, Check, CircleAlert, Copy, Flag, RotateCcw, TrendingUp } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { toast } from "../app";
import { toMarkdown } from "../markdown";
import { isGone, type Entry, type Session } from "../session";
import type { SessionControls } from "../useSession";
import { DECISION, GAP, waitingText } from "../wording";
import { AnswerBox } from "./AnswerBox";
import { TutorMark } from "./Bits";
import { EndCard } from "./EndCard";
import { Rich } from "./Rich";
import { Sources } from "./Sources";

const GREETING = {
  interview:
    "Zanim zaczniemy, zadam kilka krótkich pytań. To nie jest egzamin: jeśli czegoś nie wiesz, po prostu to powiedz.",
  asking: "O co chcesz zapytać? Przy każdej odpowiedzi podam źródła.",
};

type Props = { session: Session; controls: SessionControls };

export function Conversation({ session: s, controls }: Props) {
  const scroll = useRef<HTMLDivElement>(null);
  const talk = useRef<HTMLDivElement>(null);
  const [text, setText] = useState("");
  const asking = s.phase === "asking";
  const talked = s.entries.length > 0 || asking || s.phase === "interview" || s.phase === "learning";
  useReadFromTheFirstNew(scroll, talk, s);
  const last = s.entries.findLast((entry) => entry.kind === "question");
  const question = s.open && last?.kind === "question" ? last : null;

  return (
    <div className="chat">
      {/* oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- scrolled with the keyboard */}
      <div className="scroll" ref={scroll} tabIndex={0} role="region" aria-label="Rozmowa">
        <div className={`talk ${s.ending && !talked ? "alone" : ""}`} ref={talk}>
          <div className="talk-log" role="log">
            {talked && <Tutor text={asking ? GREETING.asking : GREETING.interview} />}
            {s.entries.map((entry, n) => (
              <Message key={n} entry={entry} session={s} controls={controls} />
            ))}
          </div>
          {s.waiting && !s.requestedEnd && (
            <Thinking key={`${s.entries.length}${s.waiting}`} text={waitingText(s)} searching={s.searching} />
          )}
          {s.ending && text.trim() && <Unsent text={text.trim()} />}
          {s.ending && <EndCard session={s} />}
        </div>
      </div>
      {!s.ending && (
        <AnswerBox
          text={text}
          setText={setText}
          label={asking ? "Twoje pytanie" : "Twoja odpowiedź"}
          placeholder={
            s.waiting ? `${waitingText(s)}…` : asking ? "Zadaj pytanie" : "Napisz odpowiedź"
          }
          disabled={s.waiting !== null || s.requestedEnd}
          onSend={asking ? controls.ask : controls.answer}
          onDontKnow={asking ? undefined : () => controls.answer(null)}
          hidden={question && <Reminder key={question.id} id={question.id} text={question.text} scroll={scroll} />}
        />
      )}
    </div>
  );
}

/** New messages are read from the beginning, so the first of them goes to the top of the view. */
function useReadFromTheFirstNew(
  scroll: RefObject<HTMLDivElement | null>,
  talk: RefObject<HTMLDivElement | null>,
  s: Session,
) {
  const mine = s.entries.at(-1)?.kind === "mine";
  const batch = useRef(0); // entries before the newest batch, which starts after the student's words
  useLayoutEffect(() => {
    const box = scroll.current!;
    const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const to = (top: number) => box.scrollTo({ top, behavior: calm ? "auto" : "smooth" });
    if (mine) {
      batch.current = s.entries.length;
      to(box.scrollHeight);
      return;
    }
    if (s.ending) {
      const card = talk.current!.lastElementChild as HTMLElement;
      to(card.offsetTop - box.offsetTop - 24);
      return;
    }
    const first = talk.current!.querySelectorAll<HTMLElement>("[data-entry]")[batch.current];
    if (first) to(first.offsetTop - box.offsetTop - 24);
  }, [s.entries.length, mine, s.ending, scroll, talk]);
}

/** The question, when it is scrolled out of sight. */
function Reminder({ id, text, scroll }: { id: string; text: string; scroll: RefObject<HTMLDivElement | null> }) {
  const [away, setAway] = useState(false);
  const find = () => document.getElementById(`q-${id}`);
  useEffect(() => {
    const question = document.getElementById(`q-${id}`);
    if (!question) return;
    const observer = new IntersectionObserver(([entry]) => setAway(entry.intersectionRatio < 0.95), {
      root: scroll.current,
      threshold: [0, 0.5, 0.95, 1],
    });
    observer.observe(question);
    return () => observer.disconnect();
  }, [id, scroll]);
  if (!away) return null;
  return (
    <button
      type="button"
      className="again"
      onClick={() => find()?.scrollIntoView({ block: "center", behavior: "smooth" })}
    >
      <span className="cutoff">
        <Rich text={text} flat />
      </span>
      <ArrowUp size={16} aria-hidden="true" />
      <span className="sr">Przejdź do pytania</span>
    </button>
  );
}

function Thinking({ text, searching }: { text: string; searching: boolean }) {
  return (
    <div className="think in">
      <TutorMark />
      <div>
        <b role="status">{text}</b> <Elapsed />
        {searching && (
          <>
            <br />
            <small role="status">
              Brakuje materiałów, więc szukamy nowych i je sprawdzamy. To może potrwać kilka minut.
            </small>
          </>
        )}
      </div>
    </div>
  );
}

/** Time since this was shown; not announced, it changes every second. */
export function Elapsed() {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const start = Date.now();
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - start) / 1000)), 1000);
    return () => clearInterval(timer);
  }, []);
  return (
    <time aria-hidden="true" className="elapsed">
      {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}
    </time>
  );
}

/** What the student was writing when the session ended. */
const Unsent = ({ text }: { text: string }) => (
  <div className="unsent">
    <p className="meta">Tego nie zdążyliśmy wysłać:</p>
    <div className="me">{text}</div>
    <button type="button" className="btn quiet" onClick={() => void copy(text)}>
      <Copy size={16} aria-hidden="true" />
      Kopiuj
    </button>
  </div>
);

async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast("Skopiowane");
  } catch {
    toast("Przeglądarka nie pozwala kopiować");
  }
}

const Tutor = ({ text }: { text: string }) => (
  <div>
    <div className="who">
      <TutorMark />
      Tutor
    </div>
    <div className="text">
      <Rich text={text} />
    </div>
  </div>
);

const FEEDBACK_ICON = { opanowana: Check, pogłębienie: TrendingUp, powtórzenie: RotateCcw };

function Message({ entry, session, controls }: { entry: Entry } & Props) {
  switch (entry.kind) {
    case "tutor":
      return <Explanation entry={entry} session={session} controls={controls} />;
    case "question":
      return (
        <div className="q in" data-entry>
          <small>
            {entry.of ? `Pytanie ${entry.number} z ${entry.of}` : "Sprawdź się"}
            {entry.of && (
              <span className="dots" aria-hidden="true">
                {Array.from({ length: entry.of }, (_, n) => (
                  <i key={n} className={n < entry.number! ? "on" : ""} />
                ))}
              </span>
            )}
          </small>
          <div className="q-text" id={`q-${entry.id}`}>
            <Rich text={entry.text} />
          </div>
        </div>
      );
    case "mine":
      return (
        <div className="me in" data-entry>
          <span className="sr">{session.phase === "asking" ? "Twoje pytanie: " : "Twoja odpowiedź: "}</span>
          {entry.text ?? "Nie wiem"}
        </div>
      );
    case "feedback": {
      const { title, look } = DECISION[entry.decision];
      const Icon = FEEDBACK_ICON[entry.decision];
      return (
        <div className={`fb in ${look}`} data-entry>
          <span className="badge">
            <Icon size={20} aria-hidden="true" />
          </span>
          <b>{title}</b>
          <div className="fb-text">
            <Rich text={entry.text} />
          </div>
        </div>
      );
    }
    case "gap": {
      const { title, text } = GAP[entry.cause](entry.topic);
      return (
        <div className="fb in warn gapx" data-entry>
          <span className="badge">
            <Flag size={20} aria-hidden="true" />
          </span>
          <b>{title}</b>
          <p>{text}</p>
        </div>
      );
    }
    case "failed": {
      const newest = session.entries.at(-1) === entry && !session.ending && !session.requestedEnd;
      return (
        <div className="fb in err gapx" data-entry>
          <span className="badge">
            <CircleAlert size={20} aria-hidden="true" />
          </span>
          <b>Nie udało się przygotować odpowiedzi</b>
          <p>To błąd techniczny, a nie brak materiałów.</p>
          {newest && (
            <button type="button" className="btn line" onClick={() => controls.ask(entry.question)}>
              <RotateCcw size={16} aria-hidden="true" />
              Zapytaj jeszcze raz
            </button>
          )}
        </div>
      );
    }
  }
}

function Explanation({ entry, session, controls }: { entry: Entry & { kind: "tutor" } } & Props) {
  const stale = entry.sources.some(({ id }) => isGone(session.reports[id]));
  return (
    <div className="in" data-entry>
      <div className="who">
        <TutorMark />
        Tutor{entry.step && <small>Krok {entry.step}</small>}
      </div>
      <div className="text">
        <Rich text={entry.text} />
      </div>
      <div className="under">
        <Sources
          sources={entry.sources}
          reports={session.reports}
          onReport={session.ending || session.requestedEnd ? null : controls.report}
        />
        <button type="button" className="icon" aria-label="Kopiuj wyjaśnienie" title="Kopiuj" onClick={() => void copy(toMarkdown(entry.text))}>
          <Copy size={16} />
        </button>
      </div>
      {stale && (
        <p className="old">
          <CircleAlert size={16} aria-hidden="true" />
          To wyjaśnienie korzysta z wycofanego źródła. Sprawdź je w innym miejscu.
        </p>
      )}
    </div>
  );
}
