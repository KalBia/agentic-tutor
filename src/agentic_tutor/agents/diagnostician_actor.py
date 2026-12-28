"""Diagnostyk as an actor: the DIAGNOSTYK role over messages (Report B, 10.1.6 and 11.1).

ZlecenieDiagnozy is answered with ``agree``. The diagnosis ends with PrzekazanieListyLuk to
the Tutor and then the final ``inform`` to the Nadzorca, or with ``failure`` and no list.
"""

from __future__ import annotations

from agentic_tutor.acl import (
    ACLMessage,
    GaiaProtocol,
    InteractionProtocol,
    Performative,
    new_conversation_id,
)
from agentic_tutor.agents.diagnostician import DiagnosticianAgent
from agentic_tutor.agents.session_actor import MODEL_RETRY_PAUSES, SessionActor, call_model
from agentic_tutor.ontology import Gap, InterviewItem, LearningGoal, SupplementRequest
from agentic_tutor.orchestrator import MessageRouter


class DiagnosticianActor(SessionActor):
    def __init__(
        self,
        name: str,
        router: MessageRouter,
        agent: DiagnosticianAgent,
        *,
        subject: str,
        student: str,
        researcher: str,
        tutor: str,
        goal: LearningGoal,
        pauses: tuple[float, ...] = MODEL_RETRY_PAUSES,
    ) -> None:
        super().__init__(name, router)
        self.agent = agent
        self.subject = subject
        self.student = student
        self.researcher = researcher
        self.tutor = tutor
        self.goal = goal
        self.pauses = pauses

    async def on_zlecenie_diagnozy(self, order: ACLMessage) -> None:
        self._start(order, lambda: self._diagnose(order))

    async def _diagnose(self, order: ACLMessage) -> ACLMessage:
        goal = self.goal.text
        interview = await self._interview(goal)
        gaps = await call_model(self.agent.determine_gaps, goal, interview, pauses=self.pauses)
        for gap in gaps:
            await self._check_coverage(gap, goal)
        self._hand_over(self.agent.gap_list_message(self.tutor, gaps))
        return order.reply(Performative.INFORM, {"done": True, "gaps": len(gaps)})

    async def _interview(self, goal: str) -> list[InterviewItem]:
        context = self.agent.interview_context(self.subject, goal)
        questions = await call_model(self.agent.prepare_interview, goal, context, pauses=self.pauses)
        interview = []
        for number, question in enumerate(questions, start=1):
            query = ACLMessage(
                performative=Performative.QUERY_REF,
                sender=self.name,
                receiver=self.student,
                protocol=InteractionProtocol.FIPA_QUERY,
                gaia_protocol=GaiaProtocol.WYWIAD_DIAGNOSTYCZNY,
                conversation_id=new_conversation_id(self.agent.session_id, "wywiad"),
                content={"question": question, "number": number, "of": len(questions)},
            )
            answer = await self._final_act(query)  # a refuse has no "answer": the student does not know
            item = InterviewItem(question=question, answer=str(answer.content.get("answer") or ""))
            item.analysis = await call_model(self.agent.analyze_answer, goal, item, pauses=self.pauses)
            interview.append(item)
        return interview

    async def _check_coverage(self, gap: Gap, goal: str) -> None:
        """POKRYCIE: SprawdzeniePokryciaBWB . [ŻądanieUzupełnienia . WynikUzupełnienia]."""
        covering = self.agent.check_coverage(self.subject, gap)
        if covering:
            self.agent.update_gap(gap, [fragment.id for fragment in covering])
            return
        request = SupplementRequest(subject=self.subject, goal=goal, topic=gap.topic, gap_id=gap.id)
        result = await self._supplement(self.researcher, request, self.agent.session_id)
        # After a failure too: another session may have obtained the material meanwhile (R8, D4),
        # and the Researcher does not send a known one again.
        found = result.new_fragment_ids or [f.id for f in self.agent.check_coverage(self.subject, gap)]
        self.agent.update_gap(gap, found or None)
