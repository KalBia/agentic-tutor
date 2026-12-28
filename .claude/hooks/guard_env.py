#!/usr/bin/env python3
"""PreToolUse hook: blocks tool calls that name an env file with secrets (.env, .env.local, ...).

.env.example is allowed. After a change run: python3 .claude/hooks/test_guard_env.py
"""

import json
import re
import sys

SECRET_ENV_FILE = re.compile(r"(?<![\w-])\.env(?!\w)(?!\.example\b)")
# File contents (Write, Edit) and the Grep pattern are left out: they may mention .env.
CHECKED_FIELDS = ("command", "file_path", "path", "glob")


def names_secret_env_file(tool_input: dict) -> bool:
    return any(SECRET_ENV_FILE.search(str(tool_input.get(field, ""))) for field in CHECKED_FIELDS)


if __name__ == "__main__":
    if names_secret_env_file(json.load(sys.stdin).get("tool_input", {})):
        print(
            "BLOCKED: Claude never touches .env, it holds API keys. To see the address and model use the "
            "command from .claude/CLAUDE.md. If the file has to change, ask the user to do it. "
            "If this was only a mention (e.g. a commit message), write 'env file' instead.",
            file=sys.stderr,
        )
        sys.exit(2)  # the only exit code that blocks the call
