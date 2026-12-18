"""Parsing Python expressions with ``from_python`` and serializing to Python/NumPy."""

from __future__ import annotations

import ast
import re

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
    ("a[45][1]", "a[:, 45, 1]"),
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


# --- from_python: operators, precedence, and round-trips ---


@pytest.mark.parametrize(
    ("source", "expected_python"),
    [
        ("a + b * c", "(a + (b * c))"),
        ("a // b", "(a // b)"),
        ("a << 2", "(a << 2)"),
        ("a >> 1", "(a >> 1)"),
        ("a + b << 1", "((a + b) << 1)"),
        ("a << b & c", "((a << b) & c)"),
        ("a & b ^ c | d", "(((a & b) ^ c) | d)"),
        ("a | b == c", "((a | b) == c)"),
        ("a // b // c", "((a // b) // c)"),
        ("a << b << c", "((a << b) << c)"),
        ("a >> b >> c", "((a >> b) >> c)"),
        ("2 ** 3 ** 2", "(2 ** (3 ** 2))"),
        ("-a ** 2", "(-(a ** 2))"),
        ("2 ** -3", "(2 ** (-3))"),
        ("~a & b", "((~a) & b)"),
        ("sqrt(x)", "np.sqrt(x)"),
        ("np.sqrt(x)", "np.sqrt(x)"),
        ("numpy.sqrt(x)", "np.sqrt(x)"),
        ("pow(x, 2)", "np.power(x, 2)"),
        ("np.power(x, 2)", "np.power(x, 2)"),
        ("minimum(a, b)", "np.minimum(a, b)"),
        ("np.minimum(a, b)", "np.minimum(a, b)"),
        ("maximum(a, b)", "np.maximum(a, b)"),
        ("numpy.maximum(a, b)", "np.maximum(a, b)"),
        ("logical_and(a, b)", "np.logical_and(a, b)"),
        ("logical_or(a, b)", "np.logical_or(a, b)"),
        ("logical_not(a)", "np.logical_not(a)"),
        ("np.logical_and(a, b)", "np.logical_and(a, b)"),
        ("numpy.logical_or(a, b)", "np.logical_or(a, b)"),
        ("np.logical_not(a)", "np.logical_not(a)"),
        ("absolute(x)", "np.abs(x)"),
        ("np.absolute(x)", "np.abs(x)"),
        ("conjugate(x)", "np.conj(x)"),
        ("np.conjugate(x)", "np.conj(x)"),
        ("neg(x)", "(-x)"),
        ("negative(x)", "(-x)"),
        ("np.negative(x)", "(-x)"),
        ("cbrt(x)", "np.cbrt(x)"),
        ("copysign(x, y)", "np.copysign(x, y)"),
        ("exp2(x)", "np.exp2(x)"),
        ("fabs(x)", "np.fabs(x)"),
        ("fmax(x, y)", "np.fmax(x, y)"),
        ("fmin(x, y)", "np.fmin(x, y)"),
        ("hypot(x, y)", "np.hypot(x, y)"),
        ("isfinite(x)", "np.isfinite(x)"),
        ("isinf(x)", "np.isinf(x)"),
        ("isnan(x)", "np.isnan(x)"),
        ("nextafter(x, y)", "np.nextafter(x, y)"),
        ("rint(x)", "np.rint(x)"),
        ("round(x)", "np.round(x)"),
        ("round(x, 2)", "np.round(x, 2)"),
        ("signbit(x)", "np.signbit(x)"),
        ("trunc(x)", "np.trunc(x)"),
        ("float('inf')", "float('inf')"),
        ("float('+inf')", "float('inf')"),
        ("float('-inf')", "float('-inf')"),
        ("float('nan')", "float('nan')"),
        ('float("INF")', "float('inf')"),
        ('float("-INF")', "float('-inf')"),
        ('float("NaN")', "float('nan')"),
        ('float(" inf ")', "float('inf')"),
        ("np.inf", "float('inf')"),
        ("numpy.nan", "float('nan')"),
        ("np.pi", str(np.pi)),
        ("numpy.e", str(np.e)),
        ("True", "True"),
        ("False", "False"),
        ("'hello'", "'hello'"),
        ('"world"', "'world'"),
        (r"'a\'b\n'", repr("a'b\n")),
        ('""', "''"),
    ],
)
def test_from_python_to_python(source, expected_python):
    assert formulate.from_python(source).to_python() == expected_python


def test_from_python_logical_functions_convert_to_root_and_numexpr():
    assert formulate.from_python("np.logical_and(a, b)").to_root() == "(a && b)"
    assert formulate.from_python("np.logical_or(a, b)").to_root() == "(a || b)"
    assert formulate.from_python("np.logical_not(a)").to_root() == "(!a)"
    assert formulate.from_python("np.logical_and(a, b)").to_numexpr() == "(a & b)"
    assert formulate.from_python("neg(a)").to_root() == "(-a)"
    assert formulate.from_python("neg(a)").to_numexpr() == "(-a)"
    assert formulate.from_python("hypot(a, b)").to_root() == "TMath::Hypot(a, b)"
    assert formulate.from_python("isfinite(a)").to_root() == "TMath::Finite(a)"
    assert formulate.from_python("isnan(a)").to_root() == "TMath::IsNaN(a)"
    assert formulate.from_python("round(a)").to_numexpr() == "round(a)"
    with pytest.raises(
        ValueError, match='Function "round" in NumExpr takes 1 argument, not 2'
    ):
        formulate.from_python("round(a, 2)").to_numexpr()


def test_from_python_neg_prefix_and_arity():
    with pytest.raises(formulate.UnknownNameError):
        formulate.from_python("np.neg(x)")
    with pytest.raises(ValueError, match='"neg" takes 1 argument, not 2'):
        formulate.from_python("neg(a, b)")
    with pytest.raises(ValueError, match='"negative" takes 1 argument, not 0'):
        formulate.from_python("np.negative()")


@pytest.mark.parametrize(
    ("source", "root_expected"),
    [
        ("erf(x)", "TMath::Erf(x)"),
        ("erfc(x)", "TMath::Erfc(x)"),
        ("factorial(x)", "TMath::Factorial(x)"),
        ("gamma(x)", "TMath::Gamma(x)"),
        ("tgamma(x)", "TMath::Gamma(x)"),
        ("lgamma(x)", "TMath::LnGamma(x)"),
        ("lngamma(x)", "TMath::LnGamma(x)"),
    ],
)
def test_from_python_special_functions(source, root_expected):
    parsed = formulate.from_python(source)
    assert parsed.to_root() == root_expected
    with pytest.raises(ValueError, match="not supported in Python"):
        parsed.to_python()
    with pytest.raises(ValueError, match="not supported in NumExpr"):
        parsed.to_numexpr()


def test_from_python_logical_functions_check_arity():
    with pytest.raises(ValueError, match='"logical_not" takes 1 argument, not 2'):
        formulate.from_python("np.logical_not(a, b)")
    with pytest.raises(ValueError, match='"logical_and" takes 2 arguments, not 1'):
        formulate.from_python("logical_and(a)")
    with pytest.raises(ValueError, match='"logical_or" takes 2 arguments, not 3'):
        formulate.from_python("logical_or(a, b, c)")


def test_from_python_case_sensitivity():
    assert formulate.from_python("sin(x)").to_python() == "np.sin(x)"
    # Bare mismatched-case names parse as user functions, not built-ins
    for user_call in ("Sin(x)", "SQRT(x)"):
        parsed = formulate.from_python(user_call)
        assert parsed.to_python() == user_call
        with pytest.raises(formulate.UnknownNameError):
            parsed.evaluate({"x": np.array([1.0])})
    # Unknown np./numpy. names fail at parse time
    with pytest.raises(formulate.UnknownNameError):
        formulate.from_python("np.Sin(x)")
    # Dotted non-numpy calls are method calls and rejected at parse time
    for bad in ("NP.sqrt(x)", "Numpy.sin(x)", "x.sum()"):
        with pytest.raises(formulate.ParseError, match="Method calls"):
            formulate.from_python(bad)


def test_from_python_constants_and_recognize_constants():
    # Canonical constants (except lowercase true/false) are recognized by default
    assert formulate.from_python("pi").named_constants == {"pi"}
    assert formulate.from_python("tau").named_constants == {"tau"}
    assert formulate.from_python("inf").named_constants == {"inf"}
    assert formulate.from_python("nan").named_constants == {"nan"}
    assert formulate.from_python("True").named_constants == {"true"}
    assert formulate.from_python("False").named_constants == {"false"}
    assert formulate.from_python("np.pi").named_constants == {"pi"}
    assert formulate.from_python("np.e").named_constants == {"exp1"}

    # Lowercase true/false and ROOT/NumExpr aliases are ordinary variables
    for name in ("true", "false", "e_num", "twopi", "oneoverpi", "clight", "np.foo"):
        parsed = formulate.from_python(name)
        assert parsed.variables == {name}
        assert parsed.named_constants == set()

    # recognize_constants=False keeps only True and False as constants
    for name in ("pi", "tau", "inf", "nan", "np.pi", "numpy.e"):
        parsed = formulate.from_python(name, recognize_constants=False)
        assert parsed.variables == {name}
        assert parsed.named_constants == set()
    assert formulate.from_python("True", recognize_constants=False).named_constants == {
        "true"
    }
    assert formulate.from_python(
        "False", recognize_constants=False
    ).named_constants == {"false"}

    # variables= overrides constants even when recognize_constants=True
    parsed = formulate.from_python("pi + np.pi + tau", variables={"pi", "np.pi"})
    assert parsed.variables == {"pi", "np.pi"}
    assert parsed.named_constants == {"tau"}


def test_from_python_string_literals():
    parsed = formulate.from_python("'hello'")
    assert str(parsed) == "'hello'"
    assert parsed.unnamed_constants == {"hello"}
    assert parsed.to_python() == "'hello'"
    assert parsed.evaluate() == "hello"
    with pytest.raises(ValueError, match="String literals are not supported in ROOT"):
        parsed.to_root()
    with pytest.raises(
        ValueError, match="String literals are not supported in NumExpr"
    ):
        parsed.to_numexpr()
    with pytest.raises(
        ValueError, match="String literals are not supported in NumExpr"
    ):
        parsed.evaluate(engine="numexpr")


def test_from_python_float_call_only_folds_special_strings():
    for non_special in (
        "float(x)",
        "float(1)",
        "float('1.5')",
        "float('inf', 'extra')",
        "float(-'inf')",
        "float(+'inf')",
        "float(~'nan')",
        "float(x='inf')",
    ):
        parsed = formulate.from_python(non_special)
        assert parsed.named_constants == set()
        assert parsed.functions == {"float"}
        with pytest.raises(formulate.UnknownNameError) as excinfo:
            parsed.evaluate({"x": 1})
        assert excinfo.value.name == "float"


def test_from_python_getter():
    parsed = formulate.from_python("get('evt/P3/P3.Py') + get('pi')", getter="get")
    assert parsed.variables == {"evt/P3/P3.Py", "pi"}
    assert parsed.named_constants == set()
    data = {"evt/P3/P3.Py": np.array([1.0, 2.0]), "pi": np.array([10.0, 20.0])}
    np.testing.assert_array_equal(parsed.evaluate(data), np.array([11.0, 22.0]))
    np.testing.assert_array_equal(
        parsed.evaluate(data, engine="numexpr"), np.array([11.0, 22.0])
    )

    # Custom getter name
    custom = formulate.from_python("fetch('ArrayI32[10]') * 2", getter="fetch")
    assert custom.variables == {"ArrayI32[10]"}
    np.testing.assert_array_equal(
        custom.evaluate({"ArrayI32[10]": np.array([3, 4])}), np.array([6, 8])
    )

    # Non-identifier names from getter (including empty dot segments) are
    # refused by to_python/to_root/to_numexpr
    for expr_text in ("fetch('ArrayI32[10]') * 2", "fetch('a.')", "fetch('a..b')"):
        node = formulate.from_python(expr_text, getter="fetch")
        for backend in ("to_python", "to_root", "to_numexpr"):
            with pytest.raises(ValueError, match="cannot be written"):
                getattr(node, backend)()

    # Valid identifier names from getter still serialize cleanly
    simple = formulate.from_python("get('x') + 1", getter="get")
    assert simple.to_python() == "(x + 1)"
    assert simple.to_root() == "(x + 1)"
    assert simple.to_numexpr() == "(x + 1)"

    # Without getter=, get() parses as a user function and fails on evaluate
    parsed_get = formulate.from_python("get('x')")
    assert parsed_get.functions == {"get"}
    with pytest.raises(formulate.UnknownNameError) as excinfo:
        parsed_get.evaluate()
    assert excinfo.value.name == "get"


@pytest.mark.parametrize(
    "bad_call",
    [
        "get()",
        "get('a', 'b')",
        "get(x)",
        "get(1)",
        "get('a' + 'b')",
        "get(-'a')",
        "get(~'a')",
    ],
)
def test_from_python_getter_invalid_arguments_raise_type_error(bad_call):
    with pytest.raises(TypeError):
        formulate.from_python(bad_call, getter="get")


def test_from_python_string_arguments_may_be_parenthesized():
    assert formulate.from_python("get(('a'))", getter="get").variables == {"a"}
    assert str(formulate.from_python("float(('inf'))")) == "inf"


@pytest.mark.parametrize(
    ("source", "pairwise"),
    [
        ("max(a, b)", "np.maximum"),
        ("min(a, b)", "np.minimum"),
        ("np.max(a, b)", "np.maximum"),
        ("numpy.min(a, b)", "np.minimum"),
        ("max(a, b, c)", "np.maximum"),
        ("min()", "np.minimum"),
    ],
)
def test_from_python_min_max_take_one_argument(source, pairwise):
    parsed = formulate.from_python(source)
    data = {"a": np.array([1, 2]), "b": np.array([3, 1]), "c": np.array([2, 2])}
    match = rf"takes 1 argument.*{pairwise}\(a, b\)"
    with pytest.raises(ValueError, match=match):
        parsed.evaluate(data)
    # Converting would change what it computes in every backend
    for backend in ("to_python", "to_root", "to_numexpr"):
        with pytest.raises(ValueError, match=match):
            getattr(parsed, backend)()


def test_from_python_min_max_still_convert_with_one_argument():
    parsed = formulate.from_python("max(a) + min(b)")
    assert parsed.to_root() == "(Max$(a) + Min$(b))"
    assert parsed.to_python() == "(np.max(a) + np.min(b))"


def test_unknown_names_matching_internal_function_names_are_user_functions():
    x = np.array([1.0, 2.0])
    for source in ("length(x)", "tmath_min(x, x)"):
        parsed = formulate.from_python(source)
        assert parsed.to_python() == source
        name = source.split("(")[0]
        with pytest.raises(ValueError, match=f'"{name}" is not supported in ROOT'):
            parsed.to_root()
        with pytest.raises(ValueError, match=f'"{name}" is not supported in NumExpr'):
            parsed.to_numexpr()
        with pytest.raises(formulate.UnknownNameError, match="Unknown function"):
            parsed.evaluate({"x": x})
    np.testing.assert_array_equal(
        formulate.evaluate(
            "length(x)", {"x": x}, functions={"length": lambda a: a * 7}
        ),
        x * 7,
    )
    # The ROOT spelling still means formulate's built-in
    assert formulate.from_root("Length$(x)").to_root() == "Length$(x)"


def test_user_functions_match_any_python_spelling_of_a_builtin():
    x = np.array([1.0, 5.0])
    y = np.array([3.0, 2.0])
    add = {"minimum": lambda a, b: a + b}
    np.testing.assert_array_equal(
        formulate.evaluate("minimum(x, y)", {"x": x, "y": y}, functions=add), x + y
    )
    triple = {"minimum": lambda a: a * 3}
    np.testing.assert_array_equal(
        formulate.evaluate("minimum(x)", {"x": x}, functions=triple), x * 3
    )


def test_numpy_qualified_calls_are_never_user_functions():
    x = np.array([4.0, 9.0])
    funcs = {"sqrt": lambda a: a * 10}
    np.testing.assert_array_equal(
        formulate.evaluate("np.sqrt(x)", {"x": x}, functions=funcs), np.sqrt(x)
    )
    np.testing.assert_array_equal(
        formulate.evaluate("numpy.sqrt(x)", {"x": x}, functions=funcs), np.sqrt(x)
    )
    np.testing.assert_array_equal(
        formulate.evaluate("sqrt(x)", {"x": x}, functions=funcs), x * 10
    )
    # Nor does NumExpr refuse them as user functions
    np.testing.assert_allclose(
        formulate.evaluate("np.sqrt(x)", {"x": x}, engine="numexpr", functions=funcs),
        np.sqrt(x),
    )


@pytest.mark.parametrize("expression", ["x + sum", "sqrt", "sin(sqrt)"])
def test_builtin_functions_are_values_only_as_user_function_arguments(expression):
    with pytest.raises(NameError, match="Values were not given for: s"):
        formulate.evaluate(expression, {"x": np.array([1.0])})


@pytest.mark.parametrize(
    ("name", "per_entry"),
    [
        ("sum", [3, 3]),
        ("np.sum", [3, 3]),
        ("max", [2, 3]),
        ("np.max", [2, 3]),
        ("min", [1, 3]),
        ("prod", [2, 3]),
    ],
)
def test_builtin_values_are_the_function_the_name_calls(name, per_entry):
    ak = pytest.importorskip("awkward")
    x = ak.Array([[1, 2], [3]])
    funcs = {"apply": lambda fn, a: fn(a)}
    assert (
        formulate.evaluate(f"apply({name}, x)", {"x": x}, functions=funcs).to_list()
        == per_entry
    )
    assert formulate.evaluate(f"{name}(x)", {"x": x}).to_list() == per_entry


def test_from_python_min_max_can_be_shadowed_by_user_functions():
    a = np.array([1, 4, 2])
    b = np.array([3, 2, 5])
    np.testing.assert_array_equal(
        formulate.evaluate(
            "min(a, b)", {"a": a, "b": b}, functions={"min": np.minimum}
        ),
        np.minimum(a, b),
    )
    np.testing.assert_array_equal(
        formulate.evaluate(
            "max(a, b)", {"a": a, "b": b}, functions={"max": np.maximum}
        ),
        np.maximum(a, b),
    )


def test_from_python_pairwise_min_max_spellings():
    assert formulate.from_python("np.maximum(a, b)").to_root() == "TMath::Max(a, b)"
    assert formulate.from_python("np.minimum(a, b)").to_root() == "TMath::Min(a, b)"
    assert formulate.from_python("max(a)").to_root() == "Max$(a)"


def test_from_python_caching():
    a = formulate.from_python("x + pi")
    b = formulate.from_python("x + pi")
    assert a is b

    c = formulate.from_python("x + pi", recognize_constants=False)
    assert c is not a
    assert c is formulate.from_python("x + pi", recognize_constants=False)

    d = formulate.from_python("get('x')", getter="get")
    assert d is formulate.from_python("get('x')", getter="get")

    # variables= bypasses cache
    e = formulate.from_python("x + pi", variables={"pi"})
    f = formulate.from_python("x + pi", variables={"pi"})
    assert e is not f


def test_from_python_new_operators_evaluate_and_refuse_other_backends():
    x = np.array([7, 8, 9])
    np.testing.assert_array_equal(formulate.evaluate("x // 2", {"x": x}), x // 2)
    np.testing.assert_array_equal(formulate.evaluate("x << 1", {"x": x}), x << 1)
    np.testing.assert_array_equal(formulate.evaluate("x >> 1", {"x": x}), x >> 1)

    for expr in ("x // 2", "x << 1", "x >> 1"):
        parsed = formulate.from_python(expr)
        with pytest.raises(ValueError, match="not supported in ROOT"):
            parsed.to_root()
        with pytest.raises(ValueError, match="not supported in NumExpr"):
            parsed.to_numexpr()
        with pytest.raises(ValueError, match="not supported in NumExpr"):
            parsed.evaluate({"x": x}, engine="numexpr")


# --- Attribute access and D2 security ---


@pytest.mark.parametrize(
    ("source", "expected_python", "expected_str"),
    [
        ("(x + y).real", "(x + y).real", "add(x, y).real"),
        (
            "(x + 1).thing.other",
            "(x + 1).thing.other",
            "add(x, 1).thing.other",
        ),
        ("(x).real", "(x).real", "x.real"),
        ("(1).real", "(1).real", "1.real"),
        ("f(x).real", "f(x).real", "f(x).real"),
        ("x[0].real", "x[0].real", "x[0].real"),
        ("(x + 1).thing[0]", "(x + 1).thing[0]", "add(x, 1).thing[0]"),
    ],
)
def test_attribute_parse_format_and_roundtrip(source, expected_python, expected_str):
    parsed = formulate.from_python(source)
    assert str(parsed) == expected_str
    rendered = parsed.to_python()
    assert rendered == expected_python
    assert formulate.from_python(rendered).to_python() == expected_python
    ast.parse(rendered, mode="eval")
    with pytest.raises(ValueError, match="not supported in ROOT"):
        parsed.to_root()
    with pytest.raises(ValueError, match="not supported in NumExpr"):
        parsed.to_numexpr()


def test_attribute_dotted_name_stays_symbol():
    parsed = formulate.from_python("jet.pt")
    assert isinstance(parsed, formulate.AST.Symbol)
    assert parsed.variables == {"jet.pt"}


@pytest.mark.parametrize(
    "bad",
    [
        "(x).sum()",
        "(x + y).real()",
        "f(x)()",
        "x[0]()",
        "a.b()",
        "a.b.c(1)",
        "(x + 1).a.0",
        "(x + 1).class",
        "(x + 1).0",
    ],
)
def test_attribute_cannot_be_called_or_invalid(bad):
    with pytest.raises(formulate.ParseError):
        formulate.from_python(bad)


def test_attribute_evaluation():
    x = np.array([1 + 2j, 3 - 4j])
    y = np.array([2 + 1j, 1 + 4j])
    np.testing.assert_array_equal(
        formulate.evaluate("(x + y).real", {"x": x, "y": y}), (x + y).real
    )
    np.testing.assert_array_equal(formulate.evaluate("(x).imag", {"x": x}), x.imag)

    class Box:
        def __init__(self, other):
            self.other = other

    class Outer:
        def __init__(self, thing):
            self.thing = thing

    data = {"x": Outer(Box(np.array([10, 20])))}
    np.testing.assert_array_equal(
        formulate.evaluate("(x).thing.other", data), np.array([10, 20])
    )
    assert formulate.evaluate("(x).thing.other[1]", data) == 20


@pytest.mark.parametrize(
    "attr",
    [
        "_private",
        "__class__",
        "__dict__",
        "gi_frame",
        "gi_code",
        "cr_frame",
        "cr_code",
        "ag_frame",
        "ag_code",
        "f_globals",
        "f_locals",
        "f_builtins",
        "f_back",
        "f_code",
        "tb_frame",
        "func_globals",
    ],
)
def test_attribute_d2_refuses_private_and_unsafe_names(attr):
    class Obj:
        pass

    obj = Obj()
    if not hasattr(obj, attr):
        setattr(obj, attr, 123)
    with pytest.raises(AttributeError, match="not allowed"):
        formulate.evaluate(f"(x).{attr}", {"x": obj})


def test_attribute_d2_refuses_callable_attributes():
    x = np.array([1.0, 2.0])
    with pytest.raises(AttributeError, match="callable attribute 'tofile'"):
        formulate.evaluate("(x).tofile", {"x": x})
    with pytest.raises(AttributeError, match="callable attribute 'sum'"):
        formulate.evaluate(
            "apply((x).sum)",
            {"x": x},
            functions={"apply": lambda fn: fn()},
        )
    with pytest.raises(AttributeError):
        formulate.evaluate("(x).nonexistent_attr", {"x": x})
    # Guard is enforced in _getattr even when an Attribute AST is built directly
    direct = formulate.AST.Attribute(formulate.AST.Symbol("x"), "__class__")
    with pytest.raises(AttributeError, match="not allowed"):
        direct.evaluate({"x": x})


# --- Subscript and Slice ---


@pytest.mark.parametrize(
    ("source", "expected_python"),
    [
        ("x[0]", "x[0]"),
        ("x[-1]", "x[(-1)]"),
        ("x[1:5]", "x[1:5]"),
        ("x[1:]", "x[1:]"),
        ("x[:5]", "x[:5]"),
        ("x[:]", "x[:]"),
        ("x[::]", "x[:]"),
        ("x[::2]", "x[::2]"),
        ("x[1:5:2]", "x[1:5:2]"),
        ("x[:, 0]", "x[:, 0]"),
        ("x[1:4, ::-1]", "x[1:4, ::(-1)]"),
        ("(x + y)[0]", "(x + y)[0]"),
        ("x[0][1]", "x[0][1]"),
        ("x[mask]", "x[mask]"),
        ("x[0].real", "x[0].real"),
        ("x[0] ** 2", "(x[0] ** 2)"),
    ],
)
def test_subscript_and_slice_parse_and_roundtrip(source, expected_python):
    parsed = formulate.from_python(source)
    rendered = parsed.to_python()
    assert rendered == expected_python
    assert formulate.from_python(rendered).to_python() == expected_python
    ast.parse(rendered, mode="eval")
    with pytest.raises(ValueError, match="not supported in ROOT"):
        parsed.to_root()
    with pytest.raises(ValueError, match="not supported in NumExpr"):
        parsed.to_numexpr()


def test_slice_refused_directly_in_root_and_numexpr():
    s = formulate.AST.Slice(formulate.AST.Literal(1), formulate.AST.Literal(5))
    assert str(s) == "1:5"
    assert s.to_python() == "1:5"
    with pytest.raises(ValueError, match="Slicing is not supported in ROOT"):
        s.to_root()
    with pytest.raises(ValueError, match="Slicing is not supported in NumExpr"):
        s.to_numexpr()


def test_subscript_and_slice_evaluation():
    x = np.arange(12).reshape(4, 3)
    mask = np.array([True, False, True, False])
    assert formulate.evaluate("x[0][1]", {"x": x}) == x[0][1]
    assert formulate.evaluate("x[-1, -1]", {"x": x}) == x[-1, -1]
    np.testing.assert_array_equal(formulate.evaluate("x[1:3]", {"x": x}), x[1:3])
    np.testing.assert_array_equal(formulate.evaluate("x[::2]", {"x": x}), x[::2])
    np.testing.assert_array_equal(formulate.evaluate("x[:]", {"x": x}), x[:])
    np.testing.assert_array_equal(formulate.evaluate("x[::]", {"x": x}), x[::])
    np.testing.assert_array_equal(formulate.evaluate("x[:, 0]", {"x": x}), x[:, 0])
    np.testing.assert_array_equal(
        formulate.evaluate("x[1:4, ::-1]", {"x": x}), x[1:4, ::-1]
    )
    np.testing.assert_array_equal(
        formulate.evaluate("x[mask]", {"x": x, "mask": mask}), x[mask]
    )
    np.testing.assert_array_equal(
        formulate.evaluate("(x + 1)[0]", {"x": x}), (x + 1)[0]
    )
    with pytest.raises(ValueError, match="Subscript indexing is not supported"):
        formulate.evaluate("x[0]", {"x": x}, engine="numexpr")


# --- Keyword arguments ---


@pytest.mark.parametrize(
    ("source", "expected_python", "expected_str"),
    [
        (
            "round(x / 3, decimals=1)",
            "np.round((x / 3), decimals=1)",
            "round(div(x, 3), decimals=1)",
        ),
        (
            'func(a, b=2, c="fast")',
            "func(a, b=2, c='fast')",
            "func(a, b=2, c='fast')",
        ),
        ("func(a=1)", "func(a=1)", "func(a=1)"),
        ("f(a, b=1,)", "f(a, b=1)", "f(a, b=1)"),
    ],
)
def test_keyword_arguments_parse_and_roundtrip(source, expected_python, expected_str):
    parsed = formulate.from_python(source)
    assert str(parsed) == expected_str
    rendered = parsed.to_python()
    assert rendered == expected_python
    assert formulate.from_python(rendered).to_python() == expected_python
    ast.parse(rendered, mode="eval")
    with pytest.raises(ValueError, match="Keyword arguments are not supported in ROOT"):
        parsed.to_root()
    with pytest.raises(
        ValueError, match="Keyword arguments are not supported in NumExpr"
    ):
        parsed.to_numexpr()


@pytest.mark.parametrize(
    "bad",
    [
        "func(a=1, 2)",
        "func(a=1, a=2)",
        "func(a.b=1)",
        "func(class=1)",
    ],
)
def test_keyword_arguments_invalid_syntax(bad):
    with pytest.raises(formulate.ParseError):
        formulate.from_python(bad)


def test_keyword_arguments_rejected_by_getter_and_op_functions():
    with pytest.raises(TypeError, match="does not accept keyword arguments"):
        formulate.from_python("get(x='a')", getter="get")
    with pytest.raises(ValueError, match='"neg" does not accept keyword arguments'):
        formulate.from_python("neg(x=1)")
    with pytest.raises(
        ValueError, match='"logical_and" does not accept keyword arguments'
    ):
        formulate.from_python("logical_and(a, b=c)")


def test_keyword_arguments_evaluation():
    x = np.array([1.0, 2.0, 4.0])
    np.testing.assert_allclose(
        formulate.evaluate("round(x / 3, decimals=1)", {"x": x}),
        np.round(x / 3, decimals=1),
    )
    assert formulate.from_python("round(x, decimals=1)").to_python() == (
        "np.round(x, decimals=1)"
    )
    # A keyword argument counts towards the built-in's arity
    with pytest.raises(ValueError, match='"round" takes 1 or 2 arguments, not 3'):
        formulate.evaluate("round(x, 1, decimals=2)", {"x": x})


@pytest.mark.parametrize(
    ("source", "message"),
    [
        # A ufunc would overwrite `y` with the result
        ("sqrt(x, out=y)", '"sqrt" does not accept the keyword argument "out".'),
        ("arctan2(x, x2=y)", '"arctan2" does not accept the keyword argument "x2".'),
        ("where(x > 1, x, y=y)", '"where" does not accept the keyword argument "y".'),
        (
            "round(x, ndigits=1)",
            '"round" does not accept the keyword argument "ndigits" (only \'decimals\').',
        ),
    ],
)
def test_builtins_refuse_keyword_arguments_they_do_not_take(source, message):
    x = np.array([1.0, 2.0])
    parsed = formulate.from_python(source)
    with pytest.raises(ValueError, match=re.escape(message)):
        parsed.to_python()
    with pytest.raises(ValueError, match=re.escape(message)):
        parsed.evaluate({"x": x, "y": x})


def test_user_functions_replacing_builtins_take_any_keyword():
    x = np.array([1.0, 2.0])
    funcs = {"round": lambda a, ndigits: a + ndigits}
    np.testing.assert_array_equal(
        formulate.evaluate("round(x, ndigits=1)", {"x": x}, functions=funcs), x + 1
    )


@pytest.mark.parametrize(
    ("source", "syntax", "data"),
    [
        ("TMath::Sqrt(x)", "root", {"x": np.array([4.0])}),
        ("Length$(x)", "root", {"x": np.array([[4.0, 1.0]])}),
        ("sqrt(x)", "numexpr", {"x": np.array([4.0])}),
    ],
)
def test_functions_replace_only_bare_python_calls(source, syntax, data):
    funcs = {"sqrt": lambda a: a * 1000, "length": lambda a: a * 1000}
    expected = formulate.evaluate(source, data, syntax=syntax)
    np.testing.assert_array_equal(
        formulate.evaluate(source, data, syntax=syntax, functions=funcs), expected
    )


# --- User functions and D4 resolution order ---


def test_user_functions_parse_serialize_and_evaluate():
    bare_call = formulate.from_python("scale(x)")
    assert bare_call.functions == {"scale"}
    assert bare_call.to_python() == "scale(x)"
    with pytest.raises(ValueError, match='Function "scale" is not supported in ROOT'):
        bare_call.to_root()
    with pytest.raises(
        ValueError, match='Function "scale" is not supported in NumExpr'
    ):
        bare_call.to_numexpr()

    parsed = formulate.from_python("scale(x, factor=2, offset=1)")
    assert parsed.functions == {"scale"}
    assert parsed.variables == {"x"}
    assert parsed.to_python() == "scale(x, factor=2, offset=1)"
    with pytest.raises(ValueError, match="Keyword arguments are not supported in ROOT"):
        parsed.to_root()
    with pytest.raises(
        ValueError, match="Keyword arguments are not supported in NumExpr"
    ):
        parsed.to_numexpr()

    x = np.array([1.0, 2.0, 3.0])
    funcs = {"scale": lambda arr, factor=1, offset=0: arr * factor + offset}
    np.testing.assert_allclose(parsed.evaluate({"x": x}, functions=funcs), x * 2 + 1)
    np.testing.assert_allclose(
        formulate.evaluate("scale(x, factor=3)", {"x": x}, functions=funcs), x * 3
    )

    # Keyword names cannot be called as user functions
    for kw in ("None(x)", "lambda(x)", "True(x)"):
        with pytest.raises(formulate.ParseError, match="not a valid function name"):
            formulate.from_python(kw)


def test_user_functions_shadow_builtins_and_skip_arities():
    x = np.array([1.0, 2.0, 3.0])
    y = np.array([4.0, 5.0, 6.0])
    funcs = {
        "sin": lambda a, b, scale=1: (a + b) * scale,
        "sum": lambda *args: sum(args),
    }
    np.testing.assert_allclose(
        formulate.evaluate("sin(x, y, scale=2)", {"x": x, "y": y}, functions=funcs),
        (x + y) * 2,
    )
    np.testing.assert_allclose(
        formulate.evaluate("sum(x, y)", {"x": x, "y": y}, functions=funcs),
        x + y,
    )
    # Trailing-comma call with keyword argument
    assert (
        formulate.evaluate(
            "f(a, b=1,)", {"a": 10}, functions={"f": lambda a, b=0: a + b}
        )
        == 11
    )
    # Shadowing a built-in via an alias (e.g. atan2 -> arctan2)
    np.testing.assert_allclose(
        formulate.evaluate(
            "atan2(y, x)",
            {"x": x, "y": y},
            functions={"atan2": lambda a, b: a - b},
        ),
        y - x,
    )
    # Explicit canonical key takes precedence over alias when both are passed
    np.testing.assert_allclose(
        formulate.evaluate(
            "atan2(y, x)",
            {"x": x, "y": y},
            functions={
                "atan2": lambda a, b: a - b,
                "arctan2": lambda a, b: a + b,
            },
        ),
        y + x,
    )


def test_d4_bare_name_resolution_order():
    x = np.array([1.0, 4.0, 9.0])
    y = np.array([0.0, 1.0, 0.0])

    # Built-in functions as first-class values
    apply_fn = lambda fn, *args: fn(*args)  # noqa: E731
    np.testing.assert_allclose(
        formulate.evaluate("apply(sqrt, x)", {"x": x}, functions={"apply": apply_fn}),
        np.sqrt(x),
    )
    np.testing.assert_allclose(
        formulate.evaluate(
            "apply(np.sqrt, x)", {"x": x}, functions={"apply": apply_fn}
        ),
        np.sqrt(x),
    )
    np.testing.assert_allclose(
        formulate.evaluate(
            "apply(atan2, y, x)", {"x": x, "y": y}, functions={"apply": apply_fn}
        ),
        np.arctan2(y, x),
    )
    np.testing.assert_allclose(
        formulate.evaluate("apply(neg, x)", {"x": x}, functions={"apply": apply_fn}),
        -x,
    )

    # User functions shadow built-in functions as bare values
    np.testing.assert_allclose(
        formulate.evaluate(
            "apply(sqrt, x)",
            {"x": x},
            functions={"apply": apply_fn, "sqrt": lambda a: a * 10},
        ),
        x * 10,
    )

    # Variables shadow user functions and built-in functions as bare values
    np.testing.assert_allclose(
        formulate.evaluate(
            "sqrt + 1",
            {"sqrt": x},
            functions={"sqrt": lambda a: a * 10},
        ),
        x + 1,
    )

    # User functions shadow bare constants when not in variables
    assert (
        formulate.evaluate(
            "call_it(pi)",
            {},
            functions={"call_it": lambda f: f(), "pi": lambda: 42},
        )
        == 42
    )


def test_numexpr_engine_with_user_functions():
    x = np.array([1.0, 2.0, 3.0])
    # Calling an unknown user function fails in NumExpr
    with pytest.raises(ValueError, match=r"Custom 'functions' .* NumExpr"):
        formulate.evaluate(
            "foo(x)", {"x": x}, engine="numexpr", functions={"foo": lambda a: a}
        )
    # Shadowing a called built-in fails in NumExpr (including via alias)
    with pytest.raises(ValueError, match=r"Custom 'functions' .* NumExpr"):
        formulate.evaluate(
            "sin(x)", {"x": x}, engine="numexpr", functions={"sin": lambda a: a}
        )
    with pytest.raises(ValueError, match=r"Custom 'functions' .* NumExpr"):
        formulate.evaluate(
            "atan2(x, x)",
            {"x": x},
            engine="numexpr",
            functions={"atan2": lambda a, _b: a},
        )
    # Passing an unused user function does not block NumExpr
    np.testing.assert_allclose(
        formulate.evaluate(
            "x + 1", {"x": x}, engine="numexpr", functions={"unused": lambda a: a}
        ),
        x + 1,
    )


def test_root_indexing_keeps_its_meaning_through_python():
    ak = pytest.importorskip("awkward")
    data = {"x": ak.Array([[1, 2], [3, 4]]), "y": np.array([1, 1])}
    root = formulate.from_root("x[1] + y")
    python = root.to_python()
    assert python == "(x[:, 1] + y)"
    expected = root.evaluate(data).to_list()
    assert expected == [3, 5]
    assert formulate.evaluate(python, data).to_list() == expected
