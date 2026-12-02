"""The session graph: one LangGraph run = one learning session.

Nodes are named ``<agent>_<activity>`` after the BPMN pools (section 10):

    START → supervisor_start ─┬─(new)──→ researcher_materials → researcher_initial_cycle ─┐
                              └─(continued)──────────────────────────────────────────────┤
                                                                                        ▼
       supervisor_close ◄──(failure: KomunikatLuki)────────────────────── supervisor_choose_mode
           ▲                                                         TUT │            │ MUT
           │                                         diagnostician_prepare            mentor ⟲
           │                                         diagnostician_interview ⟲
           │                                         diagnostician_gaps
           ├──(ZgłoszenieOpanowaniaZakresu)───────── teacher_next ⇄ teacher_check
           └──(ZakończenieSesji, from any node that talks to the student)

Interaction with the human goes through ``interrupt()``: the payload is a
:class:`StudentPrompt`, the resume value a :class:`StudentReply`. Every
interrupting node interrupts *once, at its top*, so a resume never repeats an
LLM call. ZakończenieSesji (``StudentReply(kind="end")``) can be answered to
any prompt; it routes to ``supervisor_close`` — the single closing sequence
that makes the session end exactly once.

The inconsistency report (ZgłoszenieNiespójności) is not part of this graph:
it is a separate conversation with the per-subject Reviewer, handled by
AgentStudenta (see ``cli.py``).
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from agentic_tutor.acl import (
    ACLMessage,
    GaiaProtocol,
    InteractionProtocol,
    Performative,
    new_conversation_id,
)
from agentic_tutor.agents.common import request_supplement
from agentic_tutor.agents.supervisor import SessionState
from agentic_tutor.graph.state import SessionGraphState, StudentPrompt, StudentReply
from agentic_tutor.ontology import (
    Fragment,
    GapState,
    InterviewItem,
    Mode,
    StepDecision,
    SupplementRequest,
    Termination,
)
from agentic_tutor.runtime import SessionAgents

# Paired Gaia protocols whose reply has its own name (e.g. ProśbaOMateriały / PrzekazanieCeluiMateriałów).
REPLY_PROTOCOL = {GaiaProtocol.PROSBA_O_MATERIALY: GaiaProtocol.PRZEKAZANIE_CELU_I_MATERIALOW}


def checkpoint_serializer() -> JsonPlusSerializer:
    """Serializer that explicitly allows the domain types kept in the graph state."""
    from agentic_tutor import acl, ontology
    from agentic_tutor.agents import supervisor

    allowed = [
        (module.__name__, name)
        for module in (acl, ontology, supervisor)
        for name, obj in vars(module).items()
        if isinstance(obj, type) and obj.__module__ == module.__name__
    ]
    return JsonPlusSerializer(allowed_msgpack_modules=allowed)


def default_checkpointer() -> InMemorySaver:
    """In-memory checkpoints. For a restartable Supervisor (§9.1) swap in a
    persistent saver, e.g. ``langgraph-checkpoint-sqlite``'s ``SqliteSaver``."""
    return InMemorySaver(serde=checkpoint_serializer())


class Out:
    """Collects messages produced by a node into a state update."""

    def __init__(self, state: SessionGraphState):
        self.outbox: list[ACLMessage] = list(state.get("outbox", []))
        self.transcript: list[ACLMessage] = []

    def log(self, *msgs: ACLMessage) -> None:
        self.transcript.extend(msgs)

    def to_student(self, *msgs: ACLMessage) -> None:
        self.log(*msgs)
        self.outbox.extend(msgs)

    def update(self, **kwargs: Any) -> dict[str, Any]:
        return {"outbox": self.outbox, "transcript": self.transcript, **kwargs}


def build_session_graph(agents: SessionAgents, checkpointer: BaseCheckpointSaver | None = None):
    sup, res, diag, tut = agents.supervisor, agents.researcher, agents.diagnostician, agents.tutor
    student = agents.student_name
    settings = agents.settings

    # ------------------------------------------------------------------ helpers

    def ask_student(
        out: Out,
        expects: str,
        query: ACLMessage | None = None,
        *,
        initiated: GaiaProtocol | None = None,
        receiver: str | None = None,
    ) -> tuple[StudentReply, ACLMessage | None]:
        """Interrupt and wait for AgentStudenta. Returns the reply and its ACL form
        (``None`` when the student ended the session)."""
        prompt = StudentPrompt(messages=out.outbox, query=query, expects=expects)
        reply = StudentReply.model_validate(interrupt(prompt.model_dump(mode="json")))
        out.outbox = []  # delivered with the prompt
        if query is not None:
            out.log(query)
        if reply.kind == "end":
            return reply, None
        content = {"text": reply.text}
        if reply.goal is not None:
            content["goal"] = reply.goal
        if reply.materials:
            content["materials"] = [m.source for m in reply.materials]
        if query is not None:
            acl = query.reply(Performative.INFORM, content, gaia_protocol=REPLY_PROTOCOL.get(query.gaia_protocol))
            acl.sender = student
        else:  # the student initiates (Pytanie)
            acl = ACLMessage(
                performative=Performative.QUERY_REF,
                sender=student,
                receiver=receiver or "",
                protocol=InteractionProtocol.FIPA_QUERY,
                gaia_protocol=initiated or GaiaProtocol.PYTANIE,
                conversation_id=new_conversation_id(agents.session_id, "pytanie"),
                content=content,
            )
        out.log(acl)
        return reply, acl

    def end_by_student(state: SessionGraphState, out: Out) -> Command:
        """ZakończenieSesji: FIPA cancel of the StartSesji request."""
        session: SessionState = state["session"]
        out.log(
            ACLMessage(
                performative=Performative.CANCEL,
                sender=student,
                receiver=sup.name,
                protocol=InteractionProtocol.FIPA_REQUEST,
                gaia_protocol=GaiaProtocol.ZAKONCZENIE_SESJI,
                conversation_id=session.start_conversation,
            )
        )
        return Command(
            goto="supervisor_close", update=out.update(pending_termination=Termination.NEUTRAL)
        )

    def gap_message(gap_topic: str, reply_to: ACLMessage | None, reason: str, mut: bool = False) -> ACLMessage:
        """KomunikatLuki from the Tutor (NAUCZYCIEL / MENTOR); the session goes on."""
        content = {"topic": gap_topic, "reason": reason}
        if reply_to is not None:  # MUT: failure in reply to the question
            msg = reply_to.reply(
                Performative.FAILURE if mut else Performative.INFORM,
                content,
                gaia_protocol=GaiaProtocol.KOMUNIKAT_LUKI,
            )
            msg.sender = tut.name
            return msg
        return ACLMessage(
            performative=Performative.INFORM,
            sender=tut.name,
            receiver=student,
            protocol=InteractionProtocol.SINGLE,
            gaia_protocol=GaiaProtocol.KOMUNIKAT_LUKI,
            conversation_id=new_conversation_id(agents.session_id, "luka"),
            content=content,
        )

    def supplement(
        state: SessionGraphState, requester: str, topic: str, out: Out, *, gap_id=None, question=None
    ) -> list[Fragment]:
        """ŻądanieUzupełnienia → WynikUzupełnienia; returns the new accepted fragments."""
        request = SupplementRequest(
            subject=agents.subject, goal=goal_of(state), topic=topic, gap_id=gap_id, question=question
        )
        msg, outcome = request_supplement(requester, res, request, agents.session_id)
        out.log(msg, *outcome.exchanged, outcome.reply)
        if not outcome.result or not outcome.result.success:
            return []
        frags = [agents.kb.get(fid) for fid in outcome.result.new_fragment_ids]
        return [f for f in frags if f is not None]

    def goal_of(state: SessionGraphState) -> str:
        return state.get("goal") or agents.kb.goal(agents.subject) or agents.subject

    # ------------------------------------------------------------- Nadzorca

    def supervisor_start(state: SessionGraphState) -> Command:
        out = Out(state)
        session = SessionState(
            session_id=agents.session_id,
            subject=agents.subject,
            is_new=state.get("is_new", True),
            start_conversation=new_conversation_id(agents.session_id, "sesja"),
        )
        start = ACLMessage(
            performative=Performative.REQUEST,
            sender=student,
            receiver=sup.name,
            protocol=InteractionProtocol.FIPA_REQUEST,
            gaia_protocol=GaiaProtocol.START_SESJI,
            conversation_id=session.start_conversation,
            content={"new_session": session.is_new},
        )
        agree = start.reply(Performative.AGREE)
        out.log(start, agree)
        # Researcher is the per-session agent; it always receives ZamknięcieSesji.
        session.active_agents[res.name] = None

        if session.is_new:
            order = sup.order(res.name, GaiaProtocol.ZLECENIE_UZUPELNIENIA_BAZY,
                              {"subject": agents.subject, "new_session": True}, "zlecenie")
            session.active_agents[res.name] = order.conversation_id
            out.log(order, order.reply(Performative.AGREE))
            return Command(goto="researcher_materials",
                           update=out.update(session=session, supplement_order=order))

        return Command(goto="supervisor_choose_mode",
                       update=out.update(session=session, goal=goal_of(state)))

    def supervisor_choose_mode(state: SessionGraphState) -> Command:
        out = Out(state)
        session: SessionState = state["session"].model_copy(deep=True)
        reply, _ = ask_student(out, "mode", sup.mode_query(student, session))
        if reply.kind == "end":
            return end_by_student(state, out)

        choice = reply.text.strip().upper()
        mode = {"TUT": Mode.TUT, "1": Mode.TUT, "MUT": Mode.MUT, "2": Mode.MUT}.get(choice)
        if mode is None:
            return Command(goto="supervisor_choose_mode", update=out.update())
        session.set_mode(mode)

        if mode is Mode.TUT:
            order = sup.order(diag.name, GaiaProtocol.ZLECENIE_DIAGNOZY, {"subject": agents.subject}, "diag")
            session.active_agents[diag.name] = order.conversation_id
            out.log(order, order.reply(Performative.AGREE))
            return Command(goto="diagnostician_prepare", update=out.update(session=session))

        order = sup.order(tut.name, GaiaProtocol.ZLECENIE_TRYBU_PYTAN, {"subject": agents.subject}, "mut")
        session.active_agents[tut.name] = order.conversation_id
        out.log(order, order.reply(Performative.AGREE))
        return Command(goto="mentor", update=out.update(session=session))

    def supervisor_close(state: SessionGraphState) -> dict:
        out = Out(state)
        session: SessionState = state["session"].model_copy(deep=True)
        session.close(state["pending_termination"])  # raises if closed twice
        msgs = sup.close_messages(session, student)
        out.to_student(msgs[0])
        out.log(*msgs[1:])
        return out.update(session=session)

    # ------------------------------------------------------------- Researcher

    def researcher_materials(state: SessionGraphState) -> Command:
        out = Out(state)
        order: ACLMessage = state["supplement_order"]
        query = res.materials_query(student, order.conversation_id)
        reply, _ = ask_student(out, "materials", query)
        if reply.kind == "end":
            return end_by_student(state, out)
        goal = (reply.goal or reply.text).strip() or agents.subject
        agents.kb.remember_goal(agents.subject, goal)
        return Command(
            goto="researcher_initial_cycle",
            update=out.update(goal=goal, course_materials=reply.materials),
        )

    def researcher_initial_cycle(state: SessionGraphState) -> Command:
        out = Out(state)
        order: ACLMessage = state["supplement_order"]
        request = SupplementRequest(
            subject=agents.subject,
            goal=state["goal"],
            topic=state["goal"],
            initial=True,
            course_materials=state.get("course_materials", []),
        )
        outcome = res.complete(order, request)
        out.log(*outcome.exchanged, outcome.reply)

        if outcome.result and outcome.result.success:
            return Command(goto="supervisor_choose_mode", update=out.update())

        # Rule 12: failed initial supplement → KomunikatLuki and failure.
        out.to_student(sup.gap_message(student, state["session"], state["goal"]))
        return Command(goto="supervisor_close", update=out.update(pending_termination=Termination.FAILURE))

    # ------------------------------------------------------------- Diagnostyk

    def diagnostician_prepare(state: SessionGraphState) -> dict:
        questions = diag.prepare_interview(agents.subject, state["goal"])
        return {"interview": [InterviewItem(question=q) for q in questions], "interview_index": 0}

    def diagnostician_interview(state: SessionGraphState) -> Command:
        out = Out(state)
        interview = [i.model_copy() for i in state.get("interview", [])]
        index = state.get("interview_index", 0)
        if index >= len(interview):
            return Command(goto="diagnostician_gaps", update=out.update())

        item = interview[index]
        query = ACLMessage(
            performative=Performative.QUERY_REF,
            sender=diag.name,
            receiver=student,
            protocol=InteractionProtocol.FIPA_QUERY,
            gaia_protocol=GaiaProtocol.WYWIAD_DIAGNOSTYCZNY,
            conversation_id=f"{agents.session_id}-wywiad-{index}",
            content={"question": item.question, "number": index + 1, "of": len(interview)},
        )
        reply, _ = ask_student(out, "answer", query)
        if reply.kind == "end":
            return end_by_student(state, out)
        item.answer = reply.text
        item.analysis = diag.analyze_answer(state["goal"], item)  # AnalizaOdpowiedzi
        interview[index] = item
        return Command(goto="diagnostician_interview",
                       update=out.update(interview=interview, interview_index=index + 1))

    def diagnostician_gaps(state: SessionGraphState) -> Command:
        out = Out(state)
        gaps = diag.determine_gaps(state["goal"], state.get("interview", []))  # UstalenieListyLuk
        for gap in gaps:  # POKRYCIE+
            covering = diag.check_coverage(agents.subject, gap)
            if not covering:
                # Report uncovered gaps to the Researcher before teaching starts.
                covering = supplement(state, diag.name, gap.topic, out, gap_id=gap.id)
            if covering:
                gap.fragment_ids = [f.id for f in covering]  # handed to the Tutor with the list
            else:
                gap.state = GapState.UNCOVERED  # AktualizacjaListyLuk

        session: SessionState = state["session"].model_copy(deep=True)
        handover = ACLMessage(
            performative=Performative.INFORM,
            sender=diag.name,
            receiver=tut.name,
            protocol=InteractionProtocol.SINGLE,
            gaia_protocol=GaiaProtocol.PRZEKAZANIE_LISTY_LUK,
            conversation_id=new_conversation_id(agents.session_id, "luki"),
            content={"gaps": [g.model_dump(mode="json") for g in gaps]},
        )
        session.active_agents[tut.name] = None  # Tutor (TUT) is activated by the Diagnostician
        # The Diagnostician closes ZlecenieDiagnozy with a final inform (FIPA-Request).
        done = ACLMessage(
            performative=Performative.INFORM,
            sender=diag.name,
            receiver=sup.name,
            protocol=InteractionProtocol.FIPA_REQUEST,
            gaia_protocol=GaiaProtocol.ZLECENIE_DIAGNOZY,
            conversation_id=session.active_agents.pop(diag.name) or "",
            content={"done": True, "gaps": len(gaps)},
        )
        out.log(handover, done)
        return Command(goto="teacher_next", update=out.update(gaps=gaps, session=session))

    # ------------------------------------------------------------- Tutor (NAUCZYCIEL)

    def teacher_next(state: SessionGraphState) -> Command:
        out = Out(state)
        gaps = [g.model_copy(deep=True) for g in state.get("gaps", [])]

        for gap in gaps:  # LUKA for gaps the Diagnostician could not cover
            if gap.state is GapState.UNCOVERED and not gap.announced:
                out.to_student(gap_message(gap.topic, None, "Brak zweryfikowanych materiałów w bazie wiedzy."))
                gap.announced = True

        open_gaps = [g for g in gaps if g.state is GapState.OPEN]
        if not open_gaps:  # ZgłoszenieOpanowaniaZakresu → success
            out.log(
                ACLMessage(
                    performative=Performative.INFORM,
                    sender=tut.name,
                    receiver=sup.name,
                    protocol=InteractionProtocol.SINGLE,
                    gaia_protocol=GaiaProtocol.ZGLOSZENIE_OPANOWANIA_ZAKRESU,
                    conversation_id=new_conversation_id(agents.session_id, "zakres"),
                    content={"gaps": {g.topic: g.state.value for g in gaps}},
                )
            )
            return Command(goto="supervisor_close",
                           update=out.update(gaps=gaps, pending_termination=Termination.SUCCESS))

        gap = open_gaps[0]
        if gap.steps_taken >= settings.max_steps_per_gap:
            gap.state, gap.announced = GapState.UNCOVERED, True
            out.to_student(gap_message(gap.topic, None, "Nie udało się potwierdzić opanowania w limicie kroków."))
            return Command(goto="teacher_next", update=out.update(gaps=gaps))

        # PrzygotowanieKroku: (re)check coverage among accepted fragments — the ones the
        # Diagnostician found for this gap (unless withdrawn since) plus a fresh search.
        fragments = tut.known_fragments(gap.fragment_ids)
        for f in tut.coverage(agents.subject, f"{gap.topic} {gap.description}"):
            if f.id not in {k.id for k in fragments}:
                fragments.append(f)
        fragments = fragments[:4]
        if not fragments:  # UZUPEŁNIENIE
            fragments = supplement(state, tut.name, gap.topic, out, gap_id=gap.id)
            gap.fragment_ids = [f.id for f in fragments]
            if not fragments:  # LUKA
                gap.state, gap.announced = GapState.UNCOVERED, True
                out.to_student(gap_message(gap.topic, None, "Uzupełnienie bazy wiedzy nie powiodło się."))
                return Command(goto="teacher_next", update=out.update(gaps=gaps))

        step = tut.prepare_step(gap, fragments)
        return Command(goto="teacher_check", update=out.update(gaps=gaps, current_step=step))

    def teacher_check(state: SessionGraphState) -> Command:
        out = Out(state)
        step = state["current_step"]
        assert step is not None
        conv = new_conversation_id(agents.session_id, "krok")
        sources = [f.citation() for f in (agents.kb.get(s) for s in step.sources) if f]
        out.to_student(
            ACLMessage(
                performative=Performative.INFORM,
                sender=tut.name,
                receiver=student,
                protocol=InteractionProtocol.SINGLE,
                gaia_protocol=GaiaProtocol.KROK_NAUKI,
                conversation_id=conv,
                content={"step": step.content, "sources": sources},
            )
        )
        query = ACLMessage(
            performative=Performative.QUERY_REF,
            sender=tut.name,
            receiver=student,
            protocol=InteractionProtocol.FIPA_QUERY,
            gaia_protocol=GaiaProtocol.KONTROLA_ZROZUMIENIA,
            conversation_id=conv,
            content={"question": step.control_question},
        )
        reply, _ = ask_student(out, "answer", query)
        if reply.kind == "end":
            return end_by_student(state, out)

        decision, feedback = tut.decide(step, reply.text)  # DecyzjaOKolejnymKroku
        gaps = [g.model_copy(deep=True) for g in state["gaps"]]
        gap = next(g for g in gaps if g.id == step.gap_id)
        gap.steps_taken += 1
        if decision is StepDecision.MASTERED:  # AktualizacjaListyLuk
            gap.state, gap.fragment_ids = GapState.MASTERED, step.sources
        elif decision is StepDecision.DEEPEN:
            gap.depth += 1
        # Feedback is shown with the next prompt (not a separate Gaia protocol).
        feedback_msg = query.reply(Performative.INFORM, {"decision": decision.value, "feedback": feedback})
        out.outbox.append(feedback_msg)
        return Command(goto="teacher_next", update=out.update(gaps=gaps, current_step=None))

    # ------------------------------------------------------------- Tutor (MENTOR)

    def mentor(state: SessionGraphState) -> Command:
        out = Out(state)
        reply, question_msg = ask_student(out, "question", None,
                                          initiated=GaiaProtocol.PYTANIE, receiver=tut.name)
        if reply.kind == "end":
            return end_by_student(state, out)
        assert question_msg is not None
        question = reply.text.strip()

        fragments = tut.coverage(agents.subject, question)  # PrzygotowanieOdpowiedzi
        answer = tut.answer(question, fragments)
        if answer is None:  # ŻądanieUzupełnienia . WynikUzupełnienia
            new = supplement(state, tut.name, question, out, question=question)
            if new:
                answer = tut.answer(question, new + tut.coverage(agents.subject, question))
        if answer is None:
            out.to_student(gap_message(question, question_msg, "Baza wiedzy nie pokrywa tego pytania.", mut=True))
        else:
            text, source_ids = answer
            sources = [f.citation() for f in (agents.kb.get(s) for s in source_ids) if f]
            msg = question_msg.reply(Performative.INFORM, {"answer": text, "sources": sources},
                                     gaia_protocol=GaiaProtocol.ODPOWIEDZ)
            msg.sender = tut.name
            out.to_student(msg)
        return Command(goto="mentor", update=out.update())

    # ------------------------------------------------------------------ graph

    builder = StateGraph(SessionGraphState)
    builder.add_node("supervisor_start", supervisor_start,
                     destinations=("researcher_materials", "supervisor_choose_mode"))
    builder.add_node("researcher_materials", researcher_materials,
                     destinations=("researcher_initial_cycle", "supervisor_close"))
    builder.add_node("researcher_initial_cycle", researcher_initial_cycle,
                     destinations=("supervisor_choose_mode", "supervisor_close"))
    builder.add_node("supervisor_choose_mode", supervisor_choose_mode,
                     destinations=("diagnostician_prepare", "mentor", "supervisor_choose_mode", "supervisor_close"))
    builder.add_node("diagnostician_prepare", diagnostician_prepare)
    builder.add_node("diagnostician_interview", diagnostician_interview,
                     destinations=("diagnostician_interview", "diagnostician_gaps", "supervisor_close"))
    builder.add_node("diagnostician_gaps", diagnostician_gaps, destinations=("teacher_next",))
    builder.add_node("teacher_next", teacher_next,
                     destinations=("teacher_check", "teacher_next", "supervisor_close"))
    builder.add_node("teacher_check", teacher_check, destinations=("teacher_next", "supervisor_close"))
    builder.add_node("mentor", mentor, destinations=("mentor", "supervisor_close"))
    builder.add_node("supervisor_close", supervisor_close)

    builder.add_edge(START, "supervisor_start")
    builder.add_edge("diagnostician_prepare", "diagnostician_interview")
    builder.add_edge("supervisor_close", END)

    return builder.compile(checkpointer=checkpointer or default_checkpointer())
