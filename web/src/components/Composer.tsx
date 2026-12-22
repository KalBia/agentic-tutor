import { Combobox } from "@base-ui/react/combobox";
import { ArrowRight, BookOpen, ChevronDown, CircleAlert, FileText, LoaderCircle, Paperclip, Plus, Search, X } from "lucide-react";
import { useRef, useState, type SubmitEvent } from "react";
import { useApp, type DraftFile } from "../app";
import { ACCEPTED_EXTENSIONS, MAX_FILES, MAX_UPLOAD_MB } from "../protocol";
import { fits, near, sameName, similar } from "../search";
import { touch, upperFirst } from "../text";
import { Marked, Orb } from "./Bits";

const PROBLEM: Record<Exclude<DraftFile["state"], "ok" | "busy">, string> = {
  no_name: "Ten plik nie ma nazwy.",
  unsupported_type: "Tego formatu nie czytamy.",
  too_large: `Ma ponad ${MAX_UPLOAD_MB} MB.`,
  unreadable: "Nie udało się go odczytać.",
  no_text: "Nie ma w nim tekstu. Zamień skan na PDF z tekstem.",
  too_many: `Najwyżej ${MAX_FILES} plików naraz.`,
  failed: "Nie udało się go wysłać. Dodaj go jeszcze raz.",
};

/** The one place to say what to learn. With `subject` it belongs to the page of that subject. */
export function Composer({ subject: fixed }: { subject?: string }) {
  const { library, draft, setDraft, addFiles, learnNew, learnAgain } = useApp();
  const [wrong, setWrong] = useState<"subject" | "goal" | null>(null);
  const [dragged, setDragged] = useState(false);
  const goal = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const subject = fixed ?? draft.subject;
  const known = library.subjects.find((s) => sameName(s.subject, subject));
  const twin = known && similar(known.goals.map((g) => g.goal), draft.text);
  const busy = draft.files.some((file) => file.state === "busy");
  const bad = draft.files.some((file) => file.state !== "busy" && file.state !== "ok");

  function submit(event: SubmitEvent) {
    event.preventDefault();
    if (busy) return;
    const text = draft.text.trim();
    if (!subject || !text) {
      setWrong(subject ? "goal" : "subject");
      (subject ? goal.current : document.getElementById("pick"))?.focus();
      return;
    }
    const files = draft.files.flatMap(({ id, name }) => (id ? [{ id, name }] : []));
    learnNew(known?.subject ?? subject, text, files);
  }

  return (
    <form
      className={`compose ${dragged ? "drag" : ""}`}
      onSubmit={submit}
      onDragOver={(event) => {
        event.preventDefault();
        setDragged(true);
      }}
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragged(false);
      }}
      onDrop={(event) => {
        event.preventDefault();
        setDragged(false);
        addFiles([...event.dataTransfer.files]);
      }}
    >
      {!fixed && (
        <div className="bar">
          <SubjectPicker
            wrong={wrong === "subject"}
            onPick={(name) => {
              setDraft({ subject: name });
              setWrong(null);
            }}
            focusNext={goal}
          />
        </div>
      )}
      <label className="sr" htmlFor="goal">
        Cel nauki
      </label>
      <textarea
        id="goal"
        ref={goal}
        rows={2}
        maxLength={2000}
        value={draft.text}
        aria-invalid={wrong === "goal" || undefined}
        aria-describedby={wrong ? "compose-error" : undefined}
        placeholder={
          fixed
            ? "Dodaj nowy cel: co chcesz umieć?"
            : "Co chcesz umieć? Na przykład: liczyć całki z twierdzenia o residuach"
        }
        onChange={(event) => {
          setDraft({ text: event.target.value });
          setWrong(null);
        }}
        onKeyDown={(event) => {
          if (event.key !== "Enter" || event.shiftKey || touch || event.nativeEvent.isComposing) return;
          event.preventDefault();
          event.currentTarget.form?.requestSubmit();
        }}
      />
      {wrong && (
        <p className="wrong-t" role="alert" id="compose-error">
          <CircleAlert size={18} aria-hidden="true" />
          {wrong === "subject" ? "Wybierz przedmiot, do którego należy ten cel." : "Napisz, co chcesz umieć."}
        </p>
      )}
      {known && twin && (
        <p className="skip">
          Masz już podobny cel: „{twin}”.
          <button type="button" className="link" onClick={() => learnAgain(known.subject, twin)}>
            Wróć do niego
          </button>
        </p>
      )}
      <Files />
      {bad && (
        <p className="skip">
          <CircleAlert size={16} aria-hidden="true" />
          Pliki z błędami pominiemy.
        </p>
      )}
      <div className="bar">
        <button
          type="button"
          id="add-files"
          className="btn quiet"
          title={`TXT, MD, PDF, PPTX lub HTML, do ${MAX_UPLOAD_MB} MB`}
          onClick={() => picker.current?.click()}
        >
          <Paperclip size={18} aria-hidden="true" />
          <span>
            Dodaj materiały<span className="wide"> z kursu</span>
          </span>
        </button>
        <input
          ref={picker}
          type="file"
          multiple
          hidden
          accept={ACCEPTED_EXTENSIONS.join(",")}
          onChange={(event) => {
            addFiles([...(event.target.files ?? [])]);
            event.target.value = ""; // the same file may be chosen again
          }}
        />
        <button className="btn main" disabled={busy}>
          Zacznij
          <ArrowRight size={18} aria-hidden="true" />
        </button>
      </div>
    </form>
  );
}

function Files() {
  const { draft, setDraft } = useApp();
  if (!draft.files.length) return null;
  return (
    <ul className="chips" aria-label="Dodane pliki">
      {draft.files.map((file) => {
        const problem = file.state === "ok" || file.state === "busy" ? null : PROBLEM[file.state];
        return (
          <li key={file.key} className={`chip ${problem ? "bad" : ""} ${file.state}`}>
            {file.state === "busy" ? (
              <LoaderCircle size={16} aria-hidden="true" />
            ) : (
              <FileText size={16} aria-hidden="true" />
            )}
            <span className="cutoff" title={file.name}>
              {file.name}
            </span>
            {file.state === "busy" && <small>czytam</small>}
            {problem && <small role="alert">{problem}</small>}
            <button
              type="button"
              className="icon"
              aria-label={`Usuń ${file.name}`}
              onClick={() => {
                setDraft((d) => ({ files: d.files.filter((other) => other.key !== file.key) }));
                document.getElementById("add-files")?.focus();
              }}
            >
              <X size={15} />
            </button>
          </li>
        );
      })}
    </ul>
  );
}

type PickerProps = {
  wrong: boolean;
  onPick: (name: string) => void;
  focusNext: React.RefObject<HTMLTextAreaElement | null>;
};
function SubjectPicker({ wrong, onPick, focusNext }: PickerProps) {
  const { library, draft } = useApp();
  const [query, setQuery] = useState("");
  const names = library.subjects.map((s) => s.subject);
  const typed = query.trim();
  const found = typed ? names.filter((name) => fits(name, typed)) : names;
  const maybe = found.length ? [] : near(names, typed);
  const isNew = typed !== "" && !names.some((name) => sameName(name, typed));
  const fresh = upperFirst(typed);
  return (
    <Combobox.Root
      items={[...maybe, ...found, ...(isNew ? [fresh] : [])]}
      filter={null}
      autoHighlight
      value={draft.subject || null}
      onValueChange={(name: string | null) => name && onPick(name)}
      inputValue={query}
      onInputValueChange={setQuery}
    >
      <Combobox.Trigger
        id="pick"
        className={`pick ${draft.subject ? "" : "none"} ${wrong ? "wrong" : ""}`}
        aria-label={draft.subject ? `Przedmiot: ${draft.subject}` : "Wybierz przedmiot"}
        aria-describedby={wrong ? "compose-error" : undefined}
      >
        {draft.subject ? <Orb name={draft.subject} /> : <BookOpen size={18} aria-hidden="true" />}
        <span className="cutoff">
          {draft.subject || (names.length ? "Wybierz przedmiot" : "Wpisz przedmiot")}
        </span>
        <ChevronDown size={16} aria-hidden="true" />
      </Combobox.Trigger>
      <Combobox.Portal>
        <Combobox.Positioner className="positioner" sideOffset={8} align="start">
          <Combobox.Popup className="pop" aria-label="Wybór przedmiotu" finalFocus={() => (draft.subject ? focusNext.current : true)}>
            <label className="filter">
              <Search size={16} aria-hidden="true" />
              <span className="sr">Znajdź lub dodaj przedmiot</span>
              <Combobox.Input placeholder="Znajdź lub dodaj przedmiot" maxLength={200} />
            </label>
            {maybe.length > 0 && <p className="group-label">Czy chodziło o</p>}
            <Combobox.List className="hits">
              {(name: string) => (
                <Combobox.Item key={name} value={name} className="hit">
                  {isNew && name === fresh ? <Plus size={24} aria-hidden="true" /> : <Orb name={name} />}
                  <span>
                    <span className="two">
                      {isNew && name === fresh ? `Dodaj „${name}”` : <Marked text={name} query={typed} />}
                    </span>
                  </span>
                </Combobox.Item>
              )}
            </Combobox.List>
            {!names.length && !typed && <p className="empty">Wpisz nazwę, a dodamy nowy przedmiot.</p>}
          </Combobox.Popup>
        </Combobox.Positioner>
      </Combobox.Portal>
    </Combobox.Root>
  );
}
