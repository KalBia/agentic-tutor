# AASD Tutor — web interface

React + TypeScript app (Vite) in which a student holds a whole tutoring session: a subject and a
goal, course files, checking of materials, the choice of the mode, the conversation, gaps, reports of
errors in sources and the end. Components: [Base UI](https://base-ui.com) with our own styles; the
approved look is in `docs/mockups/web-ui.html`.

## Run

The backend serves the API on `http://127.0.0.1:8000` (from the repository root):

```bash
uv sync --extra docs        # once; --extra docs enables PDF and PPTX materials
uv run agentic-tutor-web    # or: uv run python -m agentic_tutor.api
```

In development run the Vite dev server with hot reload (from `web/`, Node 22):

```bash
npm install
npm run dev                 # http://localhost:5173, /api is proxied to the backend
npm test                    # Vitest: the session reducer, search, texts, notes
npm run lint
```

Production-like: `npm run build` writes `web/dist`, which the backend serves at
`http://127.0.0.1:8000/`.

## Where things are

| File in `src/`                     | What it does                                                             |
| ---------------------------------- | ------------------------------------------------------------------------ |
| `protocol.ts`                      | types of the API, requests, the WebSocket connection                     |
| `session.ts`, `useSession.ts`      | state of a session as a pure reducer; its connection                     |
| `search.ts`                        | search without Polish letters, with other endings, initials and typos    |
| `markdown.ts`, `notes.ts`, `text.ts`, `wording.ts` | formulas of the model, the notes file, Polish texts      |
| `prefs.ts`                         | pins, archive, theme and colours, kept only in this browser              |
| `App.tsx`, `components/`           | pages and session screens                                                |

A session lives as long as its connection: after a reload or a lost connection it cannot be resumed,
but its goal and materials stay on the server.

## HTTP API

| Method | Path                       | Description                                                                       |
| ------ | -------------------------- | --------------------------------------------------------------------------------- |
| GET    | `/api/health`              | `{"status": "ok"}`                                                                |
| GET    | `/api/subjects`            | subjects with materials: `[{subject, goals: [{goal, last_used, achieved}]}]`      |
| GET    | `/api/materials?subject=…` | their sources: `[{source, type, added, withdrawn: "none" \| "some" \| "all"}]`    |
| POST   | `/api/materials`           | multipart field `files`; TXT, MD, PDF, PPTX, HTML; up to 20 files of 10 MB        |

`POST /api/materials` answers with one entry per file, in the order sent:

```json
{
  "files": [
    { "name": "wyklad.md", "status": "ok", "id": "plik-1a2b", "chunk_count": 3, "code": null, "error": null },
    { "name": "tablica.png", "status": "error", "id": null, "chunk_count": 0, "code": "unsupported_type", "error": "..." }
  ]
}
```

The `id` is used in `start_session`. Files wait in memory (the newest 200), so they are gone after a
restart of the server. A malformed request is answered with `422` / `400`, one larger than the limits
with `413` before it is read.

## WebSocket protocol

`WS /api/ws/session`. Every frame is a flat JSON object with a `type`; the models are in
`src/agentic_tutor/api/protocol.py`. One connection is one session. The agents speak on their own, so
messages come at any time. A question has an `id`, which its answer repeats.

Page → server:

| `type`                 | Fields                                 | Meaning                                                           |
| ---------------------- | -------------------------------------- | ----------------------------------------------------------------- |
| `start_session`        | `subject`, `goal`, `new`, `materials`  | first message; `new: false` continues a goal of `/api/subjects`   |
| `choose_mode`          | `id`, `mode`: `TUT` / `MUT`            | answer to `mode_query`                                            |
| `answer`               | `id`, `text`                           | to an interview or a control question; `null` = "I do not know"   |
| `question`             | `id`, `text`                           | a question of the student, only in MUT                            |
| `report_inconsistency` | `fragment_id`, `description`           | an error in a source that was shown                               |
| `end_session`          |                                        | the end on request                                                |
| `ping`                 |                                        | answered with `pong`                                              |

Server → page:

| `type`                 | Fields                              | Meaning                                                               |
| ---------------------- | ----------------------------------- | --------------------------------------------------------------------- |
| `session_started`      | `session_id`                        |                                                                       |
| `source_progress`      | `source`, `status`                  | `checking`, then `accepted` / `rejected` / `failed`                   |
| `mode_query`           | `id`                                | the materials are ready                                               |
| `interview_question`   | `id`, `text`, `number`, `of`        |                                                                       |
| `learning_step`        | `text`, `sources`: `[{id, source}]` |                                                                       |
| `control_question`     | `id`, `text`                        |                                                                       |
| `feedback`             | `decision`, `text`                  | `opanowana` / `pogłębienie` / `powtórzenie`                           |
| `answer`               | `id`, `text`, `sources`             | to `question`                                                         |
| `question_failed`      | `id`                                | a technical failure, not a gap                                        |
| `gap`                  | `topic`, `cause`, `id`              | KomunikatLuki: `goal` / `no_materials` / `step_limit` / `question`    |
| `inconsistency_result` | `fragment_id`, `outcome`, `text`    | `withdrawn` / `kept` / `refused` / `failed`                           |
| `session_closed`       | `termination`, `error`              | the last message; `error` is set after a technical failure            |
| `pong`                 |                                     |                                                                       |
| `error`                | `reason`, `detail`, `id`            | the frame was not accepted; the connection stays open                 |

The page must come from the same host as the API (`Origin`), because otherwise any web page could start
sessions on the student's computer. A lost connection ends the session.
