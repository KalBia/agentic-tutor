"""The Reviewer's calculation tool: what it refutes, what it leaves alone and what it never runs."""

import os
import subprocess
import sys
import time

import pytest

from agentic_tutor.tools import calculations
from agentic_tutor.tools.calculation_worker import is_refuted
from agentic_tutor.tools.calculations import Equality, find_refuted, in_ordinary_arithmetic


@pytest.mark.parametrize(
    "left, right",
    [
        ("2 + 2", "5"),
        ("exp(I*pi)", "1"),
        ("residue(1/(z**2 + 1), z, I)", "I/2"),
        ("2*pi*I*residue(exp(z)/z, z, 0)", "pi*I"),
        ("integrate(exp(-x**2), x, -oo, oo)", "pi"),
        ("integrate(x, (x, 0, 1))", "1"),
        ("limit(sin(x)/x, x, 0)", "0"),
        ("diff(x^3, x)", "2*x^2"),
        ("diff(sin(a*x), x)", "cos(a*x)"),
        ("summation(k, k, 1, n)", "n**2/2"),
        ("integrate(2*I*exp(I*t)/(2*exp(I*t) - 1), t, 0, 2*pi)", "pi*I"),
        ("diff(ln(x), x)", "1/x**2"),
        ("log(100)", "3"),
    ],
)
def test_false_calculations_are_refuted(left, right):
    assert is_refuted(left, right)


@pytest.mark.parametrize(
    "left, right",
    [
        # true
        ("residue(1/(z**2 + 1), z, I)", "-I/2"),
        ("diff(x**x, x)", "x**x*(log(x) + 1)"),
        ("integrate(x**n, x, 0, 1)", "1/(n + 1)"),
        # true for some values only: an equation, a circle, half of the real line, integers
        ("x**2", "x + 1"),
        ("conjugate(z)", "1/z"),
        ("sqrt(x**2)", "x"),
        ("diff(abs(x), x)", "1"),
        ("diff(x**2 - 8*x, x)", "0"),
        ("diff(x**2, x)", "x**2"),
        ("diff(cos(n*pi*x), x)", "-n*pi*sin(n*pi*x)"),
        ("diff(x*sqrt(x**2)*sqrt((x - 1)**2), x)", "2*x - 3*x**2"),
        # true, but SymPy itself calculates another value
        ("integrate(2*I*exp(I*t)/(2*exp(I*t) - 1), t, 0, 2*pi)", "2*pi*I"),
        ("integrate(ln(x)/(1 + x), x, 0, 1)", "-pi**2/12"),
        # over a circle, which the model writes with points of the plane as bounds
        ("integrate(1/(z**2 + 1), (z, I, I))", "pi"),
        ("integrate(1/(z**2 + 4), (z, 2*I - 1, 2*I + 1))", "pi/2"),
        ("2*pi*I*residue(1/(z**2 + 4), z, 2*I)", "pi/2"),
        # definitions and functions given elsewhere in the text
        ("integrate(1/(1 + x**2), x, -oo, oo)", "I"),
        ("diff(y, x)", "2*x*y"),
        ("diff(x*y, x)", "x*y"),
        ("diff(q, x)", "2*q"),
        ("diff(t*x, t)", "2*x"),
        ("residue(f*z, z, 0)", "f"),
        ("I", "integrate(1/(1 + x**2), x, -oo, oo)"),
        ("E", "5"),
        ("diff(y, x)", "2"),
        ("diff(y, x)", "y"),
        ("residue(f*z, z, 0)", "2"),
        # a matter of convention: names of constants, the base of a logarithm, degrees, branches,
        # one-sided limits, rounding, the constant of integration
        ("diff(e**x, x)", "e**x"),
        ("log(100)", "2"),
        ("diff(log(x), x)", "1/x"),
        ("diff(log(x), x)", "1/(x*ln(10))"),
        ("sin(30)", "1/2"),
        ("integrate(x**(1/3), x, -8, 0)", "-12"),
        ("22/7", "pi"),
        ("(-8)**(1/3)", "-2"),
        ("log(-1)", "3*pi*I"),
        ("limit(abs(x)/x, x, 0)", "0"),
        ("1/3", "0.33"),
        ("integrate(2*x, x)", "x**2 + 1"),
        # no value
        ("1/0", "5"),
        ("integrate(1/x, x, 0, 1)", "5"),
        ("integrate(exp(sin(x)), x, 0, 1)", "5"),
    ],
)
def test_true_and_undecidable_equalities_are_not_refuted(left, right):
    assert not is_refuted(left, right)


@pytest.mark.parametrize(
    "code",
    [
        "__import__('os').mkdir('{path}')",
        "exec(\"import os; os.mkdir('{path}')\")",
        "(lambda: open('{path}', 'w'))()",
        "[open('{path}', 'w') for x in (1,)][0]",
        "sin(open('{path}', 'w'))",
        "diff(x, x, evaluate=open('{path}', 'w'))",
    ],
)
def test_text_is_never_run_as_code(tmp_path, code):
    target = tmp_path / "created"
    assert not is_refuted(code.format(path=target), "1")
    assert not target.exists()


@pytest.mark.parametrize(
    "text",
    ["W arytmetyce modulo 5: 3 + 4 = 2.", "$3 + 4 \\equiv 2 \\pmod{5}$", "3 + 4 ≡ 2", "W ciele Z_5 mamy 3 + 4 = 2.",
     "W systemie dwójkowym 1 + 1 = 10.", "$1_2 + 1_2 = 10_2$", "(1)₂ + (1)₂ = (10)₂", "Algebra Boole'a: 1 + 1 = 1"],
)
def test_other_arithmetic_is_not_checked_as_ordinary(text):
    derivative = Equality(left="diff(x**2, x)", right="3*x")
    assert in_ordinary_arithmetic([Equality(left="3 + 4", right="2"), derivative], text) == [derivative]


@pytest.mark.parametrize("text", ["Moduł liczby zespolonej: 3 + 4 = 2", "$x_2 = 3 + 4 = 2$", "Model: 3 + 4 = 2",
                                  "Punkt $z_0$, $z_{1} = 3 + 4 = 2$", "z₂ = 3 + 4 = 2"])
def test_ordinary_arithmetic_is_still_checked(text):
    wrong = Equality(left="3 + 4", right="2")
    assert in_ordinary_arithmetic([wrong], text) == [wrong]


TRUE, FALSE = Equality(left="2+2", right="4"), Equality(left="2+2", right="5")


def test_child_process_is_stopped_and_its_first_results_are_used():
    endless = Equality(left="9**9**9**9", right="1")
    begin = time.monotonic()
    assert find_refuted([TRUE, FALSE, endless, FALSE], timeout=3) == [FALSE]
    assert time.monotonic() - begin < 10


@pytest.mark.skipif(sys.platform != "linux", reason="needs RLIMIT_AS")
def test_calculations_are_checked_under_a_lower_memory_limit_of_the_system(monkeypatch):
    import resource

    low, run = 800 * 1024**2, subprocess.run
    monkeypatch.setattr(
        calculations.subprocess,
        "run",
        lambda *args, **options: run(
            *args, **options, preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_AS, (low, low))
        ),
    )
    assert find_refuted([TRUE, FALSE]) == [FALSE]


def test_child_process_gets_neither_our_environment_nor_long_input(monkeypatch):
    seen = {}

    def run(command, **options):
        seen.update(options, command=command)
        raise OSError

    monkeypatch.setattr(calculations.subprocess, "run", run)
    monkeypatch.setitem(os.environ, "SOME_API_KEY", "secret")
    long = Equality(left="1+" * 200 + "1", right="1")
    assert find_refuted([long]) == [] and not seen
    assert find_refuted([long, *[Equality(left="1", right="2")] * 9]) == []  # no checker, no verdict changed
    assert "SOME_API_KEY" not in seen["env"] and "-I" in seen["command"]
    assert seen["input"].count(b'"1", "2"') == calculations.MAX_EQUALITIES
