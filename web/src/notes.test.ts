import { expect, test, vi } from "vitest";
import { newSession, type Session } from "./session";

vi.stubGlobal("matchMedia", () => ({ matches: true }));
const { notes, notesName } = await import("./notes");

const session = (change: Partial<Session>): Session => ({
  ...newSession({ subject: "Analiza", goal: "Liczyć całki", isNew: true, files: [] }),
  ...change,
});

test("the notes have the formulas, the answers and the sources, also withdrawn ones", () => {
  const text = notes(
    session({
      phase: "learning",
      entries: [
        {
          kind: "tutor",
          step: 1,
          text: "Residuum to \\(a_{-1}\\).",
          sources: [
            { id: "f1", source: "wykład.md#1" },
            { id: "f2", source: "https://x.pl/wiki/Residuum_(analiza)" },
          ],
        },
        { kind: "question", id: "q", text: "Ile?" },
        { kind: "mine", text: null },
        { kind: "feedback", decision: "powtórzenie", text: "Policz jeszcze raz.", question: "Ile?" },
        { kind: "gap", cause: "no_materials", topic: "szereg Laurenta" },
      ],
      reports: { f1: { state: "withdrawn", text: "" } },
    }),
  );
  expect(text).toBe(`# Liczyć całki

Analiza

## Krok 1

Residuum to $a_{-1}$.

Źródła:

- wykład.md, część 1 (wycofane)
- [x.pl](<https://x.pl/wiki/Residuum_(analiza)>)

**Pytanie:** Ile?

**Moja odpowiedź:** Nie wiem

**Jeszcze nie.** Policz jeszcze raz.

**Pomijamy temat: szereg Laurenta**
`);
});

test("the file is named after the goal", () => {
  expect(notesName("Liczyć całki: ∮ f(z) dz")).toBe("notatki-liczyc-calki-f-z-dz.md");
  expect(notesName("∮")).toBe("notatki-sesja.md");
});
