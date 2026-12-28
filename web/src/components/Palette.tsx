import { Autocomplete } from "@base-ui/react/autocomplete";
import { Dialog } from "@base-ui/react/dialog";
import { CornerDownLeft, Plus, Search } from "lucide-react";
import { useState } from "react";
import { useApp } from "../app";
import type { Subject } from "../protocol";
import { usePrefs } from "../prefs";
import { fits, near, sameName } from "../search";
import { ago, goalCount, upperFirst } from "../text";
import { Marked, Orb } from "./Bits";

type Hit = { key: string; label: string; note?: string; subject?: string; run: () => void };
type Group = { label: string; items: Hit[] };

const RECENT = 6;

type Props = { open: boolean; onOpenChange: (open: boolean) => void };

export const Palette = ({ open, onOpenChange }: Props) => (
  <Dialog.Root open={open} onOpenChange={onOpenChange}>
    <Dialog.Portal>
      <Dialog.Backdrop className="backdrop" />
      <Dialog.Popup className="palette" aria-label="Szukaj przedmiotu lub celu">
        <Results onDone={() => onOpenChange(false)} />
      </Dialog.Popup>
    </Dialog.Portal>
  </Dialog.Root>
);

function Results({ onDone }: { onDone: () => void }) {
  const [query, setQuery] = useState("");
  const groups = useGroups(query.trim());
  return (
    <Autocomplete.Root
      items={groups}
      value={query}
      onValueChange={setQuery}
      open
      inline
      filter={null}
      autoHighlight="always"
      keepHighlight
      itemToStringValue={(hit: Hit) => hit.label}
    >
      <label className="field">
        <Search size={20} aria-hidden="true" />
        <span className="sr">Szukaj przedmiotu lub celu</span>
        <Autocomplete.Input placeholder="Szukaj przedmiotu lub celu" maxLength={200} />
      </label>
      <Autocomplete.List className="hits">
        {(group: Group) => (
          <Autocomplete.Group key={group.label} items={group.items}>
            <Autocomplete.GroupLabel className="group-label">{group.label}</Autocomplete.GroupLabel>
            <Autocomplete.Collection>
              {(hit: Hit) => (
                <Autocomplete.Item
                  key={hit.key}
                  value={hit}
                  className="hit"
                  onClick={() => {
                    onDone();
                    hit.run();
                  }}
                >
                  {hit.subject ? <Orb name={hit.subject} /> : <Plus size={24} aria-hidden="true" />}
                  <span>
                    <span className="two">
                      <Marked text={hit.label} query={query} />
                    </span>
                    {hit.note && <small className="cutoff">{hit.note}</small>}
                  </span>
                  <CornerDownLeft size={16} aria-hidden="true" />
                </Autocomplete.Item>
              )}
            </Autocomplete.Collection>
          </Autocomplete.Group>
        )}
      </Autocomplete.List>
      {groups.length === 0 && <p className="empty">Tu pojawią się Twoje przedmioty i cele.</p>}
      <div className="keys" aria-hidden="true">
        <span>
          <kbd>↑</kbd>
          <kbd>↓</kbd>wybór
        </span>
        <span>
          <kbd>Enter</kbd>otwórz
        </span>
        <span>
          <kbd>Esc</kbd>zamknij
        </span>
      </div>
    </Autocomplete.Root>
  );
}

function useGroups(query: string): Group[] {
  const { library, goSubject, goHome, learnAgain } = useApp();
  const { archive } = usePrefs();
  const all = library.subjects;
  const names = all.map((s) => s.subject);

  const subjectHit = ({ subject, goals }: Subject): Hit => ({
    key: subject,
    label: subject,
    note: `${goalCount(goals.length)}, ${ago(goals[0].last_used)}`,
    subject,
    run: () => goSubject(subject),
  });
  const found = query
    ? all.filter((s) => fits(s.subject, query))
    : all.filter((s) => !archive.includes(s.subject)).slice(0, RECENT);
  const maybe = query && !found.length ? near(names, query) : [];
  const goals: Hit[] = !query
    ? []
    : all.flatMap(({ subject, goals: own }) =>
        own
          .filter((g) => fits(`${g.goal} ${subject}`, query))
          .map((g) => ({
            key: `${subject}\n${g.goal}`,
            label: g.goal,
            note: `${subject}, ${ago(g.last_used)}`,
            subject,
            run: () => learnAgain(subject, g.goal),
          })),
      );
  const isNew = query && !names.some((name) => sameName(name, query));
  const name = upperFirst(query);
  const add: Hit = {
    key: "+",
    label: `Nowy przedmiot „${name}”`,
    run: () => {
      goHome({ subject: name });
      requestAnimationFrame(() => document.getElementById("goal")?.focus());
    },
  };
  return [
    { label: "Czy chodziło o", items: all.filter((s) => maybe.includes(s.subject)).map(subjectHit) },
    { label: query ? "Przedmioty" : "Ostatnie przedmioty", items: found.map(subjectHit) },
    { label: "Cele", items: goals },
    // Said above the only thing left to choose.
    { label: found.length || maybe.length || goals.length ? "Dodaj" : "Nic nie znaleźliśmy", items: isNew ? [add] : [] },
  ].filter((group) => group.items.length > 0);
}
