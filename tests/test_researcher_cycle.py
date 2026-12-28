import pytest
from conftest import SUBJECT, EmptySearch, FakeLLM

from agentic_tutor.agents.researcher import SupplementCycle
from agentic_tutor.agents.reviewer import CourseAssessment, ReviewAssessment
from agentic_tutor.config import Settings
from agentic_tutor.ontology import (
    Fragment,
    Material,
    SourceType,
    SupplementRequest,
    Verdict,
    VerdictKind,
)
from agentic_tutor.storage.knowledge_base import KnowledgeBaseWriter
from agentic_tutor.tools.documents import load_course_materials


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
    reject_all = FakeLLM({"ReviewAssessment": lambda u: ReviewAssessment(explains=True, verdict="odrzucony", justification="nie")})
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
            return ReviewAssessment(explains=True, verdict="wymaga uzupełnienia", justification="Popraw wzór.")
        return ReviewAssessment(explains=True, verdict="zaakceptowany", justification="")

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


# -- candidate list and a subject that is already known -----------------------


class CountingSearch(ListSearch):
    def __init__(self, *contents):
        super().__init__(*contents)
        self.limits = []

    def search(self, subject, query, *, limit=5):
        self.limits.append(limit)
        return super().search(subject, query, limit=limit)


def add_known(kb, materials):
    for material in materials:
        KnowledgeBaseWriter(kb).add_fragment(
            Fragment(subject=SUBJECT, content=material.content, source=material.source,
                     source_type=material.source_type)
        )


def sent(result):
    return [verdict.material_id for verdict in result.verdicts]


def test_known_hits_do_not_hide_further_materials(make_agents, kb):
    search = CountingSearch(*["znany"] * 7, "NIE-NA-TEMAT", "nowy")
    add_known(kb, search.materials[:7])
    result, _ = make_agents(search=search).researcher.run_cycle(request())

    assert sent(result) == ["ext-7", "ext-8"]
    assert result.success


@pytest.mark.parametrize(("hits", "known"), [(7, 7), (20, 5)], ids=["short answer", "enough new hits"])
def test_search_is_not_repeated_without_need(make_agents, kb, hits, known):
    search = CountingSearch(*["treść"] * hits)
    add_known(kb, search.materials[:known])
    make_agents(search=search).researcher.run_cycle(request())

    assert len(search.limits) == 1


def test_wider_search_keeps_the_least_promising_materials_at_the_end(make_agents, kb):
    search = ListSearch(*["znany"] * 6, "zadania", "zadania", "wykład")
    *known, exercise, other, lecture = search.materials
    add_known(kb, known)
    # Every answer of the search has the exercises at its end, also the first one.
    search.search = lambda subject, query, *, limit: (
        [*known, exercise, other] if limit == 8 else [*known, lecture, exercise, other]
    )
    candidates, _ = make_agents(search=search).researcher.find_candidates(request())
    assert [m.id for m in candidates] == [lecture.id, exercise.id, other.id]


def test_wider_search_does_not_make_the_cycle_longer(make_agents, kb):
    search = CountingSearch(*["znany"] * 6, *["nowy"] * 14)
    add_known(kb, search.materials[:6])
    result, _ = make_agents(search=search).researcher.run_cycle(request(initial=True))

    assert len(result.verdicts) == 8


def test_search_error_leaves_the_course_materials(make_agents):
    class BrokenSearch:
        search = staticmethod(lambda *args, **kwargs: model_down(""))

    course = Material(title="w", content="Residua", source="w.pdf#1", source_type=SourceType.COURSE)
    result, _ = make_agents(search=BrokenSearch()).researcher.run_cycle(request(initial=True, course=[course]))
    assert sent(result) == [course.id]


@pytest.mark.parametrize("broken_at", [8, 20], ids=["first search", "wider search"])
def test_failed_search_is_an_error_and_not_a_lack_of_materials(make_agents, kb, broken_at):
    search = ListSearch(*["znany"] * 8)
    add_known(kb, search.materials)
    search.search = lambda subject, query, *, limit: model_down("") if limit == broken_at else search.materials
    result, _ = make_agents(search=search).researcher.run_cycle(request())
    assert (result.success, result.error, result.verdicts) == (False, "ConnectionError", [])


def test_rejected_course_file_is_not_sent_again_after_loading_it_anew(make_agents, tmp_path):
    (tmp_path / "x.txt").write_text("NIE-NA-TEMAT", encoding="utf-8")
    counts = []
    for _ in range(2):
        agents = make_agents(search=EmptySearch())
        course = load_course_materials([tmp_path])
        counts.append(len(agents.researcher.run_cycle(request(initial=True, course=course))[0].verdicts))
    assert counts == [1, 0]


@pytest.mark.parametrize(
    "related, readable, sent_again", [(False, True, 1), (True, False, 0), (False, False, 0)],
    ids=["unrelated", "unreadable", "both"],
)
def test_course_file_unrelated_to_one_goal_may_fit_another(make_agents, related, readable, sent_again):
    course = Material(title="w", content="Residua", source="w.pdf#1", source_type=SourceType.COURSE)
    llm = FakeLLM({"CourseAssessment": lambda user: CourseAssessment(related_to_goal=related, readable=readable)})
    researcher = make_agents(llm=llm, search=EmptySearch()).researcher
    counts = [
        len(researcher.run_cycle(request(topic=goal, initial=True, course=[course]))[0].verdicts)
        for goal in ("całki", "całki", "residua")
    ]
    assert counts == [1, 0, sent_again]


def test_course_file_is_known_only_with_the_same_content(make_agents, kb):
    def lecture(content):
        return Material(title="w", content=content, source="wyklad1.pdf#1", source_type=SourceType.COURSE)

    add_known(kb, [lecture("Residua")])
    same, other = lecture("Residua"), lecture("Szereg Laurenta")
    agents = make_agents(search=EmptySearch())
    result, _ = agents.researcher.run_cycle(request(initial=True, course=[same, other]))
    assert sent(result) == [other.id]


def test_withdrawn_course_fragment_does_not_come_back(make_agents, kb):
    lecture = Material(title="w", content="Residua", source="w.pdf#1", source_type=SourceType.COURSE)
    add_known(kb, [lecture])
    KnowledgeBaseWriter(kb).withdraw(kb.fragments(SUBJECT)[0].id)
    agents = make_agents(search=EmptySearch())
    assert sent(agents.researcher.run_cycle(request(initial=True, course=[lecture]))[0]) == []


def test_initial_order_succeeds_when_the_goal_is_already_covered(make_agents, kb):
    agents = make_agents(search=EmptySearch())
    add_known(kb, [Material(title="t", content="Twierdzenie o residuach", source="s", source_type=SourceType.EXTERNAL)])

    covered, _ = agents.researcher.run_cycle(request(initial=True))
    assert (covered.success, covered.already_covered, covered.new_fragment_ids) == (True, True, [])
    assert not agents.researcher.run_cycle(request(topic="mechanika kwantowa", initial=True))[0].success
    # A point request comes from an agent that has just found the topic uncovered.
    assert not agents.researcher.run_cycle(request())[0].success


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
    with pytest.raises(ValueError, match="max_attempts"):
        SupplementCycle(request(), [], max_attempts=value)
