import { Dialog } from "@base-ui/react/dialog";
import { Popover } from "@base-ui/react/popover";
import { Check, CircleAlert, ExternalLink, FileText, Flag, Globe, LoaderCircle, X } from "lucide-react";
import { useRef, useState, type SubmitEvent } from "react";
import { toast } from "../app";
import type { Source } from "../protocol";
import type { Report } from "../session";
import { readSource, sourceLabels } from "../text";
import { Rich } from "./Rich";

type Look = { title: string; text: (reason: string) => string; look: string };
const STATE: Record<Report["state"], Look> = {
  checking: {
    title: "Recenzent sprawdza zgłoszenie",
    text: () => "Możesz uczyć się dalej, damy znać o wyniku.",
    look: "busy",
  },
  withdrawn: {
    title: "Wycofane po Twoim zgłoszeniu",
    text: (reason) => `${reason} Tutor nie będzie już z niego korzystać.`.trim(),
    look: "out",
  },
  kept: { title: "Sprawdzone, bez zmian", text: (reason) => reason, look: "kept" },
  refused: { title: "Już wycofane", text: () => "Tutor nie korzysta już z tego fragmentu.", look: "out" },
  failed: {
    title: "Nie udało się sprawdzić",
    text: () => "To błąd techniczny. Zgłoś jeszcze raz za chwilę.",
    look: "fail",
  },
};

type Props = {
  sources: Source[];
  reports: Record<string, Report>;
  onReport: ((fragmentId: string, description: string) => void) | null; // null after the end
};
export function Sources({ sources, reports, onReport }: Props) {
  const names = sourceLabels(sources.map(({ source }) => source));
  return (
    <>
      {sources.map(({ id, source }, n) => (
        <SourceChip key={id} id={id} source={source} name={names[n]} report={reports[id]} onReport={onReport} />
      ))}
    </>
  );
}

type ChipProps = { id: string; source: string; name: string; report?: Report; onReport: Props["onReport"] };
function SourceChip({ id, source, name, report, onReport }: ChipProps) {
  const [open, setOpen] = useState(false);
  const [reporting, setReporting] = useState(false);
  const chip = useRef<HTMLButtonElement>(null);
  const { label, page, url, part } = readSource(source);
  const state = report && STATE[report.state];
  const canReport = onReport && (!report || report.state === "failed");
  return (
    <>
      <Popover.Root open={open} onOpenChange={setOpen}>
        <Popover.Trigger ref={chip} data-fragment={id} className={`source ${state?.look ?? ""}`}>
          {report?.state === "checking" ? (
            <LoaderCircle size={15} aria-hidden="true" />
          ) : url ? (
            <Globe size={15} aria-hidden="true" />
          ) : (
            <FileText size={15} aria-hidden="true" />
          )}
          <span className="cutoff">{name}</span>
          {state?.look === "out" && <X className="mark" size={15} aria-hidden="true" />}
          {state?.look === "kept" && <Check className="mark" size={15} aria-hidden="true" />}
          {state?.look === "fail" && <CircleAlert className="mark" size={15} aria-hidden="true" />}
          {state && <span className="sr">, {state.title}</span>}
        </Popover.Trigger>
        <Popover.Portal>
          <Popover.Positioner className="positioner" side="top" align="start" sideOffset={8}>
            <Popover.Popup className="pop">
              <div className="src">
                <Popover.Title render={<b />}>{page}</Popover.Title>
                <p>{[url ? label : "Twój plik", part && `część ${part}`].filter(Boolean).join(", ")}</p>
                {report && state && (
                  <div>
                    <b>{state.title}</b>
                    <Rich text={state.text(report.text)} />
                  </div>
                )}
                {(url || canReport) && (
                  <div className="bar">
                    {url && (
                      <a className="btn quiet" href={url} target="_blank" rel="noreferrer">
                        <ExternalLink size={16} aria-hidden="true" />
                        Otwórz stronę<span className="sr"> w nowej karcie</span>
                      </a>
                    )}
                    {canReport && (
                      <button
                        type="button"
                        className="btn quiet"
                        onClick={() => {
                          setOpen(false);
                          setReporting(true);
                        }}
                      >
                        <Flag size={16} aria-hidden="true" />
                        Zgłoś błąd
                      </button>
                    )}
                  </div>
                )}
              </div>
            </Popover.Popup>
          </Popover.Positioner>
        </Popover.Portal>
      </Popover.Root>
      <Dialog.Root open={reporting} onOpenChange={setReporting}>
        <Dialog.Portal>
          <Dialog.Backdrop className="backdrop" />
          <Dialog.Popup className="dialog" finalFocus={chip}>
            <ReportForm
              name={name}
              ended={!onReport}
              onSend={(description) => {
                setReporting(false);
                onReport?.(id, description);
                toast("Zgłoszenie wysłane");
              }}
            />
          </Dialog.Popup>
        </Dialog.Portal>
      </Dialog.Root>
    </>
  );
}

type FormProps = { name: string; ended: boolean; onSend: (description: string) => void };
function ReportForm({ name, ended, onSend }: FormProps) {
  const [empty, setEmpty] = useState(false);
  const field = useRef<HTMLTextAreaElement>(null);
  function submit(event: SubmitEvent) {
    event.preventDefault();
    if (ended) return;
    const text = field.current!.value.trim();
    if (text) return onSend(text);
    setEmpty(true);
    field.current!.focus();
  }
  return (
    <form className="box" onSubmit={submit}>
      <div>
        <Dialog.Title render={<h2 />}>Co się nie zgadza?</Dialog.Title>
        <Dialog.Description render={<p />}>
          {name}. Sprawdzimy to źródło jeszcze raz i wycofamy je, jeśli potwierdzimy błąd.
        </Dialog.Description>
      </div>
      <label className="sr" htmlFor="report">
        Opis błędu
      </label>
      <textarea
        id="report"
        ref={field}
        maxLength={5000}
        placeholder="Na przykład: we wzorze brakuje czynnika 2πi"
        aria-invalid={empty || undefined}
        aria-describedby={empty ? "report-error" : undefined}
        onChange={() => setEmpty(false)}
      />
      {empty && (
        <p className="wrong-t" id="report-error" role="alert">
          <CircleAlert size={18} aria-hidden="true" />
          Opisz błąd, żeby było wiadomo, co sprawdzić.
        </p>
      )}
      {ended && (
        <p className="wrong-t" role="alert">
          <CircleAlert size={18} aria-hidden="true" />
          Sesja się skończyła, więc zgłoszenia nie da się już wysłać.
        </p>
      )}
      <div className="bar">
        <Dialog.Close className="btn quiet">{ended ? "Zamknij" : "Anuluj"}</Dialog.Close>
        <button className="btn main" disabled={ended}>
          Wyślij zgłoszenie
        </button>
      </div>
    </form>
  );
}
