import { describe, expect, test } from "vitest";
import type { ServerMessage } from "./protocol";
import { newSession, reduce, type Action, type Session } from "./session";

const START = newSession({ subject: "Analiza", goal: "residua", isNew: true, files: [] });
const got = (message: ServerMessage): Action => ({ do: "receive", message });
const run = (actions: Action[], from: Session = START) => actions.reduce(reduce, from);

const progress = (source: string, status: "checking" | "accepted" | "rejected") =>
  got({ type: "source_progress", source, status });
const modeQuery = got({ type: "mode_query", id: "m" });
const interview = (number: number) =>
  got({ type: "interview_question", id: `i${number}`, text: "?", number, of: 2 });
const step = got({ type: "learning_step", text: "Krok", sources: [{ id: "f1", source: "a.md#1" }] });
const control = got({ type: "control_question", id: "c1", text: "Ile?" });
const feedback = got({ type: "feedback", decision: "opanowana", text: "Tak" });
const closed = (termination: "sukces" | "neutralne" | "porażka", error: string | null = null) =>
  got({ type: "session_closed", termination, error });
const learning = [modeQuery, { do: "choose", mode: "TUT" } as Action, step, control];
const asking = [modeQuery, { do: "choose", mode: "MUT" } as Action, { do: "ask", id: "q", text: "Co?" } as Action];

test("each source is on the list once, with its newest state", () => {
  const s = run([progress("a", "checking"), progress("b", "checking"), progress("a", "accepted")]);
  expect(s.progress).toEqual([{ source: "a", status: "accepted" }, { source: "b", status: "checking" }]);
});

test("the learning path: what the student answers and waits for", () => {
  const waits: (string | null)[] = [];
  const answer: Action = { do: "answer", text: "x" };
  const actions = [modeQuery, { do: "choose", mode: "TUT" } as Action, interview(1), answer, interview(2), answer,
    step, control, answer, feedback, step];
  let s = START;
  for (const action of actions) {
    s = reduce(s, action);
    waits.push(s.open ?? s.waiting);
  }
  expect(waits).toEqual(["m", "questions", "i1", "reading", "i2", "plan", "step", "c1", "judging", "step", "step"]);
  expect(s.entries.filter((e) => e.kind === "tutor").map((e) => e.step)).toEqual([1, 2]);
  expect(s.entries.find((e) => e.kind === "feedback")?.question).toBe("Ile?");
});

test("materials found later do not bring the first screen back", () => {
  const s = run([modeQuery, { do: "choose", mode: "TUT" }, progress("a", "checking")]);
  expect([s.phase, s.progress, s.searching]).toEqual(["interview", [], true]);
  expect(run([step], s).searching).toBe(false);
});

test("a gap in the guided mode is shown, and the search for its materials is over", () => {
  const gap = got({ type: "gap", id: null, cause: "no_materials", topic: "szereg" });
  const s = run([modeQuery, { do: "choose", mode: "TUT" }, progress("a", "checking"), gap]);
  expect([s.entries.at(-1), s.searching]).toEqual([{ kind: "gap", cause: "no_materials", topic: "szereg" }, false]);
  expect(run([got({ type: "gap", id: null, cause: "goal", topic: "x" })]).entries).toEqual([]);
});

describe("a question of the student", () => {
  test.each<[string, ServerMessage, string]>([
    ["answer", { type: "answer", id: "q", text: "Bo tak", sources: [] }, "tutor"],
    ["gap", { type: "gap", id: "q", cause: "question", topic: "Co?" }, "gap"],
    ["failure", { type: "question_failed", id: "q" }, "failed"],
    ["refusal", { type: "error", id: "q", reason: "wrong_mode", detail: "" }, "failed"],
  ])("%s lets the student ask again", (_, message, kind) => {
    const s = run([...asking, got(message)]);
    expect([s.waiting, s.asked, s.entries.at(-1)?.kind]).toEqual([null, null, kind]);
  });

  test("an answer to another question changes nothing", () => {
    const s = run(asking);
    expect(run([got({ type: "answer", id: "stare", text: "x", sources: [] })], s)).toBe(s);
  });
});

describe("the end", () => {
  const gap = got({ type: "gap", id: null, cause: "goal", topic: "residua" });
  const stop: Action = { do: "end" };
  test.each<[string, Action[], string]>([
    ["success", [...learning, closed("sukces")], "achieved"],
    ["no materials", [gap, closed("porażka")], "no_materials"],
    ["error while looking for materials", [closed("porażka", "RateLimitError")], "broken"],
    ["error later", [...learning, closed("neutralne", "ValueError")], "crashed"],
    ["request before the materials are ready", [stop, closed("neutralne")], "stopped"],
    ["request before the materials are ready, with an error", [stop, closed("porażka", "x")], "stopped"],
    ["request later", [...learning, stop, closed("neutralne")], "finished"],
    ["success just before the request got there", [...learning, stop, closed("sukces")], "achieved"],
    ["lost connection", [...learning, { do: "disconnect" }], "lost"],
    ["connection closed after a request", [...learning, stop, { do: "disconnect" }], "finished"],
    ["files the server does not have", [got({ type: "error", reason: "unknown_material", detail: "", id: "p" })], "missing_files"],
    ["start the server refuses", [got({ type: "error", reason: "invalid_message", detail: "", id: null })], "broken"],
    ["goal the server does not know", [got({ type: "error", reason: "unknown_goal", detail: "", id: null })], "missing_goal"],
  ])("%s", (_, actions, ending) => expect(run(actions).ending).toBe(ending));

  test("nothing changes afterwards and nothing is left waiting", () => {
    const s = run([...learning, { do: "report", fragmentId: "f1" }, closed("neutralne", "x")]);
    expect([s.open, s.waiting, s.reports.f1.state]).toEqual([null, null, "failed"]);
    expect(run([step, { do: "disconnect" }], s)).toBe(s);
  });
});

test("a report has its own state and does not disturb the conversation", () => {
  const s = run([...learning, { do: "report", fragmentId: "f1" }]);
  expect([s.reports.f1.state, s.open]).toEqual(["checking", "c1"]);
  const done = run([got({ type: "inconsistency_result", fragment_id: "f1", outcome: "withdrawn", text: "Zły znak" })], s);
  expect(done.reports.f1).toEqual({ state: "withdrawn", text: "Zły znak" });
  const refused = run([got({ type: "error", reason: "source_not_shown", detail: "", id: "f1" })], s);
  expect([refused.reports.f1.state, refused.open]).toEqual(["failed", "c1"]);
});
