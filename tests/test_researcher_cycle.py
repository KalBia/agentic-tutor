from conftest import SUBJECT, FakeLLM

from agentic_tutor.agents.reviewer import ReviewAssessment
from agentic_tutor.ontology import Material, SourceType, SupplementRequest, VerdictKind


def request(topic="twierdzenie o residuach", initial=False, course=()):
    return SupplementRequest(subject=SUBJECT, goal=topic, topic=topic, initial=initial,
                             course_materials=list(course))


def test_initial_cycle_accepts_revises_and_rejects(make_agents, kb):
    agents = make_agents()
    result, exchanged = agents.researcher.run_cycle(request(topic="residua", initial=True))

    assert result.success
    kinds = [v.kind for v in result.verdicts]
    assert VerdictKind.NEEDS_REVISION in kinds  # forum notes with an error → revised
    assert VerdictKind.REJECTED in kinds  # off-topic recipe
    assert "ext-offtopic" in kb.rejected_material_keys(SUBJECT)
    assert kb.count(SUBJECT) == len(result.new_fragment_ids)
    assert len(exchanged) == 2 * len(result.verdicts)  # PrzekazanieMateriałów / Werdykt pairs


def test_attempt_counter_caps_external_verifications(make_agents):
    reject_all = FakeLLM({"ReviewAssessment": lambda u: ReviewAssessment(verdict="odrzucony", justification="nie")})
    agents = make_agents(llm=reject_all)
    result, _ = agents.researcher.run_cycle(request(initial=True))

    assert not result.success
    assert result.attempts == 3
    assert reject_all.count("ReviewAssessment") == 3  # no 4th PrzekazanieMateriałów


def test_point_request_stops_after_first_acceptance(make_agents):
    agents = make_agents()
    result, _ = agents.researcher.run_cycle(request())
    assert result.success and len(result.new_fragment_ids) == 1


def test_rejected_materials_are_not_sent_again(make_agents):
    llm = FakeLLM()
    agents = make_agents(llm=llm)
    agents.researcher.run_cycle(request(topic="pierogi kuchnia", initial=True))
    assert any("pierogi" in u for name, u in llm.calls if name == "ReviewAssessment")

    llm.calls.clear()
    make_agents(llm=llm).researcher.run_cycle(request(topic="pierogi kuchnia", initial=True))
    assert not any("pierogi" in u for name, u in llm.calls if name == "ReviewAssessment")


def test_course_material_is_accepted_or_rejected_and_does_not_count(make_agents):
    course = [
        Material(title="wykład", content="Residua — wykład 5", source="w5.pdf", source_type=SourceType.COURSE),
        Material(title="inne", content="NIE-NA-TEMAT", source="x.pdf", source_type=SourceType.COURSE),
    ]
    agents = make_agents(search=type("S", (), {"search": lambda *a, **k: []})())
    result, _ = agents.researcher.run_cycle(request(initial=True, course=course))

    assert [v.kind for v in result.verdicts] == [VerdictKind.ACCEPTED, VerdictKind.REJECTED]
    assert result.verdicts[1].justification == "brak związku z celem nauki"
    assert result.attempts == 0
