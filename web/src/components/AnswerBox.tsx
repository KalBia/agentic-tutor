import { ArrowUp, Sigma } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode, type SubmitEvent } from "react";
import { touch } from "../text";

const SYMBOLS = [..."∫∮∑∂√π∞²³ⁿ", "⁻¹", ..."₀₁₂ₙ₋≤≥≠±→∈αλφω"];

type Props = {
  text: string;
  setText: (text: string) => void;
  label: string;
  placeholder: string;
  disabled: boolean; // the student may already write, but not send
  onSend: (text: string) => void;
  onDontKnow?: () => void;
  hidden?: ReactNode; // the question that is out of sight, and the way back to it
};

export function AnswerBox({ text, setText, label, placeholder, disabled, onSend, onDontKnow, hidden }: Props) {
  const [symbols, setSymbols] = useState(false);
  const field = useRef<HTMLTextAreaElement>(null);
  const empty = !text.trim();

  // On a phone the keyboard would cover the question. Not by role: a toast is a dialog too.
  useEffect(() => {
    if (!touch && !document.querySelector(".dialog, .pop"))
      field.current?.focus({ preventScroll: true });
  }, [disabled]);

  function submit(event: SubmitEvent) {
    event.preventDefault();
    if (empty || disabled) return;
    onSend(text.trim());
    setText("");
  }

  function insert(symbol: string) {
    const at = field.current!;
    at.setRangeText(symbol, at.selectionStart, at.selectionEnd, "end");
    setText(at.value);
    if (!touch) at.focus();
  }

  return (
    <div className="say">
      <form onSubmit={submit}>
        {hidden}
        <label className="sr" htmlFor="answer">
          {label}
        </label>
        {symbols && (
          <div className="sym" role="group" aria-label="Symbole matematyczne">
            {SYMBOLS.map((symbol) => (
              <button
                key={symbol}
                type="button"
                onMouseDown={(event) => event.preventDefault()} // the cursor stays in the field
                onClick={() => insert(symbol)}
              >
                {symbol}
              </button>
            ))}
          </div>
        )}
        <textarea
          id="answer"
          ref={field}
          rows={1}
          maxLength={20_000}
          value={text}
          placeholder={placeholder}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== "Enter" || event.shiftKey || touch || event.nativeEvent.isComposing) return;
            event.preventDefault();
            event.currentTarget.form?.requestSubmit();
          }}
        />
        <div className="bar">
          <button
            type="button"
            className="icon"
            aria-pressed={symbols}
            aria-label="Symbole matematyczne"
            title="Symbole matematyczne"
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => setSymbols(!symbols)}
          >
            <Sigma size={19} />
          </button>
          <span className="right">
            {onDontKnow && empty && !disabled && (
              <button type="button" className="btn quiet" onClick={onDontKnow}>
                Nie wiem
              </button>
            )}
            <button className="send" aria-label="Wyślij" disabled={disabled || empty}>
              <ArrowUp size={20} />
            </button>
          </span>
        </div>
      </form>
      <p className={`hint ${disabled && !empty ? "later" : ""}`}>
        {disabled && !empty ? "Wyślesz, gdy tutor skończy" : "Enter wysyła, Shift + Enter zaczyna nową linię"}
      </p>
    </div>
  );
}
