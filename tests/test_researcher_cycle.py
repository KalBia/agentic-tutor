import pytest
from conftest import SUBJECT, FakeLLM

from agentic_tutor.agents.researcher import SupplementCycle
from agentic_tutor.agents.reviewer import ReviewAssessment
from agentic_tutor.config import Settings
from agentic_tutor.ontology import Material, SourceType, SupplementRequest, Verdict, VerdictKind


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


# -- revisions and technical failures ----------------------------------------


class ListSearch:
    """Returns the given external materials, whatever the query."""

    def __init__(self, *contents):
        self.materials = [
            Material(id=f"ext-{i}", title=f"t{i}", content=content, source=f"https://example.org/{i}",
                     source_type=SourceType.EXTERNAL)
            for i, content in enumerate(contents)
        ]

    def search(self, subject, query, *, limit=5):
        return self.materials[:limit]


def model_down(user):
    raise ConnectionError("model is down")


def review(*, down=(), revise=()):
    """A Reviewer model that fails on some contents and asks to revise others."""

    def assess(user):
        candidate = user.split("Candidate material", 1)[-1]
        if any(word in candidate for word in down):
            raise ConnectionError("model is down")
        if any(word in candidate for word in revise):
            return ReviewAssessment(verdict="wymaga uzupełnienia", justification="Popraw wzór.")
        return ReviewAssessment(verdict="zaakceptowany", justification="")

    return FakeLLM({"ReviewAssessment": assess})


def test_revisions_of_one_material_are_limited_by_the_counter(make_agents):
    llm = review(revise=["wzór"])
    result, _ = make_agents(llm=llm, search=ListSearch("wzór", "dobry")).researcher.run_cycle(request())

    assert (result.success, result.attempts) == (False, 3)
    assert [v.material_id for v in result.verdicts] == ["ext-0"] * 3
    assert llm.count("RevisedMaterial") == 2  # nothing is revised after the last attempt


def test_failed_verification_skips_the_material_and_is_not_an_attempt(make_agents, caplog):
    agents = make_agents(llm=review(down=["awaria"]), search=ListSearch("awaria", "dobry"))
    result, exchanged = agents.researcher.run_cycle(request())

    assert result.success
    assert (result.attempts, result.error) == (0, "ConnectionError")
    assert [m.performative.value for m in exchanged] == ["request", "failure", "request", "inform"]
    assert "test_researcher_cycle.py" in caplog.text  # where it failed ...
    assert "model is down" not in caplog.text  # ... but not the message, it may quote a key


def test_failed_revision_skips_the_material(make_agents):
    llm = review(revise=["wzór"])
    llm.handlers["RevisedMaterial"] = model_down
    result, _ = make_agents(llm=llm, search=ListSearch("wzór", "dobry")).researcher.run_cycle(request())

    assert result.success
    assert (result.attempts, result.error) == (1, "ConnectionError")


def test_cycle_gives_up_after_three_failures_in_a_row(make_agents):
    llm = FakeLLM({"ReviewAssessment": model_down})
    result, _ = make_agents(llm=llm, search=ListSearch(*"abcde")).researcher.run_cycle(request())

    assert not result.success
    assert llm.count("ReviewAssessment") == 3


def test_scattered_failures_do_not_end_the_cycle(make_agents):
    contents = ["awaria", "awaria", "dobry", "awaria", "awaria", "dobry"]
    agents = make_agents(llm=review(down=["awaria"]), search=ListSearch(*contents))
    result, _ = agents.researcher.run_cycle(request(initial=True))

    assert len(result.new_fragment_ids) == 2


def test_course_material_is_never_revised():
    course = Material(title="w", content="w", source="w.pdf", source_type=SourceType.COURSE)
    cycle = SupplementCycle(request(initial=True), [course])
    verdict = Verdict(material_id=course.id, kind=VerdictKind.NEEDS_REVISION, justification="x")

    assert not cycle.on_verdict(cycle.next_material(), verdict)
    assert cycle.next_material() is None
    assert cycle.attempts == 0


@pytest.mark.parametrize("value", [0, 4])
def test_attempt_limit_of_the_report_cannot_be_exceeded(value):
    with pytest.raises(ValueError, match="MAX_ATTEMPTS"):
        Settings(max_attempts=value)
