# AASD Tutor — web interface

React + TypeScript app (Vite). It uploads course materials to the backend and
holds the WebSocket connection of a tutor session. The tutor agents are not
connected yet: the chat panel only shows the session events and the server's
acknowledgements.

## Run

The backend serves the API on `http://127.0.0.1:8000` (from the repository root):

```bash
uv sync --extra docs        # once; --extra docs enables PDF materials
uv run agentic-tutor-web    # or: uv run python -m agentic_tutor.api
```

In development run the Vite dev server with hot reload (from `web/`):

```bash
npm install
npm run dev                 # http://localhost:5173, /api is proxied to the backend
```

Production-like: build once, then the backend serves the app itself at
`http://127.0.0.1:8000/`:

```bash
npm run build               # writes web/dist
npm run lint                # oxlint, as shipped by the Vite template
```

## HTTP API

| Method | Path              | Description                                                                 |
| ------ | ----------------- | --------------------------------------------------------------------------- |
| GET    | `/api/health`     | `{"status": "ok"}`                                                          |
| POST   | `/api/materials`  | multipart field `files` (several files); TXT, MD, PDF, PPTX, HTML; 10 MB per file |

`POST /api/materials` returns `200` with one entry per file, in the order sent:

```json
{
  "files": [
    { "name": "wyklad.md", "status": "ok", "chunk_count": 3, "error": null },
    { "name": "slajdy.png", "status": "error", "chunk_count": 0, "error": "unsupported file type ..." }
  ]
}
```

A file that cannot be parsed does not affect the other files. A malformed request
(missing `files` field, more than 20 files) is answered with `422` / `400`, a
request larger than the limits allow with `413` before it is read.

## WebSocket protocol

`WS /api/ws/session` (also proxied by the dev server). Every frame is a JSON
object `{"type": ..., "payload": {...}}`. One connection holds one session.
The models are defined in `src/agentic_tutor/api/messages.py` (backend) and
mirrored in `src/protocol.ts`.

Client → server:

| `type`          | `payload`                                        | Effect                                       |
| --------------- | ------------------------------------------------ | -------------------------------------------- |
| `start_session` | `{ "goal": string \| null, "materials": [...] }` | starts the session; answers `system`         |
| `message`       | `{ "text": "..." }` (non-blank)                  | answers `ack` with `seq` increased by one    |
| `ping`          | `{}`                                             | answers `pong`                               |

Server → client:

| `type`    | `payload`                                                     |
| --------- | ------------------------------------------------------------- |
| `system`  | `{ "event": "session_started", "session_id": "sesja-..." }`   |
| `ack`     | `{ "seq": 1, "echo": "<the text>" }`                          |
| `pong`    | `{}`                                                          |
| `error`   | `{ "reason": "...", "detail": "..." }`                        |

An invalid frame (`malformed_json`, `invalid_message`, `unknown_type`,
`binary_frame`, `session_not_started`, `session_already_started`) is answered
with `error` and **the socket stays open**. Every client frame gets exactly one
reply, in the order received; the app sends `start_session` once per connection
and pairs each `ack` (or `invalid_message` / `session_not_started` error) with
the oldest unanswered message.
