import { useCallback, useEffect, useRef, useState } from "react";
import { Connection, type ClientMessage } from "./protocol";
import { newSession, reduce, type Action, type Session } from "./session";

const END_TIMEOUT = 5000; // ms; the server answers at once, unless it is gone

export type SessionControls = ReturnType<typeof useSession>;

export function useSession() {
  const [session, setSession] = useState<Session | null>(null);
  const connection = useRef<Connection | null>(null);
  const questions = useRef(0);

  const act = useCallback((action: Action, message?: ClientMessage) => {
    if (message) connection.current?.send(message);
    setSession((s) => s && reduce(s, action));
  }, []);

  const drop = useCallback(() => {
    connection.current?.close();
    connection.current = null;
    setSession(null);
  }, []);

  const start = useCallback(
    (request: Pick<Session, "subject" | "goal" | "isNew" | "files">) => {
      connection.current?.close();
      setSession(newSession(request));
      const { subject, goal, isNew, files } = request;
      connection.current = new Connection(
        { type: "start_session", subject, goal, new: isNew, materials: files.map((file) => file.id) },
        (message) => act({ do: "receive", message }),
        () => act({ do: "disconnect" }),
      );
    },
    [act],
  );

  const ended = session?.ending != null;
  useEffect(() => {
    if (ended) connection.current?.close();
  }, [ended]);

  const requestedEnd = session?.requestedEnd ?? false;
  useEffect(() => {
    if (!requestedEnd || ended) return;
    const timer = setTimeout(() => act({ do: "disconnect" }), END_TIMEOUT);
    return () => clearTimeout(timer);
  }, [requestedEnd, ended, act]);

  const open = session?.open ?? null;
  return {
    session,
    start,
    drop,
    choose: (mode: "TUT" | "MUT") => {
      if (open) act({ do: "choose", mode }, { type: "choose_mode", id: open, mode });
    },
    answer: (text: string | null) => {
      if (open) act({ do: "answer", text }, { type: "answer", id: open, text });
    },
    ask: (text: string) => {
      const id = `pytanie-${++questions.current}`;
      act({ do: "ask", id, text }, { type: "question", id, text });
    },
    report: (fragmentId: string, description: string) =>
      act({ do: "report", fragmentId }, { type: "report_inconsistency", fragment_id: fragmentId, description }),
    end: () => act({ do: "end" }, { type: "end_session" }),
  };
}
