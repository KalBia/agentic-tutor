// What the page knows about the running session. A pure reducer: a message of the server or an
// action of the student in, the next state out. The connection is in useSession.ts.

import type { Decision, Outcome, Progress, ServerMessage, Source } from "./protocol";

export type Entry =
  | { kind: "tutor"; text: string; sources: Source[]; step?: number }
  | { kind: "question"; id: string; text: string; number?: number; of?: number }
  | { kind: "mine"; text: string | null } // null: "I do not know"
  | { kind: "feedback"; decision: Decision; text: string; question: string }
  | { kind: "gap"; cause: "no_materials" | "step_limit" | "question"; topic: string }
  | { kind: "failed"; question: string };

/** What the student waits for. */
export type Waiting = "materials" | "questions" | "reading" | "plan" | "judging" | "step" | "answer";

export type Ending =
  | "achieved" // sukces
  | "finished" // on request, the materials are ready
  | "stopped" // on request, before the materials are ready
  | "no_materials"
  | "broken" // a technical error before the materials are ready
  | "crashed" // a technical error later
  | "lost" // the connection
  | "missing_files"
  | "missing_goal";

export type Report = { state: "checking" | Outcome; text: string };

export type Session = {
  subject: string;
  goal: string;
  isNew: boolean;
  files: { id: string; name: string }[];
  phase: "materials" | "mode" | "interview" | "learning" | "asking";
  progress: { source: string; status: Progress }[];
  entries: Entry[];
  open: string | null; // the question of the server that waits for the student
  waiting: Waiting | null;
  searching: boolean; // new materials are being looked for during the session
  asked: { id: string; text: string } | null; // the question of the student that waits
  reports: Record<string, Report>; // by the id of the fragment
  requestedEnd: boolean;
  ending: Ending | null;
};

export type Action =
  | { do: "receive"; message: ServerMessage }
  | { do: "choose"; mode: "TUT" | "MUT" }
  | { do: "answer"; text: string | null }
  | { do: "ask"; id: string; text: string }
  | { do: "report"; fragmentId: string }
  | { do: "end" }
  | { do: "disconnect" };

export const newSession = (of: Pick<Session, "subject" | "goal" | "isNew" | "files">): Session => ({
  ...of,
  phase: "materials",
  progress: [],
  entries: [],
  open: null,
  waiting: "materials",
  searching: false,
  asked: null,
  reports: {},
  requestedEnd: false,
  ending: null,
});

export function reduce(s: Session, action: Action): Session {
  if (s.ending) return s;
  switch (action.do) {
    case "receive":
      return receive(s, action.message);
    case "choose":
      return action.mode === "TUT"
        ? { ...s, phase: "interview", open: null, waiting: "questions" }
        : { ...s, phase: "asking", open: null, waiting: null };
    case "answer": {
      const question = s.entries.findLast((entry) => entry.kind === "question");
      const last = question?.kind === "question" && question.number === question.of;
      const waiting = s.phase === "learning" ? "judging" : last ? "plan" : "reading";
      return { ...add(s, { kind: "mine", text: action.text }), open: null, waiting, searching: false };
    }
    case "ask":
      return {
        ...add(s, { kind: "mine", text: action.text }),
        asked: { id: action.id, text: action.text },
        waiting: "answer",
        searching: false,
      };
    case "report":
      return withReport(s, action.fragmentId, { state: "checking", text: "" });
    case "end":
      return { ...s, requestedEnd: true };
    case "disconnect":
      return end(s, s.requestedEnd ? onRequest(s) : "lost");
  }
}

function receive(s: Session, m: ServerMessage): Session {
  switch (m.type) {
    case "source_progress": {
      // Later the student waits for a step or an answer, not for each source.
      if (s.phase !== "materials") return { ...s, searching: s.waiting !== null };
      const known = s.progress.some((x) => x.source === m.source);
      const item = { source: m.source, status: m.status };
      const progress = known
        ? s.progress.map((x) => (x.source === m.source ? item : x))
        : [...s.progress, item];
      return { ...s, progress };
    }
    case "mode_query":
      return { ...s, phase: "mode", open: m.id, waiting: null };
    case "interview_question":
      return asks(s, { kind: "question", id: m.id, text: m.text, number: m.number, of: m.of });
    case "learning_step": {
      const step = s.entries.filter((e) => e.kind === "tutor" && e.step).length + 1;
      const next = add(s, { kind: "tutor", text: m.text, sources: m.sources, step });
      return { ...next, phase: "learning", waiting: "step", searching: false };
    }
    case "control_question":
      return { ...asks(s, { kind: "question", id: m.id, text: m.text }), phase: "learning" };
    case "feedback": {
      const question = s.entries.findLast((entry) => entry.kind === "question")?.text ?? "";
      return { ...add(s, { kind: "feedback", decision: m.decision, text: m.text, question }), waiting: "step" };
    }
    case "answer":
      return answered(s, m.id, { kind: "tutor", text: m.text, sources: m.sources });
    case "question_failed":
      return answered(s, m.id, { kind: "failed", question: s.asked?.text ?? "" });
    case "gap":
      if (m.cause === "goal") return s; // session_closed follows and says it all
      if (m.cause === "question") return answered(s, m.id, { kind: "gap", cause: m.cause, topic: m.topic });
      return { ...add(s, { kind: "gap", cause: m.cause, topic: m.topic }), searching: false };
    case "inconsistency_result":
      return withReport(s, m.fragment_id, { state: m.outcome, text: m.text });
    case "session_closed":
      return end(s, endingOf(s, m.termination, m.error));
    case "error":
      return refused(s, m.reason, m.id);
    default:
      return s;
  }
}

const add = (s: Session, entry: Entry): Session => ({ ...s, entries: [...s.entries, entry] });

const asks = (s: Session, question: Entry & { kind: "question" }): Session => ({
  ...add(s, question),
  open: question.id,
  waiting: null,
  searching: false,
});

function answered(s: Session, id: string | null, entry: Entry): Session {
  if (!s.asked || s.asked.id !== id) return s;
  return { ...add(s, entry), asked: null, waiting: null, searching: false };
}

const withReport = (s: Session, fragmentId: string, report: Report): Session => ({
  ...s,
  reports: { ...s.reports, [fragmentId]: report },
});

/** A message of the page that the server did not accept. */
function refused(s: Session, reason: string, about: string | null): Session {
  if (reason === "unknown_material") return end(s, "missing_files");
  if (reason === "unknown_goal") return end(s, "missing_goal");
  if (!ready(s) && !s.requestedEnd) return end(s, "broken"); // the session was not started
  if (about && s.reports[about]) return withReport(s, about, { state: "failed", text: "" });
  return answered(s, about, { kind: "failed", question: s.asked?.text ?? "" });
}

const ready = (s: Session) => s.phase !== "materials";
const onRequest = (s: Session): Ending => (ready(s) ? "finished" : "stopped");

function endingOf(s: Session, termination: string, error: string | null): Ending {
  if (termination === "sukces") return "achieved";
  if (s.requestedEnd) return onRequest(s); // whatever broke meanwhile, the student got what they asked for
  if (error) return ready(s) ? "crashed" : "broken";
  return termination === "porażka" ? "no_materials" : onRequest(s);
}

function end(s: Session, ending: Ending): Session {
  // A result that will never come must not look as if it were still on its way.
  const reports = Object.fromEntries(
    Object.entries(s.reports).map(([id, report]) => [
      id,
      report.state === "checking" ? { state: "failed" as const, text: "" } : report,
    ]),
  );
  return { ...s, reports, ending, open: null, waiting: null, asked: null, searching: false };
}

/** The tutor does not use this fragment any more. */
export const isGone = (report?: Report) => report?.state === "withdrawn" || report?.state === "refused";
