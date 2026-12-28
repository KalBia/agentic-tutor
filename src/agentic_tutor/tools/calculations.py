"""Checks of calculations with SymPy, the calculation tool of the Reviewer and the Tutor (Report B, 10.2).

It can only refute: an equality that is not refuted may be true, or outside of what SymPy
can decide. The work is done by a child process (:mod:`.calculation_worker`), because SymPy
may need any amount of time and memory for a short expression.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel

MAX_EQUALITIES = 5
MAX_LENGTH = 300  # characters of one side
TIMEOUT = 20.0  # seconds for all equalities of a material

#: For the prompts of the agents whose calculations are checked.
SYNTAX = """\
+ - * / **, explicit multiplication, pi, E,
I (imaginary unit), oo, sqrt, exp, ln, log (base 10), sin, cos, ... (radians),
diff(f, x), limit(f, x, a), residue(f, z, a), integrate(f, x, a, b) with bounds,
summation(f, k, a, b).
Only ordinary arithmetic in base ten: leave out results modulo n, numbers in other bases and
Boolean algebra."""

_WORKER = Path(__file__).with_name("calculation_worker.py")

logger = logging.getLogger(__name__)


class Equality(BaseModel):
    left: str
    right: str

    def __str__(self) -> str:
        return f"{self.left} = {self.right}"


# "moduł liczby zespolonej" is an absolute value and z_0 or z₂ is a point, so they must not match.
_OTHER_ARITHMETIC = re.compile(
    r"\bmod(?:ulo)?\b|[≡⊕]|\d\)?(?:₂|₈|₁₆)|\\[bp]mod\b|\\equiv\b|\\oplus\b|przystaj|kongruen|\bcongruen|modularn"
    r"|\breszt\w* z dzielenia|binarn|dwójkow|ósemkow|szesnastkow|\bbinary\b|\bhexadecimal\b|\boctal\b"
    r"|\bbool|[ℤ]_|(?-i:\bZ_\{?\w)|\d\)?_\{?\(?(?:2|8|16)\b|\b0[bx][0-9a-f]",
    re.IGNORECASE,
)
_CALCULUS = re.compile(r"\b(?:diff|limit|residue|integrate)\s*\(")


def in_ordinary_arithmetic(equalities: Sequence[Equality], text: str) -> list[Equality]:
    """Without those that may be true only modulo n or in another base: 3 + 4 = 2, 1 + 1 = 10.

    ``text`` is the whole text they come from, because "modulo 5" often stands at its beginning.
    """
    if not _OTHER_ARITHMETIC.search(text):
        return list(equalities)
    return [e for e in equalities if _CALCULUS.search(e.left + " " + e.right)]


def find_refuted(equalities: list[Equality], *, timeout: float = TIMEOUT) -> list[Equality]:
    """The equalities that are certainly false. Blocks for up to ``timeout`` seconds."""
    checked = [e for e in equalities if max(len(e.left), len(e.right)) <= MAX_LENGTH][:MAX_EQUALITIES]
    if not checked:
        return []
    try:
        done = subprocess.run(
            [sys.executable, "-I", str(_WORKER)],
            input=json.dumps([[e.left, e.right] for e in checked]).encode(),
            capture_output=True,
            timeout=timeout,
            check=False,
            env={},  # ours holds the keys of the model API
        )
        output = done.stdout
        if done.returncode:
            logger.warning("Checking calculations failed: %s", done.stderr.decode(errors="replace")[-300:])
    except subprocess.TimeoutExpired as error:
        logger.warning("Checking calculations took more than %s s", timeout)
        output = error.stdout or b""  # what was decided before the time ran out
    except OSError as error:
        logger.warning("Checking calculations is not possible: %s", type(error).__name__)
        return []
    return [e for e, line in zip(checked, output.decode().splitlines()) if line == "refuted"]
