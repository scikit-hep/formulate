"""Serialization of parsed expressions to plain Python/NumPy syntax.

Python is an output-only backend (there is no ``from_python``), so these tests
pin the exact rendering and check that it is valid, evaluable Python.
"""

from __future__ import annotations

import ast

import numpy as np
import pytest

import formulate

# (ROOT source, expected Python serialization)
ROOT_TO_PYTHON = [
    ("a+2.0", "(a + 2.0)"),
    ("a-2.0", "(a - 2.0)"),
    ("f*2.0", "(f * 2.0)"),
    ("a/2.0", "(a / 2.0)"),
    ("a%2.0", "(a % 2.0)"),
    ("a**2.0", "(a ** 2.0)"),
    ("a<2.0", "(a < 2.0)"),
    ("a<=2.0", "(a <= 2.0)"),
    ("a>2.0", "(a > 2.0)"),
    ("a>=2.0", "(a >= 2.0)"),
    ("a==2.0", "(a == 2.0)"),
    ("a!=2.0", "(a != 2.0)"),
    # ROOT's logical operators become NumPy's logical functions, not its
    # bitwise operators
    ("a&&2.0", "np.logical_and(a, 2.0)"),
    ("a||2.0", "np.logical_or(a, 2.0)"),
    ("!bool", "np.logical_not(bool)"),
    ("a&&b&&c", "np.logical_and(np.logical_and(a, b), c)"),
    ("a||b||c", "np.logical_or(np.logical_or(a, b), c)"),
    # ... while its bitwise ones stay bitwise
    ("a&4", "(a & 4)"),
    ("a|4", "(a | 4)"),
    ("a&4==4", "(a & (4 == 4))"),
    # Unary
    ("+5.0", "(+5.0)"),
    ("-5.0", "(-5.0)"),
    ("2.0 - -6", "(2.0 - (-6))"),
    # ROOT's ^ is exponentiation
    ("a^2.0", "(a ** 2.0)"),
    ("a^b^c^d", "(a ** (b ** (c ** d)))"),
    ("a**b**c**d", "(a ** (b ** (c ** d)))"),
    # Chained indices become a single NumPy tuple index
    ("a[45][1]", "a[45, 1]"),
    ("mat1[a**23][mat2[45 - -34]]", "mat1[(a ** 23), mat2[(45 - (-34))]]"),
    # Functions get the np. prefix
    ("TMath::sqrt(4)", "np.sqrt(4)"),
    ("pow(a, 2)", "np.power(a, 2)"),
    ("TMath::Min(a, b)", "np.minimum(a, b)"),
    ("TMath::Max(a, b)", "np.maximum(a, b)"),
    # Associativity
    ("a+b+c+d", "(((a + b) + c) + d)"),
    ("a-b-c-d", "(((a - b) - c) - d)"),
    ("a*b*c*d", "(((a * b) * c) * d)"),
    ("a/b/c/d", "(((a / b) / c) / d)"),
    (
        "!a**b*23/(var||45)",
        "((np.logical_not((a ** b)) * 23) / np.logical_or(var, 45))",
    ),
]

# (NumExpr source, expected Python serialization)
NUMEXPR_TO_PYTHON = [
    # NumExpr's operators are NumPy's, bitwise on integers
    ("a&b", "(a & b)"),
    ("a|b", "(a | b)"),
    ("a^b", "(a ^ b)"),
    ("~a", "(~a)"),
    ("~(flags & 4)", "(~(flags & 4))"),
]


@pytest.mark.parametrize(("source", "expected"), ROOT_TO_PYTHON, ids=lambda x: x)
def test_root_to_python(source, expected):
    assert formulate.from_root(source).to_python() == expected


@pytest.mark.parametrize(("source", "expected"), NUMEXPR_TO_PYTHON, ids=lambda x: x)
def test_numexpr_to_python(source, expected):
    assert formulate.from_numexpr(source).to_python() == expected


@pytest.mark.parametrize(
    "expected", [e for _, e in ROOT_TO_PYTHON] + [e for _, e in NUMEXPR_TO_PYTHON]
)
def test_python_output_is_syntactically_valid(expected):
    ast.parse(expected, mode="eval")


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("a+b*c", 2.0 + 3.0 * 4.0),
        ("(a+b)*c", (2.0 + 3.0) * 4.0),
        ("a**b**c", 2.0 ** (3.0**4.0)),
        ("a/b/c", 2.0 / 3.0 / 4.0),
        ("-a**b", -(2.0**3.0)),
        ("TMath::Sqrt(a*a)", 2.0),
        ("TMath::Min(a, b)", 2.0),
        ("TMath::Max(a, b)", 3.0),
        ("pow(a, b)", 8.0),
        ("a%b", 2.0 % 3.0),
    ],
)
def test_python_output_evaluates_to_the_expected_value(expr, expected):
    """The generated Python must reproduce the semantics of the ROOT input."""
    rendered = formulate.from_root(expr).to_python()
    assert np.isclose(
        eval(rendered, {"np": np, "a": 2.0, "b": 3.0, "c": 4.0}),
        expected,
    )


@pytest.mark.parametrize(
    "values",
    [
        np.array([0, 1, 5, -3]),  # integers: '~' would give -1, -2, -6, 2
        np.array([0.0, 1.0, 5.0, -3.0]),  # floats: '~' raises TypeError
        np.array([False, True, True, False]),  # booleans: '~' happens to agree
    ],
    ids=["int", "float", "bool"],
)
def test_logical_not_matches_root_for_every_dtype(values):
    """ROOT's '!' is a logical NOT; NumPy's '~' is a bitwise inversion.

    The two agree only on booleans, so the Python backend emits
    np.logical_not rather than '~'.  ROOT's '!x' is true exactly where x is
    zero, whatever the dtype.
    """
    rendered = formulate.from_root("!x").to_python()
    assert rendered == "np.logical_not(x)"
    assert np.array_equal(eval(rendered, {"np": np, "x": values}), values == 0)


@pytest.mark.parametrize(
    ("root_expr", "reference"),
    [("x&&y", np.logical_and), ("x||y", np.logical_or)],
)
@pytest.mark.parametrize(
    ("x", "y"),
    [
        (np.array([0, 1, 2, 4]), np.array([0, 2, 1, 4])),  # '&' gives 0, 0, 0, 4
        (np.array([0.0, 0.5, 2.0, 4.0]), np.array([0.0, 2.0, 0.0, 4.0])),
        (np.array([False, True, True, False]), np.array([False, True, False, True])),
    ],
    ids=["int", "float", "bool"],
)
def test_logical_and_or_match_root_for_every_dtype(root_expr, reference, x, y):
    """ROOT's '&&' and '||' treat any nonzero number as true; NumPy's '&' and
    '|' are bitwise, which agrees only on booleans and raises on floats."""
    rendered = formulate.from_root(root_expr).to_python()
    result = eval(rendered, {"np": np, "x": x, "y": y})
    assert np.array_equal(result, reference(x != 0, y != 0))


def test_bitwise_operators_stay_bitwise_in_python():
    flags = np.array([0, 1, 4, 5, 12])
    for source in ("(flags & 4) != 0", "flags | 2", "~flags"):
        rendered = formulate.from_numexpr(source).to_python()
        assert np.array_equal(
            eval(rendered, {"np": np, "flags": flags}),
            eval(source, {}, {"flags": flags}),
        )


def test_logical_not_of_a_comparison_is_unchanged_by_the_function_form():
    """The common case has to keep working exactly as before."""
    rendered = formulate.from_root("!(x > 2)").to_python()
    x = np.array([0, 1, 5, -3])
    assert np.array_equal(eval(rendered, {"np": np, "x": x}), ~(x > 2))


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("pi", np.pi),
        ("sqrt2", np.sqrt(2)),
        ("exp1", np.e),
        ("TMath::TwoPi()", 2 * np.pi),
    ],
)
def test_finite_constants_are_inlined_as_numbers(expr, expected):
    assert np.isclose(float(formulate.from_root(expr).to_python()), expected)


@pytest.mark.parametrize(
    ("expr", "check"),
    [
        ("TMath::Infinity()", np.isposinf),
        ("-TMath::Infinity()", np.isneginf),
        ("TMath::QuietNaN()", np.isnan),
    ],
)
def test_non_finite_constants_are_rendered_as_python_floats(expr, check):
    """inf/nan have no NumExpr equivalent but Python can express them."""
    rendered = formulate.from_root(expr).to_python()
    assert check(eval(rendered))


@pytest.mark.parametrize(("expr", "expected"), [("true", True), ("false", False)])
def test_boolean_constants(expr, expected):
    assert eval(formulate.from_root(expr).to_python()) is expected
