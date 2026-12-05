"""Module 8 tests: safe calculator (no eval)."""

import pytest

from agent.calculator import (
    MAX_EXPRESSION_CHARS,
    CalculationError,
    CalculatorTool,
    literal_numbers,
    names_used,
    safe_eval,
    substitute,
)
from agent.models import ToolName


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("2 + 3 * 4", 14),
        ("(2 + 3) * 4", 20),
        ("-3 + +5", 2),
        ("2 ** 3 ** 2", 512),            # right-associative, like Python
        ("(593 - 117) / 117 * 100", 406.8376068376),
        ("7 / 2", 3.5),
        ("1.5e3 / 3", 500),
        ("abs(-4)", 4),
        ("round(2 / 3, 2)", 0.67),
        ("round(2.6)", 3),
        ("min(4, 9, 2)", 2),
        ("max(4, 9, 2)", 9),
    ],
)
def test_correct_arithmetic(expression, expected):
    assert safe_eval(expression) == pytest.approx(expected)


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('echo hacked')",
        "().__class__.__bases__",
        "open('secrets.txt')",
        "eval('1+1')",
        "lambda: 1",
        "[1, 2, 3]",
        "{'a': 1}",
        "'abc' * 3",
        "True + 1",
        "1j * 2",
        "x + 1",                  # unknown name
        "abs(x=1)",               # keyword arguments
        "round(1.234, 1.5)",
        "min(5)",
        "abs(1, 2)",
        "1 if 1 else 2",
        "[i for i in range(9)]",
        "2 ^ 3",
        "5 % 2",
        "7 // 2",
        "1 < 2",
        "",
        "   ",
        "1,088 + 2",
        "1 +",
    ],
)
def test_unsafe_or_invalid_input_is_rejected(expression):
    with pytest.raises(CalculationError) as info:
        safe_eval(expression)
    assert info.value.error_type == "InvalidExpressionError"


@pytest.mark.parametrize(
    "expression, message",
    [
        ("1 / 0", "division by zero"),
        ("1 / (2 - 2)", "division by zero"),
        ("10 ** 400", "exponent"),
        ("9e307 * 100", "not a finite number"),
        ("(1e300) ** 2", "too large"),
    ],
)
def test_math_errors(expression, message):
    with pytest.raises(CalculationError, match=message) as info:
        safe_eval(expression)
    assert info.value.error_type == "MathError"


def test_helpful_hints():
    with pytest.raises(CalculationError, match=r"use \*\*"):
        safe_eval("2 ^ 3")
    with pytest.raises(CalculationError, match="without commas"):
        safe_eval("1,088 + 2")


def test_limits_on_size():
    with pytest.raises(CalculationError, match="too long"):
        safe_eval("1+" * MAX_EXPRESSION_CHARS + "1")
    with pytest.raises(CalculationError, match="too complex"):
        safe_eval("+".join(["1"] * 60))


def test_variables_and_helpers():
    variables = {"wind_2025": 117.0, "solar_2025": 593.0}
    formula = "(solar_2025 - wind_2025) / wind_2025 * 100"
    assert safe_eval(formula, variables) == pytest.approx(406.8376068376)
    assert names_used(formula) == {"solar_2025", "wind_2025"}
    assert literal_numbers(formula) == [100.0]
    assert substitute(formula, variables) == "(593.0 - 117.0) / 117.0 * 100"
    assert names_used("round(a, 2)") == {"a"}  # function names are not variables


def test_negative_values_keep_correct_meaning_after_substitution():
    text = substitute("a ** 2", {"a": -5})
    assert text == "(-5.0) ** 2"
    assert safe_eval(text) == 25


def test_calculator_tool_success_and_failure():
    tool = CalculatorTool()
    ok = tool.run(" (5 - 4) / 4 * 100 ")
    assert ok.success and ok.tool == ToolName.CALCULATOR
    assert ok.output == 25 and ok.tool_input == "(5 - 4) / 4 * 100"

    bad = tool.run("__import__('os')")
    assert bad.success is False and bad.error_type == "InvalidExpressionError"
    zero = tool.run("1/0")
    assert zero.success is False and zero.error_type == "MathError"
