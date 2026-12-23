// The conversation as a Markdown file: it cannot be opened again after the session.

import { DECISION, GAP } from "./wording";
import { toMarkdown } from "./markdown";
import { words } from "./search";
import { isGone, type Entry, type Session } from "./session";
import { readSource, sourceLabels } from "./text";

export function notes(session: Session): string {
  const asking = session.phase === "asking";
  const parts = session.entries.map((entry) => note(entry, session, asking));
  return [`# ${session.goal}`, session.subject, ...parts].join("\n\n") + "\n";
}

function note(entry: Entry, { reports }: Session, asking: boolean): string {
  switch (entry.kind) {
    case "tutor": {
      const names = sourceLabels(entry.sources.map(({ source }) => source));
      const cited = entry.sources.map(({ id, source }, n) => {
        const { url } = readSource(source);
        // Angle brackets: an address may have parentheses or spaces.
        return `- ${url ? `[${names[n]}](<${url}>)` : names[n]}${isGone(reports[id]) ? " (wycofane)" : ""}`;
      });
      return [
        entry.step && `## Krok ${entry.step}`,
        toMarkdown(entry.text),
        cited.length && `Źródła:\n\n${[...new Set(cited)].join("\n")}`,
      ]
        .filter(Boolean)
        .join("\n\n");
    }
    case "question":
      return `**Pytanie:** ${toMarkdown(entry.text)}`;
    case "mine":
      return `**${asking ? "Moje pytanie" : "Moja odpowiedź"}:** ${entry.text ?? "Nie wiem"}`;
    case "feedback":
      return `**${DECISION[entry.decision].title}.** ${toMarkdown(entry.text)}`;
    case "gap":
      return `**${GAP[entry.cause](entry.topic).title}**`;
    case "failed":
      return "**Nie udało się przygotować odpowiedzi.**";
  }
}

export const notesName = (goal: string) => `notatki-${words(goal).join("-").slice(0, 50) || "sesja"}.md`;

export function saveNotes(session: Session): void {
  const url = URL.createObjectURL(new Blob([notes(session)], { type: "text/markdown" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = notesName(session.goal);
  link.click();
  URL.revokeObjectURL(url);
}
