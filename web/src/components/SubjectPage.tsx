import { Tabs } from "@base-ui/react/tabs";
import { Archive, ArchiveRestore, ArrowRight, Check, ExternalLink, FileText, Globe, Pin } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { toast, useApp } from "../app";
import { fetchMaterials, type Material, type Subject } from "../protocol";
import { setArchived, togglePin, usePrefs } from "../prefs";
import { fits, includes } from "../search";
import { ago, goalCount, readSource } from "../text";
import { Choice, Filter, Marked, Orb } from "./Bits";
import { Composer } from "./Composer";

const MANY = 7; // from here on a list has a filter

export function SubjectPage({ subject }: { subject: Subject }) {
  const name = subject.subject;
  const [tab, setTab] = useState<string>("goals");
  const [goalFilter, setGoalFilter] = useState("");
  const [onlyOpen, setOnlyOpen] = useState(false);
  const [materialFilter, setMaterialFilter] = useState("");
  const materials = useMaterials(name);
  return (
    <>
      <header>
        <Head subject={subject} />
        <Composer subject={name} />
      </header>
      <Tabs.Root className="sect" value={tab} onValueChange={(value) => setTab(String(value))}>
        <div>
          <Tabs.List className="tabs" aria-label="Zawartość przedmiotu">
            <Tabs.Tab value="goals">
              Cele<small>{subject.goals.length}</small>
            </Tabs.Tab>
            <Tabs.Tab value="materials">
              Materiały{materials.list && <small>{materials.list.length}</small>}
            </Tabs.Tab>
          </Tabs.List>
          {tab === "goals" && subject.goals.length > MANY && (
            <Filter label="Filtruj cele" value={goalFilter} onChange={setGoalFilter} />
          )}
          {tab === "goals" && subject.goals.length > 3 && (
            <Choice
              label="Które cele"
              options={[
                { value: false, label: "Wszystkie" },
                { value: true, label: "Do dokończenia" },
              ]}
              value={onlyOpen}
              onChange={setOnlyOpen}
            />
          )}
          {tab === "materials" && (materials.list?.length ?? 0) > MANY && (
            <Filter label="Filtruj materiały" value={materialFilter} onChange={setMaterialFilter} />
          )}
        </div>
        <Tabs.Panel value="goals">
          <Goals subject={subject} query={goalFilter} onlyOpen={onlyOpen} />
          <p className="meta note">Masz nowe materiały? Dodaj je razem z nowym celem.</p>
        </Tabs.Panel>
        <Tabs.Panel value="materials">
          <Materials {...materials} query={materialFilter} />
          <p className="meta note">Tutor uczy tylko z tych materiałów, bez wycofanych. Nowe dodasz razem z nowym celem.</p>
        </Tabs.Panel>
      </Tabs.Root>
    </>
  );
}

function Head({ subject: { subject: name, goals } }: { subject: Subject }) {
  const { pins, archive } = usePrefs();
  const pinned = pins.includes(name);
  const archived = archive.includes(name);
  const archiveLabel = archived ? "Przywróć z archiwum" : "Przenieś do archiwum";
  return (
    <div className="head">
      <Orb name={name} size={60} />
      <div>
        <h1 tabIndex={-1} title={name}>
          {name}
        </h1>
        <p>
          {goalCount(goals.length)}
          {archived && ", w archiwum"}
        </p>
      </div>
      <div className="tools">
        <button
          type="button"
          className={`icon ${pinned ? "on" : ""}`}
          aria-label={pinned ? "Odepnij przedmiot" : "Przypnij przedmiot"}
          title={pinned ? "Odepnij" : "Przypnij"}
          onClick={() => togglePin(name)}
        >
          <Pin size={20} />
        </button>
        <button
          type="button"
          className="icon"
          aria-label={archiveLabel}
          title={archiveLabel}
          onClick={() => {
            setArchived(name, !archived);
            toast(archived ? "Przywrócono z archiwum" : "Przeniesiono do archiwum", {
              label: "Cofnij",
              run: () => {
                setArchived(name, archived);
                if (pinned) togglePin(name);
              },
            });
          }}
        >
          {archived ? <ArchiveRestore size={20} /> : <Archive size={20} />}
        </button>
      </div>
    </div>
  );
}

type GoalsProps = { subject: Subject; query: string; onlyOpen: boolean };
function Goals({ subject, query, onlyOpen }: GoalsProps) {
  const { learnAgain } = useApp();
  const hits = subject.goals.filter((g) => !(onlyOpen && g.achieved) && fits(g.goal, query));
  if (!hits.length)
    return (
      <p className="empty" role="status">
        {onlyOpen && !query.trim() ? "Wszystkie cele osiągnięte." : "Żaden cel nie pasuje."}
      </p>
    );
  return (
    <ul className="list">
      {hits.map((g) => (
        <li key={g.goal}>
          <button type="button" onClick={() => learnAgain(subject.subject, g.goal)}>
            <b>
              <Marked text={g.goal} query={query} />
            </b>
            <span className={`res ${g.achieved ? "ok" : ""}`}>
              {g.achieved && <Check size={15} aria-hidden="true" />}
              {g.achieved ? "Osiągnięty" : "Do dokończenia"}
            </span>
            <span className="when">{ago(g.last_used)}</span>
            <ArrowRight size={16} aria-hidden="true" />
          </button>
        </li>
      ))}
    </ul>
  );
}

type MaterialsState = { list: Material[] | null; failed: boolean; reload: () => void };

function useMaterials(subject: string): MaterialsState {
  const [state, setState] = useState<{ list: Material[] | null; failed: boolean }>({ list: null, failed: false });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let current = true;
    fetchMaterials(subject).then(
      (list) => current && setState({ list, failed: false }),
      () => current && setState({ list: null, failed: true }),
    );
    return () => {
      current = false;
    };
  }, [subject, attempt]);
  return { ...state, reload: useCallback(() => setAttempt((n) => n + 1), []) };
}

function Materials({ list, failed, reload, query }: MaterialsState & { query: string }) {
  if (failed)
    return (
      <p className="empty" role="alert">
        Nie udało się wczytać listy.{" "}
        <button type="button" className="link" onClick={reload}>
          Spróbuj ponownie
        </button>
      </p>
    );
  if (!list) return <p className="empty">Wczytujemy…</p>;
  const hits = list.filter((m) => {
    const { label, page } = readSource(m.source);
    return includes(`${m.source} ${label} ${page}`, query);
  });
  if (!hits.length)
    return (
      <p className="empty" role="status">
        Żaden materiał nie pasuje do „{query.trim()}”.
      </p>
    );
  return (
    <ul className="list mats">
      {hits.map((m) => (
        <MaterialRow key={m.type + m.source} material={m} />
      ))}
    </ul>
  );
}

function MaterialRow({ material: { source, added, withdrawn } }: { material: Material }) {
  const { label, page, url } = readSource(source);
  const inside = (
    <>
      {url ? <Globe size={18} aria-hidden="true" /> : <FileText size={18} aria-hidden="true" />}
      <span>
        <b className="two">{page}</b>
        <small>{url ? label : "Twój plik"}</small>
      </span>
      {withdrawn !== "none" && (
        <span className="res out">{withdrawn === "all" ? "Wycofany" : "Częściowo wycofany"}</span>
      )}
      <span className="when">{ago(added)}</span>
      {url ? <ExternalLink size={16} aria-hidden="true" /> : <i className="gap" />}
    </>
  );
  return (
    <li className={withdrawn === "all" ? "gone" : ""}>
      {url ? (
        <a href={url} target="_blank" rel="noreferrer">
          {inside}
          <span className="sr">otwiera się w nowej karcie</span>
        </a>
      ) : (
        <div>{inside}</div>
      )}
    </li>
  );
}
