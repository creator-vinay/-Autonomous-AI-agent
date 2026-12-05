"""Safe calculator: evaluates arithmetic WITHOUT eval().

The expression is parsed into a Python AST and only a small whitelist of node types is
evaluated: numbers, + - * / **, unary +/-, parentheses, and abs/round/min/max. Anything
else (names, attributes, imports, strings, lambdas, comprehensions ...) is rejected, so
text like "__import__('os').system('...')" can never run.

Manual run (no API calls):
    python -m agent.calculator "(593 - 117) / 117 * 100"
"""

import ast
import math
import operator
import sys
import time
from collections.abc import Callable

from agent.models import ToolName, ToolResult

MAX_EXPRESSION_CHARS = 200
MAX_NODES = 100
MAX_EXPONENT = 10
RESULT_DECIMALS = 10

_BINARY_OPS: dict[type, Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type, Callable[[float], float]] = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCTIONS: dict[str, Callable[..., float]] = {"abs": abs, "round": round, "min": min, "max": max}


class CalculationError(Exception):
    """error_type is InvalidExpressionError (bad input) or MathError (e.g. division by zero)."""

    def __init__(self, message: str, error_type: str = "InvalidExpressionError"):
        super().__init__(message)
        self.error_type = error_type


def _parse(expression: object) -> ast.Expression:
    if not isinstance(expression, str) or not expression.strip():
        raise CalculationError("expression is empty")
    expression = expression.strip()
    if len(expression) > MAX_EXPRESSION_CHARS:
        raise CalculationError(f"expression is too long ({len(expression)} > {MAX_EXPRESSION_CHARS} chars)")
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError, RecursionError) as exc:
        hint = " (write numbers without commas, e.g. 1088 not 1,088)" if "," in expression else ""
        raise CalculationError(f"not a valid arithmetic expression{hint}: {exc.__class__.__name__}") from None
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise CalculationError(f"expression is too complex (more than {MAX_NODES} parts)")
    return tree


def _evaluate(node: ast.AST, variables: dict[str, float]) -> float:
    if isinstance(node, ast.Expression):
        return _evaluate(node.body, variables)

    if isinstance(node, ast.Constant):
        # type() not isinstance(): True/False are ints in Python and must be rejected.
        if type(node.value) not in (int, float):
            raise CalculationError(f"only numbers are allowed, got {node.value!r}")
        return float(node.value)

    if isinstance(node, ast.Name):
        if node.id not in variables:
            raise CalculationError(f"unknown name {node.id!r}")
        return float(variables[node.id])

    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY_OPS:
        left, right = _evaluate(node.left, variables), _evaluate(node.right, variables)
        if isinstance(node.op, ast.Div) and right == 0:
            raise CalculationError("division by zero", "MathError")
        if isinstance(node.op, ast.Pow) and abs(right) > MAX_EXPONENT:
            raise CalculationError(f"exponent {right:g} is too large (max {MAX_EXPONENT})", "MathError")
        return _BINARY_OPS[type(node.op)](left, right)

    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_evaluate(node.operand, variables))

    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in _FUNCTIONS and not node.keywords and node.args):
        args = [_evaluate(arg, variables) for arg in node.args]
        if node.func.id == "round":
            if len(args) > 2 or (len(args) == 2 and not args[1].is_integer()):
                raise CalculationError("round() takes a number and optional whole number of digits")
            return round(args[0], int(args[1])) if len(args) == 2 else float(round(args[0]))
        if node.func.id == "abs" and len(args) != 1:
            raise CalculationError("abs() takes exactly one number")
        if node.func.id in ("min", "max") and len(args) < 2:
            raise CalculationError(f"{node.func.id}() needs at least two numbers")
        return float(_FUNCTIONS[node.func.id](*args))

    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitXor):
        raise CalculationError("'^' is not a power operator here; use ** (e.g. 2 ** 3)")
    raise CalculationError(f"'{type(node).__name__}' is not allowed in a calculation")


def safe_eval(expression: str, variables: dict[str, float] | None = None) -> float:
    """Evaluate arithmetic safely. Raises CalculationError for anything not allowed."""
    tree = _parse(expression)
    try:
        result = _evaluate(tree, variables or {})
    except (OverflowError, RecursionError):
        raise CalculationError("number too large", "MathError") from None
    if not math.isfinite(result):
        raise CalculationError("result is not a finite number", "MathError")
    return round(result, RESULT_DECIMALS)


def literal_numbers(expression: str) -> list[float]:
    """Numbers written directly in the expression (used to stop invented numbers)."""
    return [float(n.value) for n in ast.walk(_parse(expression))
            if isinstance(n, ast.Constant) and type(n.value) in (int, float)]


def names_used(expression: str) -> set[str]:
    return {n.id for n in ast.walk(_parse(expression)) if isinstance(n, ast.Name) and n.id not in _FUNCTIONS}


def substitute(expression: str, variables: dict[str, float]) -> str:
    """'(a - b) / b * 100' + {a: 5, b: 4} -> '(5.0 - 4.0) / 4.0 * 100' (for the trace/report)."""

    class _Replace(ast.NodeTransformer):
        def visit_Name(self, node: ast.Name) -> ast.AST:
            if node.id not in variables:
                return node
            value = float(variables[node.id])
            number: ast.expr = ast.Constant(abs(value))
            if value < 0:  # as a unary minus, so ast.unparse adds brackets where needed: (-5.0) ** 2
                number = ast.UnaryOp(ast.USub(), number)
            return ast.copy_location(number, node)

    return ast.unparse(_Replace().visit(_parse(expression)))


class CalculatorTool:
    name = ToolName.CALCULATOR

    def run(self, tool_input: str) -> ToolResult:
        started = time.monotonic()
        expression = " ".join(str(tool_input or "").split())
        try:
            value = safe_eval(expression)
        except CalculationError as exc:
            return ToolResult(tool=self.name, tool_input=expression, success=False, error_type=exc.error_type,
                              error_message=str(exc), duration_seconds=time.monotonic() - started)
        return ToolResult(tool=self.name, tool_input=expression, success=True, output=value,
                          duration_seconds=time.monotonic() - started)


def main() -> int:
    result = CalculatorTool().run(" ".join(sys.argv[1:]))
    if result.success:
        print(f"{result.tool_input} = {result.output:g}")
        return 0
    print(f"FAILED [{result.error_type}]: {result.error_message}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
