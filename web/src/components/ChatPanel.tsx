import { useEffect, useRef, useState } from "react";
import {
  SessionSocket,
  type ConnectionState,
  type ServerMessage,
} from "../protocol";

type Entry = {
  id: number;
  kind: "student" | "system" | "error";
  text: string;
  status?: "pending" | "acked" | "failed";
};

type Props = {
  socket: SessionSocket;
  /** Names of the files uploaded in this panel; sent with `start_session`. */
  materials: string[];
};

/** Errors the server sends in reply to a `message` frame (one reply per frame, in order). */
const MESSAGE_ERRORS = new Set(["invalid_message", "session_not_started"]);

const CONNECTION_LABEL: Record<ConnectionState, string> = {
  idle: "Not connected",
  connecting: "Connecting…",
  open: "Connected",
  closed: "Disconnected",
};

const append =
  (entry: Omit<Entry, "id">, id: number) =>
  (previous: Entry[]): Entry[] => [...previous, { ...entry, id }];

/** Applies `change` to the oldest student message that has not been answered yet. */
const updateFirstPending =
  (change: (entry: Entry) => Entry) =>
  (previous: Entry[]): Entry[] => {
    const index = previous.findIndex((entry) => entry.status === "pending");
    if (index === -1) return previous;
    const next = [...previous];
    next[index] = change(next[index]);
    return next;
  };

export default function ChatPanel({ socket, materials }: Props) {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [connection, setConnection] = useState<ConnectionState>(socket.state);
  const [text, setText] = useState("");
  const nextId = useRef(0);
  const list = useRef<HTMLUListElement>(null);

  useEffect(
    () =>
      socket.subscribe(() => {
        setConnection(socket.state);
        // no reply can come over a closed connection
        if (socket.state === "closed")
          setEntries((previous) =>
            previous.map((entry) =>
              entry.status === "pending" ? { ...entry, status: "failed" } : entry,
            ),
          );
      }),
    [socket],
  );

  useEffect(
    () =>
      socket.subscribeMessages((message: ServerMessage) => {
        // the server answers messages in order: the oldest pending one is the one confirmed
        const oldest = (status: "acked" | "failed") =>
          updateFirstPending((e) => ({ ...e, status }));
        if (message.type === "system") {
          const text = `Session ${message.payload.session_id} started`;
          setEntries(append({ kind: "system", text }, nextId.current++));
        } else if (message.type === "ack") {
          setEntries(oldest("acked"));
        } else if (message.type === "error") {
          // other errors (e.g. session_already_started) answer no student message
          if (MESSAGE_ERRORS.has(message.payload.reason))
            setEntries(oldest("failed"));
          const text = `${message.payload.reason}: ${message.payload.detail}`;
          setEntries(append({ kind: "error", text }, nextId.current++));
        }
        // a pong only answers a ping: nothing to show
      }),
    [socket],
  );

  useEffect(() => {
    list.current?.scrollTo({ top: list.current.scrollHeight });
  }, [entries]);

  useEffect(() => () => socket.close(), [socket]);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    const message = text.trim();
    if (!message) return;
    setText("");
    setEntries(
      append(
        { kind: "student", text: message, status: "pending" },
        nextId.current++,
      ),
    );
    try {
      // once per connection, also when several messages are sent before it opens
      await socket.startSession({ goal: null, materials });
      await socket.send({ type: "message", payload: { text: message } });
    } catch (error) {
      setEntries(
        updateFirstPending((entry) => ({ ...entry, status: "failed" })),
      );
      const reason = error instanceof Error ? error.message : String(error);
      setEntries(append({ kind: "error", text: reason }, nextId.current++));
    }
  };

  return (
    <section className="panel" aria-labelledby="chat-title">
      <div className="panel-header">
        <h2 id="chat-title">Tutor session</h2>
        <span
          className={`connection ${connection}`}
          data-testid="connection-state"
        >
          <span className="dot" aria-hidden="true" />
          {CONNECTION_LABEL[connection]}
        </span>
      </div>

      {connection === "idle" && (
        <p className="muted hint">
          Send a message to start a session. The tutor itself answers in a later
          sprint.
        </p>
      )}
      {connection === "closed" && (
        <p className="notice error" role="alert">
          Disconnected from the server. Your next message starts a new session.
        </p>
      )}

      <ul className="messages" ref={list} aria-live="polite">
        {entries.map((entry) => (
          <li
            key={entry.id}
            className={`message ${entry.kind} ${entry.status ?? ""}`}
          >
            {entry.text}
            {entry.status === "pending" && (
              <span className="muted"> — sending…</span>
            )}
            {entry.status === "acked" && (
              <span className="muted"> — received</span>
            )}
            {entry.status === "failed" && (
              <span className="muted"> — not received</span>
            )}
          </li>
        ))}
      </ul>

      <form className="composer" onSubmit={(event) => void submit(event)}>
        <input
          type="text"
          value={text}
          onChange={(event) => setText(event.target.value)}
          placeholder="Write a message to the tutor…"
          aria-label="Message to the tutor"
          autoComplete="off"
        />
        <button type="submit" disabled={text.trim().length === 0}>
          Send
        </button>
      </form>
    </section>
  );
}
