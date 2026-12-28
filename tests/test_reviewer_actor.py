"""The Reviewer actor: verification, re-verification and the acts that answer them."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import asynccontextmanager

import pytest
from conftest import SUBJECT, FakeLLM
from orchestrator_support import Scripted, SlowTool, assert_no_leaked_tasks, wait_until

from agentic_tutor.acl import ACLMessage, InteractionProtocol, Performative
from agentic_tutor.acl import GaiaProtocol as G
from agentic_tutor.agents.reviewer import (
    TEACHES_NOTHING,
    CourseAssessment,
    InconsistencyAssessment,
    QuotedEquality,
    ReviewAssessment,
    ReviewerAgent,
)
from agentic_tutor.agents.reviewer_actor import ReviewerActor
from agentic_tutor.ontology import Fragment, FragmentStatus, Material, SourceType
from agentic_tutor.orchestrator import ActorSystem
from agentic_tutor.storage.knowledge_base import KnowledgeBaseWriter

pytestmark = pytest.mark.asyncio

P = Performative
REVIEWER, SENDER = "Reviewer-x", "Researcher-s1"


def material(content="Residuum funkcji", source="src-1", kind=SourceType.EXTERNAL, **fields):
    return Material(title="t", content=content, source=source, source_type=kind, **fields)


def fragment(kb, **fields):
    values = {"subject": SUBJECT, "content": "Residuum", "source": "s", "source_type": SourceType.EXTERNAL}
    return KnowledgeBaseWriter(kb).add_fragment(Fragment(**{**values, **fields}))


class Subject:
    def __init__(self, system, sender):
        self.system, self.sender = system, sender

    def send(self, gaia, content):
        msg = ACLMessage(
            performative=P.REQUEST,
            sender=SENDER,
            receiver=REVIEWER,
            protocol=InteractionProtocol.FIPA_REQUEST,
            gaia_protocol=gaia,
            conversation_id="c",
            content=content,
        )
        self.system.router.send(msg)
        return msg

    def verify(self, value, topic="residua"):
        content = {"material": value.model_dump(mode="json"), "goal": "residua", "topic": topic}
        return self.send(G.PRZEKAZANIE_MATERIALOW, content)

    def report(self, fragment_id, description="zły wzór"):
        return self.send(G.ZGLOSZENIE_NIESPOJNOSCI, {"fragment_id": fragment_id, "description": description})

    async def answers(self, count):
        await wait_until(lambda: len(self.sender.received) >= count)
        assert len(self.sender.received) == count
        return self.sender.received

    async def verdict(self):
        """Werdykt of the only request, after its ``agree``."""
        agree, result = await self.answers(2)
        assert (agree.performative, agree.gaia_protocol) == (P.AGREE, G.PRZEKAZANIE_MATERIALOW)
        assert (result.performative, result.gaia_protocol) == (P.INFORM, G.WERDYKT)
        return result.content["verdict"]


@pytest.fixture
def subject(kb):
    @asynccontextmanager
    async def start(find_refuted=lambda equalities: [], **handlers):
        async with ActorSystem() as system:
            system.spawn(REVIEWER, ReviewerActor, ReviewerAgent(SUBJECT, FakeLLM(handlers), kb, find_refuted=find_refuted))
            yield Subject(system, system.spawn(SENDER, Scripted))
            assert system.restarts(REVIEWER) == 0
        await assert_no_leaked_tasks()

    return start


async def test_accepted_material_becomes_a_fragment(subject, kb):
    async with subject() as s:
        s.verify(material())
        verdict = await s.verdict()
    (saved,) = kb.fragments(SUBJECT)
    assert verdict["kind"] == "zaakceptowany" and verdict["fragment_ids"] == [saved.id]
    assert (saved.source, saved.content) == ("src-1", "Residuum funkcji")
    assert kb.verdict_history(SUBJECT) == []


@pytest.mark.parametrize("kind", ["wymaga uzupełnienia", "odrzucony"])
async def test_other_verdicts_go_to_the_register_with_a_justification(subject, kb, kind):
    answer = ReviewAssessment(explains=True, verdict=kind, justification=" ")  # the model gave no reason
    async with subject(ReviewAssessment=lambda user: answer) as s:
        s.verify(material(id="m1"))
        verdict = await s.verdict()
    (entry,) = kb.verdict_history(SUBJECT)
    assert (entry["material_key"], entry["verdict"]) == ("m1", kind)
    assert verdict["justification"] and entry["justification"] == verdict["justification"]
    assert kb.count(SUBJECT) == 0


@pytest.mark.parametrize(
    "related, readable, reason",
    [(False, True, "brak związku z celem nauki"), (True, False, "nieczytelny"), (True, True, "")],
)
async def test_course_material_is_only_accepted_or_rejected_for_one_of_two_reasons(
    subject, related, readable, reason
):
    prompts = []

    def assess(user):
        prompts.append(user)
        return CourseAssessment(related_to_goal=related, readable=readable)

    async with subject(CourseAssessment=assess) as s:
        s.verify(material(kind=SourceType.COURSE), topic="biegun")
        verdict = await s.verdict()
    assert "residua" in prompts[0] and "biegun" not in prompts[0]  # judged against the goal, not one gap
    assert verdict["kind"] == ("odrzucony" if reason else "zaakceptowany")
    assert verdict["justification"] == reason


@pytest.mark.parametrize(
    "said, wrong, kind",
    [
        ("zaakceptowany", True, "wymaga uzupełnienia"),
        ("zaakceptowany", False, "zaakceptowany"),
        ("odrzucony", True, "odrzucony"),
        ("odrzucony", False, "odrzucony"),
    ],
)
async def test_refuted_calculation_takes_back_an_acceptance_and_nothing_else(subject, kb, said, wrong, kind):
    answer = ReviewAssessment(
        explains=True,
        verdict=said, justification="Powód.", equalities=[QuotedEquality(quote="2+2=5", left="2+2", right="5")]
    )
    async with subject(
        find_refuted=lambda equalities: equalities if wrong else [], ReviewAssessment=lambda user: answer
    ) as s:
        s.verify(material())
        verdict = await s.verdict()
    assert verdict["kind"] == kind
    assert ("2+2 = 5" in verdict["justification"]) is (kind == "wymaga uzupełnienia")
    assert kb.count(SUBJECT) == (1 if kind == "zaakceptowany" else 0)


@pytest.mark.parametrize("said", ["zaakceptowany", "wymaga uzupełnienia"])
async def test_external_material_that_explains_nothing_is_rejected(subject, kb, said):
    answer = ReviewAssessment(explains=False, verdict=said, justification="Materiał jest na temat.")
    async with subject(ReviewAssessment=lambda user: answer) as s:
        s.verify(material())
        verdict = await s.verdict()
    # Not "wymaga uzupełnienia": the Researcher would have to make the explanation up.
    assert (verdict["kind"], verdict["justification"]) == ("odrzucony", TEACHES_NOTHING)
    assert kb.count(SUBJECT) == 0


async def test_page_sent_by_two_sessions_is_assessed_twice_and_stored_once(subject, kb):
    topics = []

    def review(user):
        topics.append(user.split("Existing")[0])
        return ReviewAssessment(explains=True, verdict="zaakceptowany", justification="")

    async with subject(ReviewAssessment=review) as s:
        s.verify(material(), topic="residua")
        s.verify(material(), topic="szereg Laurenta")
        answers = await s.answers(4)
    first, second = (a.content["verdict"]["fragment_ids"] for a in (answers[1], answers[3]))
    assert first == second and kb.count(SUBJECT) == 1
    assert len(topics) == 2 and topics[0] != topics[1]


async def test_other_content_or_another_source_is_a_new_fragment(subject, kb):
    async with subject() as s:
        for value in (material("wersja 1"), material("wersja 2"), material("wersja 1", "src-2")):
            s.verify(value)
        await s.answers(6)
    assert kb.count(SUBJECT) == 3


async def test_withdrawn_material_does_not_come_back(subject, kb):
    async with subject() as s:
        s.verify(material())
        await s.verdict()
        KnowledgeBaseWriter(kb).withdraw(kb.fragments(SUBJECT)[0].id)
        s.verify(material())  # it was already on the list of another session
        assert (await s.answers(3))[-1].performative is P.REFUSE
    assert kb.fragments(SUBJECT) == []


async def test_external_material_is_compared_with_the_knowledge_base(subject, kb):
    fragment(kb, content="Residuum według wykładu")
    prompts = []
    llm_answer = ReviewAssessment(explains=True, verdict="zaakceptowany", justification="")
    async with subject(ReviewAssessment=lambda user: (prompts.append(user), llm_answer)[1]) as s:
        s.verify(material())
        await s.verdict()
    assert "Residuum według wykładu" in prompts[0]


@pytest.mark.parametrize("withdraw, outcome", [(True, "wycofany"), (False, "utrzymany")])
async def test_reported_fragment_is_withdrawn_or_kept(subject, kb, withdraw, outcome):
    saved = fragment(kb)
    prompts = []

    def reassess(user):
        prompts.append(user)
        return InconsistencyAssessment(withdraw=withdraw, justification="Sprawdzono.")

    async with subject(InconsistencyAssessment=reassess) as s:
        s.report(saved.id, "brak czynnika 2πi")
        agree, result = await s.answers(2)
    assert "brak czynnika 2πi" in prompts[0] and saved.content in prompts[0]
    assert agree.performative is P.AGREE
    assert (result.performative, result.gaia_protocol) == (P.INFORM, G.WYNIK_PONOWNEJ_WERYFIKACJI)
    assert (result.content["outcome"], result.content["justification"]) == (outcome, "Sprawdzono.")
    status = FragmentStatus.WITHDRAWN if withdraw else FragmentStatus.ACCEPTED
    assert kb.get(saved.id).status is status
    assert [v["justification"] for v in kb.verdict_history(SUBJECT)] == ["Sprawdzono."]


async def test_reports_that_cannot_be_checked_are_refused(subject, kb):
    saved, withdrawn, foreign = fragment(kb), fragment(kb), fragment(kb, subject="Algebra")
    KnowledgeBaseWriter(kb).withdraw(withdrawn.id)
    async with subject() as s:
        for fragment_id in ("nie-ma", withdrawn.id, foreign.id):
            s.report(fragment_id)
        s.report(saved.id, description=" ")
        s.send(G.ZGLOSZENIE_NIESPOJNOSCI, {})
        answers = await s.answers(5)
    assert {a.performative for a in answers} == {P.REFUSE}
    assert {kb.get(f.id).status for f in (saved, foreign)} == {FragmentStatus.ACCEPTED}


async def test_unreadable_materials_are_refused(subject):
    good = material().model_dump(mode="json")
    async with subject() as s:
        for content in ({}, {"material": {"bad": 1}, "goal": "x"}, {"material": good},
                        {"material": {**good, "source": ""}, "goal": "x"}):
            s.send(G.PRZEKAZANIE_MATERIALOW, content)
        assert {a.performative for a in await s.answers(4)} == {P.REFUSE}


async def test_model_failure_is_reported_and_the_actor_works_on(subject, kb):
    saved = fragment(kb)
    failures = ["ReviewAssessment"]

    def review(user):
        if failures:
            raise RuntimeError(failures.pop())
        return ReviewAssessment(explains=True, verdict="zaakceptowany", justification="")

    def broken(user):
        raise RuntimeError

    async with subject(ReviewAssessment=review, InconsistencyAssessment=broken) as s:
        s.verify(material())
        s.report(saved.id)
        s.verify(material())
        answers = await s.answers(6)
    acts = [(a.gaia_protocol, a.performative) for a in answers if a.performative is not P.AGREE]
    assert acts == [(G.WERDYKT, P.FAILURE), (G.WYNIK_PONOWNEJ_WERYFIKACJI, P.FAILURE), (G.WERDYKT, P.INFORM)]
    assert kb.get(saved.id).status is FragmentStatus.ACCEPTED


async def test_result_modulo_n_is_not_a_wrong_calculation(subject):
    answer = ReviewAssessment(
        explains=True, verdict="zaakceptowany", justification="",
        equalities=[{"quote": "3 + 4 = 2", "left": "3 + 4", "right": "2"}],
    )
    async with subject(find_refuted=lambda equalities: equalities, ReviewAssessment=lambda user: answer) as s:
        s.verify(material("Dodawanie modulo 5. Przykład: 3 + 4 = 2."))
        assert (await s.verdict())["kind"] == "zaakceptowany"


async def test_unreadable_knowledge_base_is_reported_instead_of_leaving_the_sender_waiting(subject, kb, monkeypatch):
    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    saved = fragment(kb)
    monkeypatch.setattr(kb, "fragments", locked)
    monkeypatch.setattr(kb, "get", locked)
    async with subject() as s:
        s.verify(material())
        s.report(saved.id)
        answers = await s.answers(2)
    assert [(a.gaia_protocol, a.performative, a.content["error"]) for a in answers] == [
        (G.WERDYKT, P.FAILURE, "OperationalError"),
        (G.WYNIK_PONOWNEJ_WERYFIKACJI, P.FAILURE, "OperationalError"),
    ]


@pytest.mark.parametrize("what", ["verification", "report"])
async def test_requests_do_not_interleave_and_the_model_does_not_block_the_event_loop(
    subject, kb, monkeypatch, what
):
    saved = [fragment(kb, content=content) for content in "ab"]
    tool, kb_threads = SlowTool(), set()
    for owner, names in (
        (kb, ("search", "fragments", "get")),
        (KnowledgeBaseWriter, ("add_fragment", "withdraw", "record_verdict")),
    ):
        for name in names:
            original = getattr(owner, name)
            monkeypatch.setattr(
                owner,
                name,
                lambda *a, _f=original, **k: (kb_threads.add(threading.current_thread()), _f(*a, **k))[1],
            )

    def slow(answer):
        return lambda user: (tool.wait(), answer)[1]

    async with subject(
        ReviewAssessment=slow(ReviewAssessment(explains=True, verdict="zaakceptowany", justification="")),
        InconsistencyAssessment=slow(InconsistencyAssessment(withdraw=True, justification="Błąd.")),
    ) as s:
        if what == "verification":
            first, second = s.verify(material("c", "1")), s.verify(material("d", "2"))
        else:
            first, second = (s.report(f.id) for f in saved)
        await wait_until(lambda: tool.started.is_set() and s.sender.received)
        assert len(s.sender.received) == 1  # the second request waits in the mailbox
        tool.release.set()
        answers = await s.answers(4)
    assert tool.released == [True, True]
    assert [a.in_reply_to for a in answers] == [first.reply_with] * 2 + [second.reply_with] * 2
    assert kb_threads == {threading.main_thread()}  # its connection is shared and reads take no lock
