import { Archive, CircleAlert } from "lucide-react";
import { useState } from "react";
import { useApp } from "../app";
import type { Subject } from "../protocol";
import { usePrefs } from "../prefs";
import { fits } from "../search";
import { ago, goalCount } from "../text";
import { Choice, Filter, Marked, Orb } from "./Bits";
import { Composer } from "./Composer";

const BACK = 3;

export function Home() {
  const { library } = useApp();
  const { archive } = usePrefs();
  const live = library.subjects.filter((s) => !archive.includes(s.subject));
  const first = library.state === "ready" && library.subjects.length === 0;
  return (
    <>
      <header>
        <h1 className="hello" tabIndex={-1}>
          {first ? "Czego chcesz się nauczyć?" : "Czego się dziś uczymy?"}
        </h1>
        <Composer />
      </header>
      {library.state === "failed" && <LoadError />}
      {first && <HowItWorks />}
      {live.length > 0 && <GoBack subjects={live} />}
      {library.subjects.length > 0 && <AllSubjects />}
    </>
  );
}

export function LoadError() {
  const { library } = useApp();
  return (
    <div className="fb err gapx" role="alert">
      <span className="badge">
        <CircleAlert size={20} aria-hidden="true" />
      </span>
      <b>Nie udało się wczytać Twoich przedmiotów</b>
      <p>Serwer nie odpowiada. Twoje cele i materiały są na nim bezpieczne.</p>
      <button type="button" className="btn line" onClick={library.reload}>
        Spróbuj ponownie
      </button>
    </div>
  );
}

const STEPS = [
  ["Szukamy i sprawdzamy materiały", "Także Twoje pliki. Do nauki trafia tylko to, co przejdzie kontrolę."],
  ["Uczysz się po swojemu", "Krok po kroku z tutorem albo zadając pytania."],
  ["Widzisz, skąd to wiadomo", "Przy każdym wyjaśnieniu są źródła. Błąd możesz zgłosić."],
];
const HowItWorks = () => (
  <section className="sect" aria-labelledby="how">
    <div>
      <h2 id="how">Jak to działa</h2>
    </div>
    <ul className="back stack">
      {STEPS.map(([title, text]) => (
        <li key={title} className="goal still">
          <b>{title}</b>
          <span className="meta">{text}</span>
        </li>
      ))}
    </ul>
  </section>
);

function GoBack({ subjects }: { subjects: Subject[] }) {
  const { learnAgain } = useApp();
  const goals = subjects
    .flatMap(({ subject, goals: own }) => own.map((goal) => ({ ...goal, subject })))
    .sort((a, b) => b.last_used.localeCompare(a.last_used))
    .slice(0, BACK);
  return (
    <section className="sect" aria-labelledby="back">
      <div>
        <h2 id="back">Wróć do nauki</h2>
      </div>
      <div className="back">
        {goals.map(({ subject, goal, last_used }) => (
          <button key={subject + goal} type="button" className="goal" onClick={() => learnAgain(subject, goal)}>
            <b>{goal}</b>
            <span className="meta">
              <Orb name={subject} />
              <span className="cutoff">{subject}</span>
              <span className="when">{ago(last_used)}</span>
            </span>
          </button>
        ))}
      </div>
    </section>
  );
}

function AllSubjects() {
  const { library, goSubject } = useApp();
  const { archive } = usePrefs();
  const [query, setQuery] = useState("");
  const [order, setOrder] = useState<"recent" | "az">("recent");
  const [showArchive, setShowArchive] = useState(false);
  const archived = library.subjects.filter((s) => archive.includes(s.subject));
  const from = showArchive ? archived : library.subjects.filter((s) => !archive.includes(s.subject));
  const sorted = order === "az" ? [...from].sort((a, b) => a.subject.localeCompare(b.subject, "pl")) : from;
  // Found by its name, or by a goal, which is then shown instead of the count.
  const hits = sorted.flatMap((s) => {
    const byName = !query.trim() || fits(s.subject, query);
    const goal = byName ? null : s.goals.find((g) => fits(g.goal, query))?.goal;
    return goal === undefined ? [] : [{ ...s, goal }];
  });
  return (
    <section className="sect" aria-labelledby="all">
      <div>
        <h2 id="all">{showArchive ? "Archiwum" : "Przedmioty"}</h2>
        <Filter label="Filtruj przedmioty i cele" value={query} onChange={setQuery} />
        <Choice
          label="Kolejność"
          options={[
            { value: "recent", label: "Ostatnie" },
            { value: "az", label: "A–Z" },
          ]}
          value={order}
          onChange={setOrder}
        />
      </div>
      {hits.length > 0 ? (
        <div className="tiles">
          {hits.map(({ subject, goals, goal }) => (
            <button key={subject} type="button" className="tile" title={subject} onClick={() => goSubject(subject)}>
              <Orb name={subject} size={38} />
              <span>
                <span className="two">
                  <Marked text={subject} query={query} />
                </span>
                <small className={goal ? "two" : ""}>
                  {goal ? (
                    <Marked text={goal} query={query} />
                  ) : (
                    `${goalCount(goals.length)}, ${ago(goals[0].last_used)}`
                  )}
                </small>
              </span>
            </button>
          ))}
        </div>
      ) : (
        <p className="empty" role="status">
          {query.trim()
            ? `Żaden przedmiot ani cel nie pasuje do „${query.trim()}”.`
            : showArchive
              ? "Archiwum jest puste."
              : "Wszystkie przedmioty są w archiwum."}
        </p>
      )}
      {(archived.length > 0 || showArchive) && (
        <button type="button" className="btn quiet start" onClick={() => setShowArchive(!showArchive)}>
          <Archive size={16} aria-hidden="true" />
          {showArchive ? "Wróć do bieżących" : `Archiwum (${archived.length})`}
        </button>
      )}
    </section>
  );
}
