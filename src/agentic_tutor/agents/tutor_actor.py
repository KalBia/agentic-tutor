"""Tutor as an actor: the NAUCZYCIEL and MENTOR roles over messages (Report B, 10.1.7 and 11.1).

PrzekazanieListyLuk starts NAUCZYCIEL, ZlecenieTrybuPytań starts MENTOR; a session has only
one of them. The rules of teaching live in :class:`~agentic_tutor.agents.tutor.TeachingPlan`.
"""

from __future__ import annotations

import logging

from agentic_tutor.acl import ACLMessage, GaiaProtocol, Performative
from agentic_tutor.agents.session_actor import MODEL_RETRY_PAUSES, SessionActor, call_model
from agentic_tutor.agents.tutor import NO_ANSWER_REASON, TeachingPlan, TutorAgent
from agentic_tutor.llm import error_name
from agentic_tutor.ontology import Fragment, Gap, LearningStep, Mode, SupplementRequest
from agentic_tutor.orchestrator import MessageRouter

logger = logging.getLogger(__name__)


class TutorActor(SessionActor):
    def __init__(
        self,
        name: str,
        router: MessageRouter,
        agent: TutorAgent,
        *,
        subject: str,
        student: str,
        researcher: str,
        supervisor: str,
        max_steps: int,
        pauses: tuple[float, ...] = MODEL_RETRY_PAUSES,
    ) -> None:
        super().__init__(name, router)
        self.agent = agent
        self.subject = subject
        self.student = student
        self.researcher = researcher
        self.supervisor = supervisor
        self.max_steps = max_steps
        self.pauses = pauses
        self.mode = Mode.NONE
        self._early_questions: list[ACLMessage] = []

    # -- messages ----------------------------------------------------------

    async def on_przekazanie_listy_luk(self, msg: ACLMessage) -> None:
        if self.closing is not None or self.mode is not Mode.NONE:  # an inform cannot be refused
            logger.info("%s ignores %s", self.name, msg.summary())
            return
        self._start(msg, lambda: self._teach(msg), agree=False)
        await self._enter(Mode.TUT)

    async def on_zlecenie_trybu_pytan(self, order: ACLMessage) -> None:
        if self.mode is Mode.TUT:
            self._refuse(order, "trwa nauka krok po kroku")
        elif self._take(order):
            self._send(order.reply(Performative.AGREE))  # closed only by ZamknięcieSesji
            await self._enter(Mode.MUT)

    async def on_pytanie(self, msg: ACLMessage) -> None:
        question = str(msg.content.get("question") or "").strip()
        if not question:
            self._refuse(msg, "puste pytanie")
        elif self.mode is Mode.TUT:
            self._refuse(msg, "sesja nie jest w trybie pytań")
        elif self.mode is Mode.NONE and self.closing is None:
            # The student knows the mode from WybórTrybu, so a question may overtake
            # ZlecenieTrybuPytań (10.4.2).
            self._early_questions.append(msg)
        else:
            self._start(msg, lambda: self._answer(msg, question), agree=False)

    async def on_zamkniecie_sesji(self, msg: ACLMessage) -> None:
        await super().on_zamkniecie_sesji(msg)
        await self._enter(self.mode)  # refuses the questions still waiting for the mode

    async def _enter(self, mode: Mode) -> None:
        self.mode = mode
        early, self._early_questions = self._early_questions, []
        for question in early:
            await self.on_pytanie(question)

    def _failed(self, order: ACLMessage, error: Exception) -> ACLMessage:
        content = {"error": error_name(error)}
        if order.gaia_protocol is GaiaProtocol.PYTANIE:
            # Not a KomunikatLuki, which would claim that a supplement has failed.
            return order.reply(Performative.FAILURE, content, gaia_protocol=GaiaProtocol.ODPOWIEDZ)
        return self.agent.scope_message(self.supervisor, content, Performative.FAILURE)

    # -- NAUCZYCIEL --------------------------------------------------------

    async def _teach(self, msg: ACLMessage) -> ACLMessage:
        plan = TeachingPlan([Gap.model_validate(gap) for gap in msg.content["gaps"]], max_steps=self.max_steps)
        while True:  # KROK*
            for gap in plan.to_announce():
                self._send(self.agent.gap_message(self.student, gap.topic, plan.reason(gap)))
            gap = plan.next_gap()
            if gap is None:
                return self.agent.scope_message(self.supervisor, {"gaps": plan.states()})
            fragments = await self._covering(gap)
            if not fragments:
                plan.give_up(gap)
                continue
            step = await self._prepare_step(gap, fragments, plan.gaps)
            if step is not None:
                await self._take_step(plan, gap, step)

    async def _covering(self, gap: Gap) -> list[Fragment]:
        """PrzygotowanieKroku, the coverage part, with UZUPEŁNIENIE when there is none."""
        fragments = self.agent.fragments_for_gap(self.subject, gap)
        if not fragments:
            request = SupplementRequest(subject=self.subject, topic=gap.topic, gap_id=gap.id)
            result = await self._supplement(self.researcher, request, self.agent.session_id)
            gap.fragment_ids = result.new_fragment_ids
            # Also after a failure: another session may have obtained the material (R8, D4), and
            # the Researcher does not send a known one again.
            fragments = self.agent.fragments_for_gap(self.subject, gap)
        return fragments

    async def _prepare_step(self, gap: Gap, fragments: list[Fragment], gaps: list[Gap]) -> LearningStep | None:
        """None when a source was withdrawn while the model was writing."""
        step = await call_model(self.agent.prepare_step, gap, fragments, gaps, pauses=self.pauses)
        return step if self.agent.all_accepted(step.sources) else None

    async def _take_step(self, plan: TeachingPlan, gap: Gap, step: LearningStep) -> None:
        """KrokNauki . KontrolaZrozumienia . DecyzjaOKolejnymKroku."""
        self._send(shown := self.agent.step_message(self.student, step))
        query = self.agent.control_query(self.student, step, shown.conversation_id)
        answer = await self._final_act(query)  # a refuse has no "answer", which means: repeat
        text = str(answer.content.get("answer") or "")
        decision, feedback = await call_model(self.agent.decide, step, text, pauses=self.pauses)
        plan.on_decision(gap, step, text, decision)
        self._send(self.agent.feedback_message(query, decision, feedback))

    # -- MENTOR ------------------------------------------------------------

    async def _answer(self, msg: ACLMessage, question: str) -> ACLMessage:
        answer = await self._prepare_answer(question, [])
        if answer is None:
            tried = self._fragment_ids(question, [])
            request = SupplementRequest(subject=self.subject, topic=question, question=question)
            result = await self._supplement(self.researcher, request, self.agent.session_id)
            # New ones may come from another session too, see _covering().
            if self._fragment_ids(question, result.new_fragment_ids) - tried:
                answer = await self._prepare_answer(question, result.new_fragment_ids)
        if answer is None:
            return self.agent.gap_message(self.student, question, NO_ANSWER_REASON, question=msg)
        return self.agent.answer_message(msg, *answer)

    def _fragment_ids(self, question: str, new: list[str]) -> set[str]:
        return {fragment.id for fragment in self.agent.fragments_for(self.subject, question, new)}

    async def _prepare_answer(self, question: str, new: list[str]) -> tuple[str, list[str]] | None:
        """PrzygotowanieOdpowiedzi; None when BWB does not cover the question."""
        while fragments := self.agent.fragments_for(self.subject, question, new):
            answer = await call_model(self.agent.answer, question, fragments, pauses=self.pauses)
            if answer is None or self.agent.all_accepted(answer[1]):
                return answer
            # A source was withdrawn in the meantime: once more, without it.
        return None
