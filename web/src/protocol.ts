// The web API as the page sees it: src/agentic_tutor/api/app.py and api/protocol.py.

export type Source = { id: string; source: string };
export type Decision = "opanowana" | "pogłębienie" | "powtórzenie";
export type Progress = "checking" | "accepted" | "rejected" | "failed";
export type Outcome = "withdrawn" | "kept" | "refused" | "failed";

export type ClientMessage =
  | { type: "start_session"; subject: string; goal: string; new: boolean; materials: string[] }
  | { type: "choose_mode"; id: string; mode: "TUT" | "MUT" }
  | { type: "answer"; id: string; text: string | null }
  | { type: "question"; id: string; text: string }
  | { type: "report_inconsistency"; fragment_id: string; description: string }
  | { type: "end_session" }
  | { type: "ping" };

export type ServerMessage =
  | { type: "session_started"; session_id: string }
  | { type: "source_progress"; source: string; status: Progress }
  | { type: "mode_query"; id: string }
  | { type: "interview_question"; id: string; text: string; number: number; of: number }
  | { type: "learning_step"; text: string; sources: Source[] }
  | { type: "control_question"; id: string; text: string }
  | { type: "feedback"; decision: Decision; text: string }
  | { type: "answer"; id: string; text: string; sources: Source[] }
  | { type: "question_failed"; id: string }
  | { type: "gap"; topic: string; cause: "goal" | "no_materials" | "step_limit" | "question"; id: string | null }
  | { type: "inconsistency_result"; fragment_id: string; outcome: Outcome; text: string }
  | { type: "session_closed"; termination: "sukces" | "neutralne" | "porażka"; error: string | null }
  | { type: "pong" }
  | { type: "error"; reason: string; detail: string; id: string | null };

export type Goal = { goal: string; last_used: string; achieved: boolean };
export type Subject = { subject: string; goals: Goal[] };
export type Material = {
  source: string;
  type: "kurs" | "zewnętrzny";
  added: string;
  withdrawn: "none" | "some" | "all";
};
export type FileError = "no_name" | "unsupported_type" | "too_large" | "unreadable" | "no_text";
export type FileReport = { name: string; status: "ok" | "error"; id: string | null; code: FileError | null };

// Keep in sync with SUPPORTED_SUFFIXES in src/agentic_tutor/tools/parsers.py (checked by a test).
export const ACCEPTED_EXTENSIONS = [".txt", ".md", ".pdf", ".pptx", ".html", ".htm"];
export const MAX_UPLOAD_MB = 10;
export const MAX_FILES = 100; // of one session, StartSession.materials

async function get<T>(url: string): Promise<T> {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return (await response.json()) as T;
}

export const fetchSubjects = () => get<Subject[]>("/api/subjects");
export const fetchMaterials = (subject: string) =>
  get<Material[]>(`/api/materials?subject=${encodeURIComponent(subject)}`);

/** One file per request, so that a large one does not hold back the others. */
export async function uploadFile(file: File): Promise<FileReport> {
  const body = new FormData();
  body.append("files", file);
  const response = await fetch("/api/materials", { method: "POST", body });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return ((await response.json()) as { files: FileReport[] }).files[0];
}

/** One connection is one session. `onClose` comes once, also when it could not be opened. */
export class Connection {
  private socket: WebSocket;
  private closed = false;

  constructor(start: ClientMessage, onMessage: (message: ServerMessage) => void, onClose: () => void) {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    this.socket = new WebSocket(`${scheme}://${location.host}/api/ws/session`);
    this.socket.onopen = () => this.send(start);
    this.socket.onmessage = (event: MessageEvent<string>) => {
      if (!this.closed) onMessage(JSON.parse(event.data) as ServerMessage);
    };
    this.socket.onclose = () => {
      if (!this.closed) onClose();
      this.closed = true;
    };
  }

  send(message: ClientMessage): void {
    if (this.socket.readyState === WebSocket.OPEN) this.socket.send(JSON.stringify(message));
  }

  /** The server ends the session of a closed connection by itself. */
  close(): void {
    this.closed = true;
    this.socket.close();
  }
}
