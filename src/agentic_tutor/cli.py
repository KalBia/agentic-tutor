"""Command-line AgentStudenta (role STUDENT).

    agentic-tutor run --subject "Analiza zespolona"            # new session
    agentic-tutor run --subject "Analiza zespolona" --continue # continued session
    agentic-tutor graph                                        # Mermaid diagram of the session graph
    agentic-tutor kb --subject "Analiza zespolona"             # BWB + verdict registry

During a session, at any prompt:
    /koniec                       ZakończenieSesji (neutral end)
    /zglos <fragment_id> <opis>   ZgłoszenieNiespójności to the Reviewer
"""

from __future__ import annotations

import argparse
import time
import uuid
from pathlib import Path

from langgraph.types import Command

from agentic_tutor.acl import (
    ACLMessage,
    GaiaProtocol,
    InteractionProtocol,
    Performative,
    new_conversation_id,
)
from agentic_tutor.config import Settings
from agentic_tutor.graph.session import build_session_graph
from agentic_tutor.graph.state import StudentPrompt, StudentReply
from agentic_tutor.runtime import SessionAgents, build_session_agents
from agentic_tutor.storage.knowledge_base import open_knowledge_base
from agentic_tutor.tools.documents import MaterialError, load_course_materials


def render(msg: ACLMessage) -> str:
    c = msg.content
    g = msg.gaia_protocol
    if g is GaiaProtocol.KROK_NAUKI:
        return f"\n📘 Krok nauki:\n{c['step']}\n   Źródła: {', '.join(c['sources'])}"
    if g is GaiaProtocol.KONTROLA_ZROZUMIENIA and "feedback" in c:
        return f"\n💬 {c['feedback']}  [{c['decision']}]"
    if g is GaiaProtocol.ODPOWIEDZ:
        return f"\n💡 {c['answer']}\n   Źródła: {', '.join(c['sources'])}"
    if g is GaiaProtocol.KOMUNIKAT_LUKI:
        return f"\n⚠️  Luka: „{c['topic']}” — {c['reason']}"
    if g is GaiaProtocol.ZAMKNIECIE_SESJI:
        return f"\n■ {c['message']}"
    return f"\n[{msg.summary()}] {c}"


def render_query(prompt: StudentPrompt) -> str:
    q = prompt.query
    if prompt.expects == "materials":
        return "\nBadacz: opisz cel nauki."
    if prompt.expects == "mode":
        return "\nNadzorca: wybierz tryb — TUT (nauka z tutorem) albo MUT (tryb pytań)."
    if prompt.expects == "question":
        return "\nTryb pytań: zadaj pytanie (albo /koniec)."
    if q and q.gaia_protocol is GaiaProtocol.WYWIAD_DIAGNOSTYCZNY:
        return f"\n🩺 Pytanie diagnostyczne {q.content['number']}/{q.content['of']}: {q.content['question']}"
    if q and q.gaia_protocol is GaiaProtocol.KONTROLA_ZROZUMIENIA:
        return f"\n❓ Pytanie kontrolne: {q.content['question']}"
    return ""


def report_inconsistency(agents: SessionAgents, line: str) -> None:
    """ZgłoszenieNiespójności / WynikPonownejWeryfikacji — a separate conversation
    with the per-subject Reviewer, independent of the session graph."""
    parts = line.split(maxsplit=2)
    if len(parts) < 3:
        print("Użycie: /zglos <fragment_id> <opis niespójności>")
        return
    msg = ACLMessage(
        performative=Performative.REQUEST,
        sender=agents.student_name,
        receiver=agents.reviewer.name,
        protocol=InteractionProtocol.FIPA_REQUEST,
        gaia_protocol=GaiaProtocol.ZGLOSZENIE_NIESPOJNOSCI,
        conversation_id=new_conversation_id(agents.session_id, "niespojnosc"),
        content={"fragment_id": parts[1], "description": parts[2]},
    )
    reply = agents.reviewer.handle_inconsistency(msg)
    if reply.performative is Performative.REFUSE:
        print(f"Recenzent odmówił: {reply.content['reason']}")
    else:
        print(f"Recenzent: fragment {reply.content['outcome']} — {reply.content['justification']}")


def read_line(agents: SessionAgents, label: str) -> str | None:
    """Read input; handle async student actions. Returns None for /koniec."""
    while True:
        line = input(f"{label}> ").strip()
        if line == "/koniec":
            return None
        if line.startswith("/zglos"):
            report_inconsistency(agents, line)
            continue
        return line


def collect_reply(agents: SessionAgents, prompt: StudentPrompt) -> StudentReply:
    if prompt.expects == "materials":
        goal = read_line(agents, "cel")
        if goal is None:
            return StudentReply(kind="end")
        while True:
            paths = read_line(agents, "pliki lub katalogi (oddzielone przecinkami, Enter = brak)")
            if paths is None:
                return StudentReply(kind="end")
            files = [Path(p.strip()).expanduser() for p in paths.split(",") if p.strip()]
            try:
                materials = load_course_materials(files)
            except MaterialError as exc:
                print(f"Nie można wczytać materiałów: {exc}. Spróbuj ponownie.")
                continue
            print(f"Wczytano {len(materials)} fragmentów materiałów kursu.")
            return StudentReply(goal=goal, materials=materials)
    text = read_line(agents, prompt.expects)
    return StudentReply(kind="end") if text is None else StudentReply(text=text)


def run_session(subject: str, *, new: bool, trace: bool, debug: bool, settings: Settings) -> None:
    session_id = f"s{uuid.uuid4().hex[:6]}"
    agents = build_session_agents(session_id, subject, settings=settings)
    graph = build_session_graph(agents)
    config = {"configurable": {"thread_id": session_id}, "recursion_limit": 500}

    print(f"Sesja {session_id} — przedmiot: {subject} ({'nowa' if new else 'kontynuowana'})")
    printed = 0
    graph_input: dict | Command = {"session_id": session_id, "subject": subject, "is_new": new}
    while True:
        run_graph(graph, graph_input, config, debug=debug)
        snapshot = graph.get_state(config)
        if trace:
            transcript = snapshot.values.get("transcript", [])
            for msg in transcript[printed:]:
                print(f"  · {msg.summary()}")
            printed = len(transcript)
        if not snapshot.interrupts:
            break
        prompt = StudentPrompt.model_validate(snapshot.interrupts[0].value)
        for msg in prompt.messages:
            print(render(msg))
        print(render_query(prompt))
        reply = collect_reply(agents, prompt)
        graph_input = Command(resume=reply.model_dump(mode="json"))

    for msg in snapshot.values.get("outbox", []):
        print(render(msg))
    if debug:
        steps = list(graph.get_state_history(config))
        print(f"\n[LANGGRAPH] {len(steps)} checkpoints in thread {session_id}")


def run_graph(graph, graph_input, config, *, debug: bool) -> None:
    """Run until the next interrupt or the end. With ``debug``, print every node
    LangGraph completes, the state keys it updated and its wall time (as in the demos)."""
    last = time.perf_counter()
    for event in graph.stream(graph_input, config, stream_mode="updates"):
        if not debug:
            continue
        now = time.perf_counter()
        for node, update in event.items():
            if node == "__interrupt__":
                print(f"[LANGGRAPH] interrupt → waiting for the student ({now - last:.1f}s)")
            else:
                keys = list(update.keys()) if isinstance(update, dict) else []
                print(f"[LANGGRAPH] completed: {node:<26} {now - last:6.1f}s  updated: {keys}")
        last = now


def show_kb(subject: str, settings: Settings) -> None:
    kb = open_knowledge_base(settings.data_dir, subject)
    print(f"BWB „{subject}”: {kb.count(subject)} fragmentów")
    for f in kb.fragments(subject, only_accepted=False):
        print(f"  {f.id}  [{f.status.value}] {f.source}  tematy={f.topics}")
    print("Rejestr werdyktów:")
    for v in kb.verdict_history(subject):
        print(f"  {v['created_at']}  {v['material_key']}: {v['verdict']} — {v['justification']}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="agentic-tutor", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="start a learning session")
    run.add_argument("--subject", default="Analiza zespolona")
    run.add_argument("--continue", dest="cont", action="store_true", help="continued session")
    run.add_argument("--trace", action="store_true", help="print the ACL message transcript")
    run.add_argument("--debug", action="store_true", help="print LangGraph node updates with timings")
    sub.add_parser("graph", help="print the session graph as Mermaid")
    kb = sub.add_parser("kb", help="inspect the knowledge base of a subject")
    kb.add_argument("--subject", default="Analiza zespolona")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    if args.command == "run":
        run_session(args.subject, new=not args.cont, trace=args.trace, debug=args.debug, settings=settings)
    elif args.command == "graph":
        from agentic_tutor.storage.knowledge_base import KnowledgeBase

        agents = build_session_agents("demo", "demo", settings=settings, kb=KnowledgeBase(":memory:"))
        print(build_session_graph(agents).get_graph().draw_mermaid())
    elif args.command == "kb":
        show_kb(args.subject, settings)


if __name__ == "__main__":
    main()
