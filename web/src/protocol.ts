// Shared protocol types of the web API and a small WebSocket client for the session.

// ---------------------------------------------------------------------------
// REST: POST /api/materials
// ---------------------------------------------------------------------------

export type FileReport = {
  name: string;
  status: "ok" | "error";
  chunk_count: number;
  error: string | null;
};

/** 200: a report per file. 400: the request itself was rejected (e.g. too many files). */
export type UploadReport = { files: FileReport[] } | { detail: string };

// Keep in sync with SUPPORTED_SUFFIXES in src/agentic_tutor/tools/parsers.py (checked by a test).
export const ACCEPTED_EXTENSIONS = [".txt", ".md", ".pdf", ".pptx", ".html", ".htm"];
export const MAX_UPLOAD_MB = 10;

export async function uploadMaterials(files: File[]): Promise<UploadReport> {
  const body = new FormData();
  for (const file of files) body.append("files", file);
  const response = await fetch("/api/materials", { method: "POST", body });
  return (await response.json()) as UploadReport;
}

// ---------------------------------------------------------------------------
// WebSocket: /api/ws/session — mirrors src/agentic_tutor/api/messages.py
// ---------------------------------------------------------------------------

export type StartSessionPayload = { goal: string | null; materials: string[] };

export type ClientMessage =
  | { type: "start_session"; payload: StartSessionPayload }
  | { type: "message"; payload: { text: string } }
  | { type: "ping"; payload: Record<string, never> };

export type ServerMessage =
  | {
      type: "system";
      payload: { event: "session_started"; session_id: string };
    }
  | { type: "ack"; payload: { seq: number; echo: string } }
  | { type: "pong"; payload: Record<string, unknown> }
  | { type: "error"; payload: { reason: string; detail: string } };

export type ConnectionState = "idle" | "connecting" | "open" | "closed";

function parseServerMessage(data: unknown): ServerMessage | null {
  if (typeof data !== "object" || data === null || !("type" in data))
    return null;
  const type = (data as { type: unknown }).type;
  if (
    type !== "system" &&
    type !== "ack" &&
    type !== "pong" &&
    type !== "error"
  )
    return null;
  return data as ServerMessage;
}

/**
 * One connection to `/api/ws/session`, opened lazily on the first `send()`.
 * After a disconnect the next `send()` opens a new connection (and so a new session).
 * The server answers every frame with exactly one reply, in the order received.
 */
export class SessionSocket {
  state: ConnectionState = "idle";
  private listeners = new Set<() => void>();
  private messageListeners = new Set<(message: ServerMessage) => void>();
  private socket: WebSocket | null = null;
  private opening: Promise<void> | null = null;
  private sessionStart: Promise<void> | null = null;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  /** Registers a handler for server messages; the returned function removes it. */
  subscribeMessages(listener: (message: ServerMessage) => void): () => void {
    this.messageListeners.add(listener);
    return () => this.messageListeners.delete(listener);
  }

  get connected(): boolean {
    return this.socket?.readyState === WebSocket.OPEN;
  }

  async send(message: ClientMessage): Promise<void> {
    if (!this.connected) await this.open();
    this.socket?.send(JSON.stringify(message));
  }

  /**
   * Sends `start_session` once per connection: messages sent before the socket
   * is open wait for that one start instead of starting the session again.
   */
  startSession(payload: StartSessionPayload): Promise<void> {
    this.sessionStart ??= this.send({ type: "start_session", payload }).catch(
      (error: unknown) => {
        this.sessionStart = null; // a failed start may be retried
        throw error;
      },
    );
    return this.sessionStart;
  }

  close(): void {
    this.socket?.close();
  }

  private setState(state: ConnectionState): void {
    this.state = state;
    this.listeners.forEach((listener) => listener());
  }

  private open(): Promise<void> {
    if (this.connected) return Promise.resolve();
    this.opening ??= new Promise<void>((resolve, reject) => {
      const scheme = location.protocol === "https:" ? "wss" : "ws";
      const url = `${scheme}://${location.host}/api/ws/session`;
      const socket = new WebSocket(url);
      this.socket = socket;
      this.setState("connecting");
      socket.onopen = () => {
        this.opening = null;
        this.setState("open");
        resolve();
      };
      socket.onmessage = (event: MessageEvent<string>) => {
        const message = parseServerMessage(JSON.parse(event.data));
        if (message)
          this.messageListeners.forEach((listener) => listener(message));
      };
      socket.onclose = () => {
        this.opening = null;
        this.sessionStart = null; // the next connection is a new session
        this.setState("closed");
        reject(new Error("The server closed the connection."));
      };
    });
    return this.opening;
  }
}
