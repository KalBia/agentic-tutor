import { AlertDialog } from "@base-ui/react/alert-dialog";
import { GraduationCap, Search } from "lucide-react";
import type { CSSProperties, ReactNode } from "react";
import { hueOf, usePrefs } from "../prefs";
import { marked } from "../search";

const style = (vars: Record<string, string | number>) => vars as CSSProperties;

function initials(name: string): string {
  const words = name.split(/\s+/).filter((word) => word.length > 1);
  return (words.length > 1 ? words[0][0] + words[1][0] : name.slice(0, 2)).toUpperCase();
}

/** The mark of a subject: always the same colour and letters. */
export function Orb({ name, size = 24 }: { name: string; size?: number }) {
  usePrefs(); // the colours are given out after the subjects are loaded
  return (
    <span className="orb" style={style({ "--h": hueOf(name), "--o": `${size}px` })} aria-hidden="true">
      {initials(name)}
    </span>
  );
}

export const Logo = () => (
  <span className="orb logo" aria-hidden="true">
    <GraduationCap size={15} />
  </span>
);

export const TutorMark = () => (
  <span className="orb tutor" aria-hidden="true">
    <GraduationCap size={14} />
  </span>
);

export const Marked = ({ text, query }: { text: string; query: string }) => (
  <>
    {marked(text, query).map((part, n) => (part.hit ? <mark key={n}>{part.text}</mark> : part.text))}
  </>
);

type FilterProps = { label: string; value: string; onChange: (value: string) => void };
export const Filter = ({ label, value, onChange }: FilterProps) => (
  <label className="filter">
    <Search size={16} aria-hidden="true" />
    <span className="sr">{label}</span>
    <input
      type="search"
      placeholder={label}
      value={value}
      autoComplete="off"
      onChange={(event) => onChange(event.target.value)}
    />
  </label>
);

type Option<T> = { value: T; label: string };
type ChoiceProps<T> = { label: string; options: Option<T>[]; value: T; onChange: (value: T) => void };
export const Choice = <T extends string | boolean>({ label, options, value, onChange }: ChoiceProps<T>) => (
  <div className="seg" role="group" aria-label={label}>
    {options.map((option) => (
      <button
        key={option.label}
        type="button"
        aria-pressed={option.value === value}
        onClick={() => onChange(option.value)}
      >
        {option.label}
      </button>
    ))}
  </div>
);

type ConfirmProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  children: ReactNode;
  confirm: string;
  onConfirm: () => void;
};
/** A question before something that cannot be undone. */
export const Confirm = ({ open, onOpenChange, title, children, confirm, onConfirm }: ConfirmProps) => (
  <AlertDialog.Root open={open} onOpenChange={onOpenChange}>
    <AlertDialog.Portal>
      <AlertDialog.Backdrop className="backdrop" />
      <AlertDialog.Popup className="dialog">
        <div className="box">
          <div>
            <AlertDialog.Title render={<h2 />}>{title}</AlertDialog.Title>
            <AlertDialog.Description render={<p />}>{children}</AlertDialog.Description>
          </div>
          <div className="bar">
            <AlertDialog.Close className="btn quiet">Zostań w sesji</AlertDialog.Close>
            <button
              type="button"
              className="btn bad"
              onClick={() => {
                onOpenChange(false);
                onConfirm();
              }}
            >
              {confirm}
            </button>
          </div>
        </div>
      </AlertDialog.Popup>
    </AlertDialog.Portal>
  </AlertDialog.Root>
);
