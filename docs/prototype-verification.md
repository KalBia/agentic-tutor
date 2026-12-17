# Prototype verification against Report B (chapters 5 and 11)

## What was run

* Command: `uv run python -m prototype` from the repository root (also `--quiet`).
* When: 16 December 2026, on branch `docs/week1-verification`, after the fix of D2
  (the Reviewer's `agree`, see below). The log was first checked before that fix, when it
  had 29 messages; the table below is the new log.
* Result line: `RESULT: SUCCESS`, exit code 0; 31 logged messages, 13 of the 19 exchanges.
* Checked against: Report B (`docs/AASD_ZIN2.pdf`), chapter 5 "Model interakcji" (table of the
  19 exchanges), chapter 11.1 (mapping to FIPA-ACL acts and protocols), chapter 11.2
  (envelope fields and the example message), Appendix A (Table 2 and Table 3).

Method: every row below was read off the printed log and compared with the report text
itself. The prototype's own checks (`check_choreography`, `check_pairing`) compare the log with
a table written in `prototype.py`, so they were not used as evidence. The conversation-id
suffixes are random per run; the ones quoted here come from this run.

## Message log, one row per message

"Report row" is the chapter and the exchange name in the report's table. Verdict *conforms*
means: sender → receiver, acts, FIPA protocol and the conversation handling are what the
report row says. *Deviates* is explained in the last column.

| seq | Exch. | Sender → receiver | Act as logged (FIPA protocol) | Report row | Verdict |
|---|---|---|---|---|---|
| 1 | 1 | AgentStudenta → Nadzorca | StartSesji, `request` (fipa-request) | ch. 5 StartSesji; 11.1 StartSesji | conforms |
| 2 | 1 | Nadzorca → AgentStudenta | StartSesji, `agree` (fipa-request) | 11.1 StartSesji: request / (agree \| refuse) | conforms — same conversation as #1, in-reply-to = reply-with of #1 |
| 3 | 2 | Nadzorca → Researcher | ZlecenieUzupełnieniaBazy, `request` (fipa-request) | ch. 5 and 11.1 ZlecenieUzupełnieniaBazy | conforms (content note N5) |
| 4 | 2 | Researcher → Nadzorca | ZlecenieUzupełnieniaBazy, `agree` (fipa-request) | 11.1 ZlecenieUzupełnieniaBazy | conforms — paired with #3 |
| 5 | 3 | Researcher → AgentStudenta | ProśbaOMateriały, `query-ref` (fipa-query) | ch. 5 and 11.1 ProśbaOMateriały / PrzekazanieCeluiMateriałów | **deviates (D1):** conversation-id is the one of the order (#3) |
| 6 | 3 | AgentStudenta → Researcher | PrzekazanieCeluiMateriałów, `inform` (fipa-query) | same row: query-ref / inform | conforms as a reply to #5 (in-reply-to = reply-with of #5); inherits the conversation-id of D1 |
| 7 | 4 | Researcher → Reviewer | PrzekazanieMateriałów, `request` (fipa-request), course material | ch. 5 and 11.1 PrzekazanieMateriałów / Werdykt | conforms |
| 8 | 4 | Reviewer → Researcher | PrzekazanieMateriałów, `agree` (fipa-request) | 11.1: request / (agree \| refuse), inform | conforms — paired with #7 |
| 9 | 4 | Reviewer → Researcher | Werdykt, `inform` (fipa-request) | same row: "każdy werdykt … jest aktem inform" | conforms — in-reply-to = reply-with of #7 |
| 10 | 4 | Researcher → Reviewer | PrzekazanieMateriałów, `request` (fipa-request), external material | same row; ch. 6 BADACZ: (PrzekazanieMateriałów . Werdykt . …)* | conforms — same conversation-id as #7, as 11.2 asks |
| 11 | 4 | Reviewer → Researcher | PrzekazanieMateriałów, `agree` (fipa-request) | same row | conforms — paired with #10 |
| 12 | 4 | Reviewer → Researcher | Werdykt, `inform` (fipa-request) | same row | conforms — in-reply-to = reply-with of #10 |
| 13 | 5 | Researcher → Nadzorca | WynikUzupełnienia, `inform` (fipa-request) | 11.1 WynikUzupełnienia: inform (sukces), "domyka ZlecenieUzupełnieniaBazy" | conforms — in the order's conversation, in-reply-to = reply-with of #3 |
| 14 | 6 | Nadzorca → AgentStudenta | WybórTrybu (opcje), `query-ref` (fipa-query) | ch. 5 and 11.1 WybórTrybu | conforms — content lists TUT and MUT |
| 15 | 6 | AgentStudenta → Nadzorca | WybórTrybu (wybór), `inform` (fipa-query) | same row: query-ref / inform | conforms — paired with #14 |
| 16 | 7 | Nadzorca → Diagnostyk | ZlecenieDiagnozy, `request` (fipa-request) | ch. 5 and 11.1 ZlecenieDiagnozy | conforms (content note N6) |
| 17 | 7 | Diagnostyk → Nadzorca | ZlecenieDiagnozy, `agree` (fipa-request) | 11.1 ZlecenieDiagnozy: request / (agree \| refuse), inform | conforms — paired with #16 |
| 18 | 8 | Diagnostyk → AgentStudenta | WywiadDiagnostyczny (pytanie), `query-ref` (fipa-query) | ch. 5 and 11.1 WywiadDiagnostyczny ("wykonywany w pętli") | conforms — question 1 of 2 |
| 19 | 8 | AgentStudenta → Diagnostyk | WywiadDiagnostyczny (odpowiedź), `inform` (fipa-query) | same row: query-ref (pytanie) / inform (odp.) | conforms — paired with #18 |
| 20 | 8 | Diagnostyk → AgentStudenta | WywiadDiagnostyczny (pytanie), `query-ref` (fipa-query) | same row | conforms — second iteration, own conversation-id |
| 21 | 8 | AgentStudenta → Diagnostyk | WywiadDiagnostyczny (odpowiedź), `inform` (fipa-query) | same row | conforms — paired with #20 |
| 22 | 9 | Diagnostyk → Tutor | PrzekazanieListyLuk, `inform` (`single-act`) | ch. 5 and 11.1 PrzekazanieListyLuk ("pojedynczy akt") | conforms (note N3 on the protocol value) |
| 23 | 7 | Diagnostyk → Nadzorca | ZlecenieDiagnozy, `inform` (fipa-request) | 11.1 ZlecenieDiagnozy: "po wysłaniu PrzekazanieListyLuk Diagnostyk domyka rozmowę aktem inform" | conforms — sent after #22, in the order's conversation |
| 24 | 10 | Tutor → AgentStudenta | KrokNauki, `inform` (`single-act`) | ch. 5 and 11.1 KrokNauki ("pojedynczy akt") | conforms (note N3) — step with two BWB sources |
| 25 | 11 | Tutor → AgentStudenta | KontrolaZrozumienia (pytanie), `query-ref` (fipa-query) | ch. 5 and 11.1 KontrolaZrozumienia | conforms (note N4: same conversation-id as #24) |
| 26 | 11 | AgentStudenta → Tutor | KontrolaZrozumienia (odpowiedź), `inform` (fipa-query) | same row: query-ref (pytanie) / inform (odp.) | conforms — paired with #25 |
| 27 | 12 | Tutor → Nadzorca | ZgłoszenieOpanowaniaZakresu, `inform` (`single-act`) | ch. 5 and 11.1 ZgłoszenieOpanowaniaZakresu ("pojedynczy akt") | conforms (note N3) |
| 28 | 13 | Nadzorca → AgentStudenta | ZamknięcieSesji, `inform` (fipa-request) | 11.1 ZamknięcieSesji: "do studenta: inform przy sukcesie …; domyka StartSesji" | conforms — in the conversation of #1, in-reply-to = reply-with of #1 |
| 29 | 13 | Nadzorca → Researcher | ZamknięcieSesji, `cancel` (fipa-request) | 11.1 ZamknięcieSesji: "cancel dla rozmów rozpoczętych przez Nadzorcę (ZlecenieUzupełnieniaBazy, …)" | conforms (notes N1, N2) |
| 30 | 13 | Nadzorca → Diagnostyk | ZamknięcieSesji, `cancel` (fipa-request) | same row (ZlecenieDiagnozy) | conforms (notes N1, N2) |
| 31 | 13 | Nadzorca → Tutor | ZamknięcieSesji, `inform` (fipa-request) | same row: "inform dla pozostałych (np. Tutor w trybie TUT)" | conforms (note N1) |

**Outcome: 30 of the 31 messages conform; one deviates (#5, D1), and #6 inherits it.** The
second deviation found in the first check (D2, the missing `agree` before the Werdykt) is fixed.
The report's ZamknięcieSesji row names the student first and then BADACZ, DIAGNOSTYK and the
Tutor in that order (ch. 5 and Table 3, flows 30–33); the log has the same order.

Envelope (checked once for all 31 messages): every message carries `performative`,
`protocol`, `conversation-id`, `reply-with`, `language json` and `ontology bwb-nauka-v1`, in
the string form of the example message of 11.2. Every reply (15 messages) has the
conversation-id of the message it answers and an `in-reply-to` equal to that message's
`reply-with`, which is what 11.2 asks for.

## Deviations and open points

Each item says what the report states, what the log shows, and whether it is a bug.

### Deviation from the report text

**D1 — ProśbaOMateriały uses the conversation-id of the ZlecenieUzupełnieniaBazy order (#5, #6).**
Confirmed. Report: 11.2 defines `conversation-id` as the unique identifier of a conversation,
and ch. 5 lists ProśbaOMateriały / PrzekazanieCeluiMateriałów as its own exchange (Researcher →
AgentStudenta, FIPA-Query), separate from the order (Nadzorca → Researcher, FIPA-Request).
Log: #5 and #6 carry `s1-zlecenie-…`, the conversation of #3, #4, #13 and #29. Code:
`ResearcherActor.on_zlecenie_uzupelnienia_bazy` passes `order.conversation_id` on purpose
("in the order's conversation"), so it is a design choice, not an accident. It costs nothing
for the student, who only sees messages #5 and #6 of that conversation and so can still tell
the thread apart from `s1-wywiad-N`, `s1-tryb-…` and `s1-krok-…`. It does mean one
conversation-id covers two protocols (fipa-request and fipa-query) and three agents, which
11.2 does not describe. To confirm with the team; also listed as decision 8 in `docs/design.md`. Not changed.

**D2 — The Reviewer sent no `agree` before the Werdykt: fixed.** What was wrong: 11.1 maps
PrzekazanieMateriałów / Werdykt onto "request / (agree | refuse), inform", but the Reviewer
actor answered the `request` with the `inform` directly (29 messages; #8 and #10 of the old
log), unlike the Researcher and the Diagnostyk, which did send `agree`. `ReviewerActor` now
sends `agree` first and then the Werdykt; both carry the request's `reply_with` as
`in-reply-to` (#8, #9, #11, #12 of the new log). Because `Actor.ask` returned the first
reply, it got an optional `accept` filter so that the Researcher waits for the Werdykt and
treats the `agree` like any other message. The LangGraph session and `ReviewerAgent` are
unchanged.

### Points checked that conform, with a remark

**ZamknięcieSesji acts per receiver.** Confirmed as prescribed by 11.1: `inform` to the
student at *sukces* (#28; the row prescribes `failure` only at *porażka*), `cancel` to the
Researcher (#29) and the Diagnostyk (#30) because the Nadzorca opened their conversations
(ZlecenieUzupełnieniaBazy, ZlecenieDiagnozy), and `inform` to the Tutor (#31), which was
activated by PrzekazanieListyLuk and never ordered.

* **N1.** The Tutor's `inform` (#31) carries protocol `fipa-request` in a conversation
  (`s1-zamkniecie-…`) in which no request was ever sent. This is what the protocol column of
  11.1 says for the whole row, so the log follows the report; a real FIPA peer would find it
  odd. The report gives no protocol value for this case.
* **N2.** The two `cancel` messages (#29, #30) carry no `in-reply-to`. The report says
  nothing about it, so this is neither a conformity nor a deviation. Also per the report,
  both conversations were already closed on the happy path (#13 by WynikUzupełnienia, #23 by
  the final inform; 11.1: "Każda rozmowa FIPA-Request ma jawne zakończenie"), so the
  `cancel` arrives for a conversation that has ended. The report asks for exactly this
  (11.1 and Table 2 list ZamknięcieSesji on Nadzorca → Researcher and Nadzorca → Diagnostyk),
  and the log follows it; the tension is inside the report.
* **N3. `protocol = single-act`.** The log uses this value for the three one-way informs
  (#22, #24, #27). Report: the protocol column of 11.1 says "pojedynczy akt" for them, and
  11.2 names only `fipa-request` and `fipa-query` as protocol identifiers. `single-act` is
  the code's own identifier (`InteractionProtocol.SINGLE`), needed because the envelope
  requires the field. The report leaves the value open.
* **N4. KontrolaZrozumienia shares the conversation-id of its KrokNauki.** Confirmed: #24
  (`single-act`) and #25/#26 (`fipa-query`) share `s1-krok-…`. The report treats the two as
  separate exchanges and does not say whether they form one conversation. The pairing is
  unaffected: #25 has no `in-reply-to`, #26 answers #25. A design choice to confirm.
* **N5.** The content of the order (#3) is the subject and `new_session`, without the goal.
  Ch. 5 lists "nowa sesja, cel nauki" as input of ZlecenieUzupełnieniaBazy, but the same
  chapter says the student gives the goal "wyłącznie BADACZOWI (R2)", and the role schema of
  LOKAJ grants it no read access to celNauki. The log follows the role schema; the Researcher
  gets the goal in #6. The report is inconsistent here.
* **N6.** The content of ZlecenieDiagnozy (#16) is the subject only; ch. 5 lists "wybrany
  tryb TUT" as its input. The chosen mode is what triggers the order in the Nadzorca, it is
  not carried by the message. The content `activated: [Tutor]` of #23 is an addition of the
  code so that the Nadzorca knows who must receive ZamknięcieSesji; the report does not
  have it.

### The Tutor's feedback after a control answer is not a message

Confirmed, and it conforms to the report's message set. Ch. 5 lists for KontrolaZrozumienia
only `query-ref` (pytanie) / `inform` (odpowiedź), says the decision to repeat, deepen or
mark the gap as mastered "to aktywność NAUCZYCIELA", and Table 2 gives Tutor → AgentStudenta
only KomunikatLuki, KontrolaZrozumienia (pytanie), KrokNauki and Odpowiedź. In the prototype
the Tutor's decision and feedback text are kept in `TutorActor.decisions` and never sent.
This differs from the LangGraph session, where decision 2 of `docs/design.md` sends the
feedback as an `inform` in the KontrolaZrozumienia conversation. The two runtimes should
agree before the actors replace the graph; on the happy path the student of the prototype
is told nothing about the control answer except the closing message.

### Outside the FIPA envelope

* The name of the Gaia exchange (StartSesji, Werdykt, …) travels in the Python-only field
  `gaia_protocol`; `ACLMessage.render()` does not print it. The example message of 11.2 puts
  the type into the content (`"typ": "ZadanieUzupelnienia"`). The actor router dispatches on
  the Python field, so the log is complete, but two rendered messages in one conversation
  differ only by sender and content keys (for example #6 and #13). Relevant only once
  messages are serialised between processes.
* Instance names follow the example of 11.2 (`Tutor-s1`, `Researcher-s1`); the Reviewer is
  named by subject (`Reviewer-Analiza_zespolona`), as it is shared by the sessions of one
  subject.

## What the happy path does not exercise

Of the 19 exchanges (ch. 5 / 11.1), 13 are in the log. Not exercised:

| Exchange | Where it belongs |
|---|---|
| ŻądanieUzupełnienia | a gap or question without BWB coverage |
| KomunikatLuki | failed initial supplement (Nadzorca) or uncovered gap (Tutor) |
| Pytanie / Odpowiedź | MUT mode |
| ZgłoszenieNiespójności / WynikPonownejWeryfikacji | asynchronous, any time |
| ZakończenieSesji | the student ends the session early (neutral end) |
| ZlecenieTrybuPytań | MUT mode |

Of the 33 collaboration flows (Appendix A, Table 3), 21 are in the log: 1–7, 9–13, 16–19, 23
and 30–33. Not exercised: 8 KomunikatLuki (Nadzorca → AgentStudenta), 14 ŻądanieUzupełnienia
(Diagnostyk → Researcher), 15 WynikUzupełnienia (Researcher → Diagnostyk), 20
ŻądanieUzupełnienia (Tutor → Researcher), 21 WynikUzupełnienia (Researcher → Tutor), 22
KomunikatLuki (Tutor → AgentStudenta), 24 ZlecenieTrybuPytań, 25 Pytanie, 26 Odpowiedź, 27
ZgłoszenieNiespójności, 28 WynikPonownejWeryfikacji, 29 ZakończenieSesji. Flow 7
(WynikUzupełnienia to the Nadzorca) is covered; its two other receivers are not.

Not verified: the `refuse` and `failure` reply acts, which the report does not expect in a
normal session (11.1); a continued session (StartSesji with `new_session: false`); MUT mode.
