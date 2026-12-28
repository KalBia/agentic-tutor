#!/usr/bin/env python3
"""Runs guard_env.py the way Claude Code does. Run: python3 .claude/hooks/test_guard_env.py"""

import json
import pathlib
import subprocess
import sys

HOOK = pathlib.Path(__file__).with_name("guard_env.py")
BLOCKED, ALLOWED = 2, 0
CASES = [
    (BLOCKED, {"command": "cat .env"}),
    (BLOCKED, {"command": "source ./.env && echo $OPENAI_API_KEY"}),
    (BLOCKED, {"command": "grep KEY '/repo/.env'"}),
    (BLOCKED, {"command": "cat <.env"}),
    (BLOCKED, {"command": "head .env*"}),
    (BLOCKED, {"command": "cat .env.local"}),
    (BLOCKED, {"command": "diff .env.example .env"}),
    (BLOCKED, {"file_path": "/repo/.env"}),
    (BLOCKED, {"pattern": "KEY", "glob": ".env"}),
    (ALLOWED, {"command": "cat .env.example"}),
    (ALLOWED, {"command": "uv run pytest -q"}),
    (ALLOWED, {"command": "grep -rn 'process.env' web/src"}),
    (ALLOWED, {"command": "ls .venv .envrc"}),
    (ALLOWED, {"file_path": "/repo/README.md", "content": "copy .env.example to .env"}),
    (ALLOWED, {"pattern": r"\.env", "path": "/repo/docs"}),
]

failed = 0
for expected, tool_input in CASES:
    event = json.dumps({"tool_input": tool_input})
    code = subprocess.run([sys.executable, HOOK], input=event, text=True, capture_output=True, check=False).returncode
    if code != expected:
        failed += 1
        print(f"FAIL: exit code {code}, expected {expected}: {tool_input}")
print(f"{len(CASES) - failed} ok, {failed} failed")
sys.exit(1 if failed else 0)
