// Texts of the conversation that are used on the screen and in the notes.

import type { Decision } from "./protocol";
import type { Entry, Session, Waiting } from "./session";

export const DECISION: Record<Decision, { title: string; look: string }> = {
  opanowana: { title: "Opanowane", look: "ok" },
  pogłębienie: { title: "Dobrze, ale można dokładniej", look: "more2" },
  powtórzenie: { title: "Jeszcze nie", look: "warn" },
};

type Cause = (Entry & { kind: "gap" })["cause"];
export const GAP: Record<Cause, (topic: string) => { title: string; text: string }> = {
  no_materials: (topic) => ({
    title: `Pomijamy temat: ${topic}`,
    text: "Nie znaleźliśmy do niego sprawdzonych materiałów. Uczymy się dalej.",
  }),
  step_limit: (topic) => ({
    title: `Zostawiamy na później: ${topic}`,
    text: "Po kilku próbach nadal sprawia trudność. Możesz do niego wrócić w kolejnej sesji.",
  }),
  question: () => ({
    title: "Nie ma tego w sprawdzonych materiałach",
    text: "Szukaliśmy też nowych źródeł. Zapytaj inaczej albo dodaj własne materiały razem z nowym celem.",
  }),
};

const WAITING: Record<Waiting, string> = {
  materials: "Sprawdzamy materiały",
  questions: "Tutor przygotowuje pytania",
  reading: "Tutor czyta odpowiedź",
  plan: "Tutor układa plan nauki",
  judging: "Tutor ocenia odpowiedź",
  step: "Tutor przygotowuje kolejny krok",
  answer: "Szukam odpowiedzi w materiałach",
};

export const waitingText = (s: Session): string => {
  const last = s.entries.at(-1);
  if (s.waiting === "step" && last?.kind === "tutor") return "Tutor przygotowuje pytanie";
  return s.waiting ? WAITING[s.waiting] : "";
};
