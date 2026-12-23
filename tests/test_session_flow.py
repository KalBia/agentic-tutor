"""End-to-end session runs through the LangGraph graph with a scripted student."""

import pytest
from conftest import SUBJECT, EmptySearch, FakeLLM, drive, student

from agentic_tutor.acl import GaiaProtocol as G
from agentic_tutor.acl import Performative
from agentic_tutor.agents.supervisor import SessionState, SessionStateError
from agentic_tutor.ontology import FragmentStatus, GapState, Mode, Termination
from agentic_tutor.storage.knowledge_base import KnowledgeBaseWriter


def protocols(state):
    return [m.gaia_protocol for m in state["transcript"]]


def test_tut_session_ends_with_success(make_agents):
    agents = make_agents()
    state, prompts = drive(agents, student("TUT", answer="dobrze"))

    assert state["session"].termination is Termination.SUCCESS
    assert all(g.state in {GapState.MASTERED, GapState.UNCOVERED} for g in state["gaps"])
    assert [p.expects for p in prompts[:2]] == ["materials", "mode"]
    seq = protocols(state)
    for earlier, later in [
        (G.START_SESJI, G.ZLECENIE_UZUPELNIENIA_BAZY),
        (G.ZLECENIE_UZUPELNIENIA_BAZY, G.PROSBA_O_MATERIALY),
        (G.WYNIK_UZUPELNIENIA, G.WYBOR_TRYBU),
        (G.ZLECENIE_DIAGNOZY, G.WYWIAD_DIAGNOSTYCZNY),
        (G.PRZEKAZANIE_LISTY_LUK, G.KROK_NAUKI),
        (G.ZGLOSZENIE_OPANOWANIA_ZAKRESU, G.ZAMKNIECIE_SESJI),
    ]:
        assert seq.index(earlier) < seq.index(later)


def test_second_new_session_of_a_covered_subject_succeeds(make_agents):
    for _ in range(2):
        state, _ = drive(make_agents(), student("TUT"))
        assert state["session"].termination is Termination.SUCCESS


def test_learning_steps_are_grounded_in_accepted_fragments(make_agents, kb):
    agents = make_agents()
    state, _ = drive(agents, student("TUT"))
    steps = [m for m in state["transcript"] if m.gaia_protocol is G.KROK_NAUKI]
    assert steps
    for m in steps:
        assert m.content["sources"]
    for gap in state["gaps"]:
        for fid in gap.fragment_ids:
            assert kb.get(fid).status is FragmentStatus.ACCEPTED


def test_later_steps_see_the_earlier_ones_in_the_graph(make_agents):
    agents = make_agents()
    drive(agents, student(answer="dobrze policzone"))
    first, second = [user for name, user in agents.tutor.llm.calls if name == "StepDraft"]
    assert "dobrze policzone" not in first and "dobrze policzone" in second


def test_session_is_closed_exactly_once_and_agents_are_notified(make_agents):
    agents = make_agents()
    state, _ = drive(agents, student("TUT"))
    closes = [m for m in state["transcript"] if m.gaia_protocol is G.ZAMKNIECIE_SESJI]
    receivers = {m.receiver: m.performative for m in closes}
    assert receivers[agents.student_name] is Performative.INFORM
    assert receivers[agents.researcher.name] is Performative.CANCEL  # opened by ZlecenieUzupełnieniaBazy
    assert receivers[agents.tutor.name] is Performative.INFORM  # TUT tutor activated by Diagnostyk
    assert len([m for m in closes if m.receiver == agents.student_name]) == 1


def test_never_mastered_gap_becomes_uncovered_after_step_limit(make_agents):
    agents = make_agents()
    state, _ = drive(agents, student("TUT", answer="nie wiem"))
    assert state["session"].termination is Termination.SUCCESS
    assert all(g.state is GapState.UNCOVERED for g in state["gaps"])
    assert G.KOMUNIKAT_LUKI in protocols(state)


def test_feedback_after_a_control_answer_goes_from_the_tutor_to_the_student(make_agents):
    agents = make_agents()
    state, prompts = drive(agents, student("TUT"))
    feedback = [m for m in state["transcript"] if "feedback" in m.content]
    assert feedback and {(m.sender, m.receiver) for m in feedback} == {(agents.tutor.name, agents.student_name)}
    assert any("feedback" in m.content for p in prompts for m in p.messages)


def test_mut_session_answers_with_sources_and_ends_neutral(make_agents):
    agents = make_agents()
    state, _prompts = drive(agents, student("MUT", questions=["Jak działa twierdzenie o residuach?"]))

    assert state["session"].mode is Mode.MUT
    assert state["session"].termination is Termination.NEUTRAL
    answers = [m for m in state["transcript"] if m.gaia_protocol is G.ODPOWIEDZ]
    assert len(answers) == 1 and answers[0].content["sources"]
    assert G.ZAKONCZENIE_SESJI in protocols(state)


def test_mut_uncovered_question_gets_gap_message_and_session_continues(make_agents):
    agents = make_agents()
    state, _prompts = drive(agents, student("MUT", questions=["Jak działa twierdzenie o residuach?",
                                                              "Kto wygrał mundial 1974?"]))
    gap_msgs = [m for m in state["transcript"] if m.gaia_protocol is G.KOMUNIKAT_LUKI]
    assert gap_msgs and gap_msgs[-1].performative is Performative.FAILURE
    assert state["session"].termination is Termination.NEUTRAL  # not failure: D1


def test_failed_initial_supplement_ends_with_failure(make_agents):
    agents = make_agents(search=EmptySearch())
    state, prompts = drive(agents, student())
    assert state["session"].termination is Termination.FAILURE
    assert [p.expects for p in prompts] == ["materials"]
    final = {m.gaia_protocol: m for m in state["outbox"]}
    assert G.KOMUNIKAT_LUKI in final and final[G.ZAMKNIECIE_SESJI].performative is Performative.FAILURE


def test_continued_session_skips_initial_supplement(make_agents, kb):
    drive(make_agents(), student("MUT"))  # first session fills BWB and remembers the goal
    state, prompts = drive(make_agents(), student("MUT"), is_new=False)
    assert prompts[0].expects == "mode"
    assert state["goal"] == "twierdzenie o residuach"
    assert G.ZLECENIE_UZUPELNIENIA_BAZY not in protocols(state)


def test_student_can_end_session_at_mode_choice(make_agents):
    agents = make_agents()

    def reply(prompt):
        from agentic_tutor.graph.state import StudentReply
        return StudentReply(goal="residua") if prompt.expects == "materials" else StudentReply(kind="end")

    state, _ = drive(agents, reply)
    assert state["session"].termination is Termination.NEUTRAL
    assert state["session"].mode is Mode.NONE


def test_withdrawn_fragment_is_not_used_by_tutor(make_agents, kb):
    drive(make_agents(), student("MUT"))
    for f in kb.fragments(SUBJECT):
        KnowledgeBaseWriter(kb).withdraw(f.id)
    llm = FakeLLM()
    agents = make_agents(llm=llm, search=EmptySearch())
    state, _ = drive(agents, student("MUT", questions=["twierdzenie o residuach"]), is_new=False)
    assert llm.count("AnswerDraft") == 0
    assert G.KOMUNIKAT_LUKI in protocols(state)


def test_inconsistency_report_withdraws_fragment(make_agents, kb):
    from agentic_tutor.acl import ACLMessage, InteractionProtocol

    agents = make_agents()
    drive(agents, student("MUT"))
    fid = kb.fragments(SUBJECT)[0].id
    msg = ACLMessage(performative=Performative.REQUEST, sender=agents.student_name,
                     receiver=agents.reviewer.name, protocol=InteractionProtocol.FIPA_REQUEST,
                     gaia_protocol=G.ZGLOSZENIE_NIESPOJNOSCI, conversation_id="c1",
                     content={"fragment_id": fid, "description": "zły wzór"})
    assert agents.reviewer.handle_inconsistency(msg).content["outcome"] == "wycofany"
    assert kb.get(fid).status is FragmentStatus.WITHDRAWN
    assert agents.reviewer.handle_inconsistency(msg).performative is Performative.REFUSE


@pytest.mark.parametrize(
    "mode,termination",
    [(Mode.MUT, Termination.SUCCESS), (Mode.TUT, Termination.FAILURE)],
)
def test_session_state_rejects_invalid_terminations(mode, termination):
    s = SessionState(session_id="s", subject=SUBJECT, is_new=True)
    s.set_mode(mode)
    with pytest.raises(SessionStateError):
        s.close(termination)


def test_session_state_closes_only_once():
    s = SessionState(session_id="s", subject=SUBJECT, is_new=True)
    s.close(Termination.NEUTRAL)
    with pytest.raises(SessionStateError):
        s.close(Termination.NEUTRAL)


def test_tutor_uses_fragments_the_diagnostician_obtained(kb, tmp_path):
    """Regression: a successful ŻądanieUzupełnienia from the Diagnostician must not be
    repeated by the Tutor just because keyword coverage misses the gap topic."""
    from agentic_tutor.config import Settings
    from agentic_tutor.runtime import build_session_agents

    settings = Settings(data_dir=tmp_path, coverage_min_score=1.1)  # keyword coverage never passes
    agents = build_session_agents("reg1", SUBJECT, settings=settings, kb=kb, llm=FakeLLM())
    state, _ = drive(agents, student("TUT"))

    requests = [m for m in state["transcript"] if m.gaia_protocol is G.ZADANIE_UZUPELNIENIA]
    assert requests and all(m.sender == agents.diagnostician.name for m in requests)  # Tutor never re-asks
    supplied = [g for g in state["gaps"] if g.topic == "szereg Laurenta"]
    assert supplied and supplied[0].state is GapState.MASTERED  # taught from the handed-over fragment
