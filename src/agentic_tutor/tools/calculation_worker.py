"""Child process of :mod:`agentic_tutor.tools.calculations`: tries to refute equalities with SymPy.

The equalities come from a model that has read web pages, so they are untrusted.
``sympify()`` and ``parse_expr()`` use ``eval``; here only the syntax listed below is
translated into SymPy objects, and anything else is an error. The process limits its own
memory, the parent limits its time.

Reads a JSON list of ``[left, right]`` and prints one line per pair, as soon as it is known.
Run as a file, so it must import nothing but the standard library and SymPy.
"""


import ast
import itertools
import json
import sys

import sympy as sp

MEMORY_LIMIT = 1024**3  # bytes
TOLERANCE = sp.Float("1e-9")
ROUNDING = sp.Float("0.01")  # exp(10) = 22026 and 22/7 = pi are approximations, not errors

CONSTANTS = {"pi": sp.pi, "E": sp.E, "I": sp.I, "oo": sp.oo}
FUNCTIONS = {
    "asin": sp.asin, "acos": sp.acos, "atan": sp.atan,
    "sinh": sp.sinh, "cosh": sp.cosh, "tanh": sp.tanh,
    "exp": sp.exp, "abs": sp.Abs, "Abs": sp.Abs,
    "re": sp.re, "im": sp.im, "conjugate": sp.conjugate, "factorial": sp.factorial,
}  # fmt: skip
TRIGONOMETRIC = {"sin": sp.sin, "cos": sp.cos, "tan": sp.tan, "cot": sp.cot}
OPERATORS = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
}
FUNCTION_NAMES = frozenset("fghuvwyFGHUVWY")
"""Names that usually mean a function of the variable given elsewhere in the text, so that
``diff(y, x)`` is not 0."""
R = sp.Rational
SAMPLES = [  # an equality may be true only for integers, only between 0 and 1, only for negative numbers...
    R(2), R(3), R(5), R(7, 5), R(1, 3), R(-3, 4), R(1, 2) + sp.I / 3, R(-6, 5) + 2 * sp.I,
]  # fmt: skip


class CannotCheck(ValueError):
    """The equality is outside of what can be refuted with certainty."""


class Side:
    """One side of an equality: its value, the names it depends on and whether it calculates.

    ``numeric`` leaves integrals and sums for a numerical method, ``log_base`` is what the
    author may have meant by "log".
    """

    def __init__(self, text: str, *, numeric: bool, log_base: sp.Expr) -> None:
        self.names: set[str] = set()
        self.calculates = False
        self.numeric = numeric
        self.log_base = log_base
        tree = ast.parse(text.strip().replace("^", "**"), mode="eval").body
        self.is_name = isinstance(tree, ast.Name) and tree.id != "pi"
        self.value = self._build(tree, frozenset())
        unfinished = (sp.Limit, sp.Derivative) if numeric else (sp.Limit, sp.Derivative, sp.Integral, sp.Sum)
        if self.value.has(*unfinished):
            raise CannotCheck("SymPy cannot calculate it")

    def _build(self, node: ast.expr, bound: frozenset[str]) -> sp.Expr:
        match node:
            case ast.Constant(value=int() as number) if not isinstance(number, bool):
                return sp.Integer(number)
            case ast.Name(id=name):
                if name in CONSTANTS:
                    return CONSTANTS[name]
                if name not in bound:
                    if name in ("e", "i", "j"):
                        raise CannotCheck("a constant or a variable?")
                    self.names.add(name)
                return sp.Symbol(name)
            case ast.UnaryOp(op=ast.USub(), operand=operand):
                return -self._build(operand, bound)
            case ast.UnaryOp(op=ast.UAdd(), operand=operand):
                return self._build(operand, bound)
            case ast.BinOp(left=left, op=ast.Pow(), right=right):
                return self._power(self._build(left, bound), self._build(right, bound), bound)
            case ast.BinOp(left=left, op=op, right=right) if type(op) in OPERATORS:
                return OPERATORS[type(op)](self._build(left, bound), self._build(right, bound))
            case ast.Call(func=ast.Name(id=name), args=args, keywords=[]):
                return self._call(name, args, bound)
        raise CannotCheck(f"not allowed: {type(node).__name__}")  # also decimal fractions: rounding

    def _power(self, base: sp.Expr, exponent: sp.Expr, bound: frozenset[str]) -> sp.Expr:
        if not exponent.is_integer:
            self._require_one_value(base)
            # The same for x**(1/3) under an integral or a limit: x may be negative there.
            if exponent.is_Rational and exponent.q % 2 and bound & {s.name for s in base.free_symbols}:
                raise CannotCheck("more than one value")
        return base**exponent

    def _call(self, name: str, args: list[ast.expr], bound: frozenset[str]) -> sp.Expr:
        if len(args) == 1:
            argument = self._build(args[0], bound)
            if name in TRIGONOMETRIC:
                if argument.is_Rational and argument != 0:
                    raise CannotCheck("radians or degrees?")
                return TRIGONOMETRIC[name](argument)
            if name in ("sqrt", "log", "ln"):
                self._require_one_value(argument)
                if name == "sqrt":
                    return sp.sqrt(argument)
                return sp.log(argument) if name == "ln" else sp.log(argument, self.log_base)
            if name in FUNCTIONS:
                return FUNCTIONS[name](argument)
            raise CannotCheck(f"not allowed: {name}")

        # Calculations: the expression, the variable and the bounds or the point.
        if len(args) == 2 and isinstance(args[1], ast.Tuple):  # SymPy's own integrate(f, (x, a, b))
            args = [args[0], *args[1].elts]
        if len(args) < 2 or not isinstance(args[1], ast.Name) or args[1].id in CONSTANTS:
            raise CannotCheck(f"not allowed: {name} with {len(args)} arguments")
        self.calculates = True
        variable = sp.Symbol(args[1].id)
        differentiates = name == "diff" and len(args) == 2
        expression = self._build(args[0], bound if differentiates else bound | {variable.name})
        self._require_known_function(expression, variable)
        if differentiates:
            return sp.diff(expression, variable)
        rest = [self._build(arg, bound) for arg in args[2:]]
        match name, rest:
            case "limit", [point]:
                # From both sides; SymPy takes the right-hand limit by default.
                return sp.limit(expression, variable, point, "+-" if point.is_finite else "+")
            case "residue", [point]:
                return sp.residue(expression, variable, point)
            case "integrate", [lower, upper]:  # never indefinite: the constant would differ
                if lower.is_extended_real is False or upper.is_extended_real is False:
                    # Usually an integral over a closed curve, which has no bounds to write down.
                    raise CannotCheck("over which curve?")
                return (sp.Integral if self.numeric else sp.integrate)(expression, (variable, lower, upper))
            case "summation", [lower, upper]:
                return (sp.Sum if self.numeric else sp.summation)(expression, (variable, lower, upper))
        raise CannotCheck(f"not allowed: {name} with {len(args)} arguments")

    @staticmethod
    def _require_one_value(argument: sp.Expr) -> None:
        """Roots and logarithms of other numbers depend on the chosen branch: the cube root
        of -8 is -2 for a student of calculus and 1 + sqrt(3)*I for SymPy."""
        if argument.is_number and not argument.is_nonnegative:
            raise CannotCheck("more than one value")

    @staticmethod
    def _require_known_function(expression: sp.Expr, variable: sp.Symbol) -> None:
        names = {symbol.name for symbol in expression.free_symbols}
        others = names - {variable.name}
        functions = FUNCTION_NAMES | set("xyzrs") if variable.name == "t" else FUNCTION_NAMES
        if (names and variable.name not in names) or others & functions:
            raise CannotCheck("a function given elsewhere?")


def is_refuted(left: str, right: str) -> bool:
    """True only when the equality is certainly false; False says nothing."""
    texts = left + right
    log_bases = (sp.E, sp.Integer(10)) if "log" in texts else (sp.E,)
    # Some integrals of SymPy are wrong, also typical ones for this subject: the integral of
    # 2*I*exp(I*t)/(2*exp(I*t) - 1) over a circle is 2*pi*I and not 0.
    methods = (False, True) if "integrate" in texts or "summation" in texts else (False,)
    try:
        return all(
            _differs(*(Side(text, numeric=numeric, log_base=log_base) for text in (left, right)))
            for numeric, log_base in itertools.product(methods, log_bases)
        )
    except Exception:  # noqa: BLE001 - whatever SymPy cannot do is not refuted
        return False


def _differs(left: Side, right: Side) -> bool:
    if left.is_name or right.is_name:  # a definition, e.g. of an integral called I
        return False
    if left.names != right.names:  # a definition or an equation such as f'(x) = 0
        return False
    if not left.names:
        return _far_apart(left.value, right.value, ROUNDING) is True
    if not (left.calculates or right.calculates):
        # x**2 = x + 1 is an equation to solve and conjugate(z) = 1/z holds on a circle.
        return False
    found = False
    for shift in range(len(SAMPLES)):
        point = {
            sp.Symbol(name): SAMPLES[(shift + i) % len(SAMPLES)] for i, name in enumerate(sorted(left.names))
        }
        far_apart = _far_apart_at(point, left.value, right.value)
        if far_apart is False:
            return False  # true for some values: a condition we do not know
        found = found or far_apart is True
    return found


def _far_apart_at(point: dict[sp.Symbol, sp.Expr], left: sp.Expr, right: sp.Expr) -> bool | None:
    try:
        return _far_apart(left.subs(point), right.subs(point), TOLERANCE)
    except Exception:  # noqa: BLE001 - no value at this point
        return None


def _far_apart(left: sp.Expr, right: sp.Expr, tolerance: sp.Float) -> bool | None:
    """None when one of the values cannot be calculated."""
    a, b = left.evalf(), right.evalf()
    if not all(value.is_number and value.is_finite for value in (a, b)):
        return None
    return bool(abs(a - b) > tolerance * max(sp.Integer(1), abs(a), abs(b)))


def limit_memory() -> None:
    try:
        import resource

        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        limit = MEMORY_LIMIT if hard == resource.RLIM_INFINITY else min(hard, MEMORY_LIMIT)
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except (ImportError, OSError, ValueError):  # Windows, some versions of macOS: only the time is limited
        pass


def main() -> None:
    limit_memory()
    for left, right in json.load(sys.stdin):
        print("refuted" if is_refuted(left, right) else "-", flush=True)


if __name__ == "__main__":
    main()
