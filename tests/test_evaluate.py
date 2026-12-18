"""Evaluation of parsed expressions, with both engines.

The ``"python"`` engine dispatches through Python's :mod:`operator` module and
NumPy ufuncs with native Python/NumPy typing, and is checked against NumPy
written out by hand and (for value agreement where dtypes do not differ)
against the ``"numexpr"`` engine. The jagged semantics -- what ``Sum$``,
``Min$`` and ``arr[i]`` do with a variable number of values per entry -- were
taken from ROOT's TTreeFormula on a ``v[n]/D`` branch holding
``[[1, 2, 3], [], [4, 5]]``, and are pinned here with awkward arrays.
"""

from __future__ import annotations

import math
import re
import sys
from collections.abc import Mapping

import awkward as ak
import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.extra import numpy as hnp

import formulate
from formulate import _evaluation, extras
from formulate._evaluation import _awkward_dtype
from formulate.AST import Call, Literal, Symbol
from formulate.identifiers import (
    ARITIES,
    BINARY_OPERATORS,
    CONSTANTS,
    FUNCTIONS,
    NUMEXPR_FUNCTIONS,
    UNARY_OPERATORS,
)

X = np.array([0.5, 1.5, 2.5, -3.0])
Y = np.array([2.0, -1.0, 0.25, 4.0])
N = np.array([1, 2, 4, 8])
DATA = {"x": X, "y": Y, "n": N}

# Ragged: three entries, the middle one empty.
V = ak.Array([[1.0, 2.0, 3.0], [], [4.0, 5.0]])
S = np.array([7.0, 7.0, 7.0])
# Doubly jagged, as a vector<vector<double>> branch.
NESTED_VALUES = ak.Array(
    [[[1.0, 2.0], [3.0]], [], [[], [4.0]], [[5.0, 6.0, 7.0], [8.0]]]
)


def python_engine(expression, variables=DATA, syntax="numexpr"):
    return formulate.evaluate(expression, variables, syntax=syntax)


def numexpr_engine(expression, variables=DATA, syntax="numexpr"):
    return formulate.evaluate(expression, variables, syntax=syntax, engine="numexpr")


# --- The tables ---


def test_every_operator_has_an_implementation():
    """`multi_out` is the exception: it builds a tuple and is not looked up."""
    operators, _, _ = _evaluation._python_tables()
    expected = (UNARY_OPERATORS | BINARY_OPERATORS) - {"multi_out"}
    assert set(operators) == expected


def test_every_constant_has_a_value():
    _, _, constants = _evaluation._python_tables()
    assert set(constants) == CONSTANTS


def test_function_table_only_uses_canonical_names():
    _, functions, _ = _evaluation._python_tables()
    assert set(functions) <= FUNCTIONS


@pytest.mark.parametrize("name", sorted(CONSTANTS))
def test_constants_evaluate_to_their_value(name):
    _, _, constants = _evaluation._python_tables()
    result = formulate.evaluate(name, syntax="numexpr")
    expected = constants[name]
    if isinstance(expected, float) and math.isnan(expected):
        assert math.isnan(result)
    else:
        assert result == expected


# --- Agreement with Python/NumPy written by hand ---

PYTHON_CASES = [
    ("x + y", X + Y),
    ("x - y", X - Y),
    ("x * y", X * Y),
    ("x / y", X / Y),
    ("x % y", X % Y),
    ("x ** 2", X**2),
    ("-x", -X),
    ("+x", +X),
    ("x < y", X < Y),
    ("x > y", X > Y),
    ("x <= y", X <= Y),
    ("x >= y", X >= Y),
    ("x == y", X == Y),
    ("x != y", X != Y),
    ("(x > 0) & (y > 0)", (X > 0) & (Y > 0)),
    ("(x > 0) | (y > 0)", (X > 0) | (Y > 0)),
    ("(x > 0) ^ (y > 0)", (X > 0) ^ (Y > 0)),
    ("~(x > 0)", ~(X > 0)),
    ("sqrt(abs(x))", np.sqrt(np.abs(X))),
    ("arctan2(x, y)", np.arctan2(X, Y)),
    ("where(x > 1, x, y)", np.where(X > 1, X, Y)),
    ("log1p(abs(x)) + expm1(y)", np.log1p(np.abs(X)) + np.expm1(Y)),
    ("floor(x) + ceil(y)", np.floor(X) + np.ceil(Y)),
    ("complex(x, y)", X + 1j * Y),
    ("real(complex(x, y)) + imag(complex(x, y))", X + Y),
    ("conj(complex(x, y))", X - 1j * Y),
    ("sum(x)", X.sum()),
    ("prod(x)", X.prod()),
    ("min(x)", X.min()),
    ("max(x)", X.max()),
    ("pi * x", np.pi * X),
]


@pytest.mark.parametrize(("expression", "expected"), PYTHON_CASES)
def test_python_engine_matches_numpy(expression, expected):
    np.testing.assert_array_equal(python_engine(expression), expected)


ROOT_CASES = [
    ("x^2", X**2),
    ("x > 0 && y > 0", (X > 0) & (Y > 0)),
    ("x > 0 || y > 0", (X > 0) | (Y > 0)),
    ("!(x > 0)", ~(X > 0)),
    ("TMath::Min(x, y)", np.minimum(X, Y)),
    ("TMath::Max(x, y)", np.maximum(X, Y)),
    ("TMath::Log2(abs(x))", np.log2(np.abs(X))),
    ("TMath::Power(x, 3)", X**3),
    ("TMath::Infinity() > x", np.inf > X),
    ("TMath::Pi() * x", np.pi * X),
]


@pytest.mark.parametrize(("expression", "expected"), ROOT_CASES)
def test_root_syntax_matches_numpy(expression, expected):
    np.testing.assert_array_equal(python_engine(expression, syntax="root"), expected)


def test_parsed_expression_evaluates_directly():
    parsed = formulate.from_root("TMath::Sqrt(x*x + y*y)")
    np.testing.assert_array_equal(parsed.evaluate(DATA), np.sqrt(X * X + Y * Y))
    np.testing.assert_array_equal(
        formulate.evaluate(parsed, DATA), parsed.evaluate(DATA)
    )


# --- Value agreement across engines ---

SHARED = [case for case, _ in PYTHON_CASES if "complex" not in case] + [
    "where((x > 0) & (y < 1), x * pi, -y)",
    "sqrt(x ** 2 + y ** 2) > 1",
]


@pytest.mark.parametrize("expression", SHARED)
def test_engines_agree(expression):
    np.testing.assert_allclose(
        python_engine(expression), numexpr_engine(expression), rtol=1e-12
    )


finite = st.floats(min_value=-1e6, max_value=1e6, allow_nan=False)


@settings(max_examples=50, deadline=None)
@given(
    hnp.arrays(np.float64, 5, elements=finite),
    hnp.arrays(np.float64, 5, elements=finite),
)
def test_engines_agree_on_arbitrary_data(x, y):
    expression = "where(x > y, x * 2.5 - y, (x + y) / 3) + abs(x) * (y >= 0)"
    np.testing.assert_allclose(
        python_engine(expression, {"x": x, "y": y}),
        numexpr_engine(expression, {"x": x, "y": y}),
        rtol=1e-12,
    )


def test_engines_agree_on_dotted_names():
    data = {"branch.leaf": X}
    for engine in _evaluation.ENGINES:
        np.testing.assert_array_equal(
            formulate.evaluate("branch.leaf * 2", data, syntax="root", engine=engine),
            X * 2,
        )


def test_numexpr_engine_supports_only_what_numexpr_can_spell():
    with pytest.raises(ValueError, match="not supported in NumExpr"):
        numexpr_engine("TMath::Min(x, y)", syntax="root")
    with pytest.raises(ValueError, match="forbidden in NumExpr"):
        numexpr_engine("m[0]", {"m": np.ones((2, 2))}, syntax="root")


REAL_DTYPES = [
    "int8",
    "int16",
    "int32",
    "int64",
    "uint8",
    "uint16",
    "uint32",
    "uint64",
    "float16",
    "float32",
    "float64",
]
# Positive values that do not overflow or wrap in any real dtype for the
# expressions below.
POSITIVE = np.array([1, 2, 3, 4])

VALUE_AGREE_REAL = [
    "x",
    "x + 0",
    "x * 2",
    "x + x",
    "x - 1",
    "x + 0.5",
    "x * 0.5",
    "x / 2",
    "x % 2",
    "x > 1",
    "x == 1",
    "x * pi",
    "where(x > 1, x, 0)",
    "where(x > 1, x, 0.5)",
    "where(x > 1, 1, 0)",
    "where(x > 1, 1, 2.5)",
    "x * (1 + 2)",
    "sqrt(x)",
    "exp(x)",
    "log(x + 1)",
    "sin(x)",
    "arctan2(x, 2)",
    "abs(x)",
    "floor(x)",
    "ceil(x)",
    "sum(x)",
    "prod(x + 1)",
    "min(x)",
    "max(x)",
]
VALUE_AGREE_BOOLEANS = [
    "x",
    "x == 1",
    "x & x",
    "~x",
    "where(x, 1.5, 0.5)",
    "sum(x)",
    "prod(x)",
    "min(x)",
    "max(x)",
]
VALUE_AGREE_COMPLEX = ["x", "x + 0", "x * 2", "-x", "x * 0.5", "sqrt(x)", "exp(x)"]


@pytest.mark.parametrize(
    ("expression", "dtype"),
    [(e, d) for e in VALUE_AGREE_REAL for d in REAL_DTYPES]
    + [(e, "bool") for e in VALUE_AGREE_BOOLEANS]
    + [(e, d) for e in VALUE_AGREE_COMPLEX for d in ("complex64", "complex128")],
)
def test_engines_agree_on_values_across_dtypes(expression, dtype):
    """Where native dtypes do not overflow or wrap, both engines agree on
    values (though their result dtypes may differ)."""
    data = {"x": POSITIVE.astype(dtype)}
    expected = numexpr_engine(expression, data)
    result = python_engine(expression, data)
    # float16 and float32 ufuncs can differ slightly from NumExpr's float32/64.
    rtol = 1e-2 if dtype in {"float16", "int8", "uint8"} else 1e-6
    np.testing.assert_allclose(result, expected, rtol=rtol)


# --- Reductions ---

REDUCED = {
    "flat": np.array([1.5, -2.0, 4.0]),
    "rectangular": np.arange(6.0).reshape(2, 3) - 2,
    "fixed-size": np.arange(24, dtype=np.int32).reshape(4, 2, 3),
    "jagged": V,
    "nested": NESTED_VALUES,
    "option": ak.Array([[1.0, None, 3.0], None, [], [None]]),
    "flat-option": ak.Array([1.0, None, 3.0]),
    "integer": ak.Array([[1, 2], [], [3]]),
    "nan": np.array([[math.nan, 2.0], [1.0, math.nan], [math.nan, math.nan]]),
    "jagged-nan": ak.Array([[math.nan, 2.0], [math.nan], [], [math.nan, None], None]),
    "empty": np.array([]),
    "empty-bool": np.array([], dtype=bool),
}


@pytest.mark.parametrize("function", sorted(_evaluation.REDUCTIONS))
@pytest.mark.parametrize("value", REDUCED.values(), ids=REDUCED.keys())
@pytest.mark.parametrize("argument", ["v", "v * 2", "v > 1"])
def test_engines_agree_on_reductions(argument, value, function):
    """NumExpr computes the argument, and the Python engine's reduction reduces
    it per entry, whatever the input's shape and missing values."""
    expression = f"{function}({argument})"
    expected = python_engine(expression, {"v": value})
    result = numexpr_engine(expression, {"v": value})
    if isinstance(expected, ak.Array):
        assert isinstance(result, ak.Array)
        # assert_equal, unlike ==, counts NaN as equal to NaN.
        np.testing.assert_equal(result.to_list(), expected.to_list())
    else:
        np.testing.assert_array_equal(result, expected)


NAN = math.nan
NAN_CASES = {
    "rectangular": np.array([[NAN, 2.0], [1.0, NAN], [NAN, NAN]]),
    "jagged": ak.Array([[NAN, 2.0], [1.0, NAN], [NAN, NAN]]),
    "nested": ak.Array([[[NAN], [2.0]], [[1.0, NAN]], [[NAN], [NAN]]]),
}


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize("function", ["Min$", "Max$"])
@pytest.mark.parametrize("value", NAN_CASES.values(), ids=NAN_CASES.keys())
def test_min_and_max_skip_nan(value, function, engine):
    """ROOT's answer depends on where the NaN is, so there is none to match:
    NaN is skipped, as awkward skips it, and an entry of only NaN is NaN."""
    data = {"v": value}
    result = formulate.evaluate(f"{function}(v)", data, syntax="root", engine=engine)
    np.testing.assert_equal(ak.to_list(result), [2.0, 1.0, NAN])


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize("function", ["min", "max"])
@pytest.mark.parametrize(
    "value",
    [np.array([NAN, 2.0]), ak.Array([NAN, 2.0]), ak.Array([NAN, None, 2.0])],
    ids=["numpy", "awkward", "awkward-option"],
)
def test_min_and_max_of_a_flat_array_skip_nan(value, function, engine):
    """awkward alone skips NaN in a jagged array, but not in a flat one."""
    result = formulate.evaluate(f"{function}(v)", {"v": value}, engine=engine)
    assert result == 2.0
    only_nan = formulate.evaluate(f"{function}(v)", {"v": value[:1]}, engine=engine)
    assert np.isnan(only_nan)


def test_min_of_nan_keeps_the_dtype():
    v = ak.values_astype(ak.Array([[NAN, 2.0], [NAN], []]), np.float32)
    result = python_engine("Min$(v)", {"v": v}, "root")
    np.testing.assert_equal(result.to_list(), [2.0, NAN, 0.0])
    assert str(ak.type(result)) == "3 * float32"


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("sum(1.0)", 1.0),
        ("sum(pi)", math.pi),
        ("min(2.5)", 2.5),
        ("prod(1.5)", 1.5),
        ("sum(1)", 1),
        ("max(true)", True),
        ("sum(true)", 1),
    ],
)
def test_engines_agree_on_reductions_of_constants(expression, expected):
    """NumExpr alone reduces a constant float as if it had two entries."""
    result = numexpr_engine(expression)
    reference = python_engine(expression)
    assert result.shape == reference.shape == ()
    assert result.dtype == reference.dtype
    assert result == reference == expected


def test_reductions_work_per_entry():
    np.testing.assert_array_equal(python_engine("Sum$(m)", {"m": M}, "root"), M.sum(1))
    np.testing.assert_array_equal(python_engine("Min$(m)", {"m": M}, "root"), M.min(1))
    np.testing.assert_array_equal(python_engine("Max$(m)", {"m": M}, "root"), M.max(1))
    np.testing.assert_array_equal(python_engine("prod(m)", {"m": M}), M.prod(1))


def test_min_and_max_of_empty_entries_are_zero():
    empty = np.zeros((3, 0))
    for function in ("Min$", "Max$"):
        np.testing.assert_array_equal(
            python_engine(f"{function}(m)", {"m": empty}, "root"), np.zeros(3)
        )
    np.testing.assert_array_equal(python_engine("Sum$(m)", {"m": empty}, "root"), 0)


def test_min_and_max_of_a_one_dimensional_awkward_array():
    """These reduce to a scalar, or to 0 when empty, rather than an array."""
    flat = ak.Array([3.0, 1.0, 2.0])
    for function, expected in (("min", 1.0), ("max", 3.0)):
        result = formulate.evaluate(f"{function}(x)", {"x": flat})
        assert result == expected
        empty = ak.Array(np.array([], dtype=np.float64))
        assert formulate.evaluate(f"{function}(x)", {"x": empty}) == 0


@pytest.mark.parametrize("dtype", [np.float32, np.int64])
def test_min_of_empty_entries_keeps_the_dtype(dtype):
    result = formulate.evaluate("min(m)", {"m": np.zeros((2, 0), dtype=dtype)})
    assert result.dtype == dtype


@pytest.mark.parametrize("function", ["Min$", "Max$"])
def test_awkward_min_and_max_keep_float32(function):
    v = ak.values_astype(V, np.float32)
    result = python_engine(f"{function}(v)", {"v": v}, "root")
    assert str(ak.type(result)) == "3 * float32"
    empty = ak.Array(np.array([], dtype=np.float32))
    result = python_engine(f"{function}(v)", {"v": empty}, "root")
    assert result.dtype == np.float32
    assert result == 0


def test_awkward_min_keeps_missing_entries_missing():
    """Only an entry with nothing in it is 0; a missing one stays missing, as
    it does for Sum$ and Length$."""
    v = ak.Array([[1.0, 2.0], None, [], [None]])
    data = {"v": v}
    assert python_engine("Min$(v)", data, "root").to_list() == [1.0, None, 0.0, 0.0]
    assert python_engine("Sum$(v)", data, "root").to_list() == [3.0, None, 0.0, 0.0]
    assert python_engine("Length$(v)", data, "root").to_list() == [2, None, 0, 1]


def test_awkward_min_of_only_missing_values():
    result = formulate.evaluate("min(x)", {"x": ak.Array([None, None])})
    assert result == 0
    assert result.dtype == np.float64


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("sum(b)", 2),
        ("prod(b)", 0),
        ("sum(x > 1)", 2),
        ("prod(x > 0)", 1),
        ("sum((x > 1) & b)", 1),
        ("min(b)", False),
        ("max(x > 1)", True),
    ],
)
def test_booleans_are_counted_by_either_engine(expression, expected, engine):
    """`Sum$(cut)` is ROOT's way of counting; NumExpr alone has no reductions
    of booleans."""
    data = {"b": np.array([True, False, True]), "x": np.array([0.5, 1.5, 2.5])}
    result = formulate.evaluate(expression, data, engine=engine)
    assert result == expected
    assert result.dtype == (bool if isinstance(expected, bool) else np.int64)


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_int32_reductions_do_not_overflow(engine):
    """NumExpr's own sum of an int32 is an int32, and its min and max of one
    raise SystemError."""
    n = np.array([2**30] * 4 + [-5], dtype=np.int32)
    total = formulate.evaluate("sum(n)", {"n": n}, engine=engine)
    assert total == 2**32 - 5
    assert total.dtype == np.int64
    for function, expected in (("min", -5), ("max", 2**30)):
        result = formulate.evaluate(f"{function}(n * 1)", {"n": n}, engine=engine)
        assert result == expected
        assert result.dtype == np.int32


# --- Python engine: native NumPy/Python dtypes ---


def test_python_engine_keeps_native_float32_under_nep50():
    """Python float literals and constants are weakly typed under NEP 50, so
    float32 arrays stay float32."""
    f = np.array([2.0, 4.0], dtype=np.float32)
    for expression in ("f * 0.5", "f * pi", "f + 1.5", "f * 2", "f ** 2"):
        result = python_engine(expression, {"f": f})
        assert result.dtype == np.float32
    assert python_engine("complex(f, f)", {"f": f}).dtype == np.complex64
    assert python_engine("pow(x, 2)", {"x": X + 1j}).dtype == np.complex128


def test_python_engine_keeps_native_integer_and_unsigned_dtypes():
    """No NumExpr widening: uint32 wraps natively, narrow ints stay narrow,
    and abs() keeps integer dtypes."""
    u32 = np.array([0, 1, 3], dtype=np.uint32)
    result = python_engine("nJet - 1", {"nJet": u32})
    assert result.dtype == np.uint32
    np.testing.assert_array_equal(result, u32 - 1)

    i8 = np.array([-3, 4], dtype=np.int8)
    i16 = np.array([-5, 6], dtype=np.int16)
    i32 = np.array([-7, 8], dtype=np.int32)
    assert python_engine("x + 1", {"x": i8}).dtype == np.int8
    assert python_engine("x + 1", {"x": i16}).dtype == np.int16
    assert python_engine("abs(x)", {"x": i32}).dtype == np.int32
    assert python_engine("abs(x)", {"x": i16}).dtype == np.int16
    np.testing.assert_array_equal(python_engine("abs(x)", {"x": i32}), [7, 8])

    u8 = np.array([200, 10], dtype=np.uint8)
    assert python_engine("x + x", {"x": u8}).dtype == np.uint8
    np.testing.assert_array_equal(python_engine("x + x", {"x": u8}), u8 + u8)


def test_python_engine_native_power_semantics():
    """Integer ** positive integer stays integral; integer ** negative integer
    raises ValueError as in NumPy; Python scalar ** negative integer is float."""
    assert python_engine("n ** 2").dtype == N.dtype
    np.testing.assert_array_equal(python_engine("n ** 2"), N**2)
    with pytest.raises(ValueError, match="negative integer powers"):
        python_engine("n ** -1")
    assert python_engine("2 ** -1") == 0.5
    assert type(python_engine("2 ** -1")) is float


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize(
    ("expression", "expected"),
    [("b ** f", [1.0, 0.0]), ("2 ** f", [4.0, 8.0])],
)
def test_power_with_a_float32_exponent_stays_float32(expression, expected, engine):
    data = {"b": np.array([True, False]), "f": np.array([2.0, 3.0], np.float32)}
    result = formulate.evaluate(expression, data, engine=engine)
    assert result.dtype == np.float32
    np.testing.assert_array_equal(result, expected)
    jagged = {
        "b": ak.Array([[True], [], [False]]),
        "f": ak.values_astype(ak.Array([[2.0], [], [3.0]]), np.float32),
    }
    result = formulate.evaluate(expression, jagged, engine=engine)
    assert str(ak.type(result)) == "3 * var * float32"


def test_python_engine_scalar_expressions_return_python_scalars():
    result = python_engine("1 + 2")
    assert type(result) is int
    assert result == 3
    pi_two = python_engine("2 * pi")
    assert type(pi_two) is float
    assert pi_two == 2 * math.pi


def test_python_engine_where_with_literals_uses_native_numpy_dtype():
    b = np.array([True, False])
    result = python_engine("where(b, 1, 0)", {"b": b})
    assert result.dtype == np.where(b, 1, 0).dtype
    np.testing.assert_array_equal(result, [1, 0])


def test_python_engine_awkward_empty_and_records():
    result = python_engine("where(x > 1, x, 0)", {"x": ak.Array([])})
    assert str(ak.type(result)) == "0 * int64"
    records = ak.Array([{"a": 1, "b": 2.0}])
    with pytest.raises(ValueError, match="cannot broadcast records"):
        python_engine("-x", {"x": records})
    with pytest.raises(ValueError, match="cannot broadcast records"):
        python_engine("-x", {"x": records}, syntax="root")


def test_python_engine_division_of_integers_is_true_division():
    np.testing.assert_array_equal(python_engine("n / 3"), N / 3)


def test_logical_operators_are_logical_on_integers():
    """ROOT's `!` and `&&` on integers, which NumPy's `~` and `&` get wrong."""
    np.testing.assert_array_equal(python_engine("!n", syntax="root"), N == 0)
    np.testing.assert_array_equal(
        python_engine("n && 2", syntax="root"), np.ones(4, dtype=bool)
    )


# --- Python engine: native containers and untouched values ---


class Wrapped(np.lib.mixins.NDArrayOperatorsMixin):
    """An array of another library NumPy dispatches to, as a pandas Series is:
    its operators and ufuncs return Wrapped again."""

    def __init__(self, values):
        self.values = np.asarray(values)

    def __array__(self, dtype=None, copy=None):
        return self.values

    def __array_ufunc__(self, ufunc, method, *inputs, **kwargs):
        unwrapped = [x.values if isinstance(x, Wrapped) else x for x in inputs]
        return Wrapped(getattr(ufunc, method)(*unwrapped, **kwargs))


def test_python_engine_returns_bare_variable_untouched():
    """No widening, no np.asarray stripping."""
    u32 = np.array([0, 1, 3], dtype=np.uint32)
    i8 = np.array([1, 2], dtype=np.int8)
    wrapped = Wrapped(X)
    raw_list = [1, 2, 3]
    for value in (u32, i8, V, wrapped, raw_list, math.sqrt):
        result = python_engine("x", {"x": value})
        assert result is value


def test_python_engine_preserves_custom_array_containers():
    data = {"x": Wrapped(X), "n": Wrapped(N)}
    result = python_engine("x + n", data)
    assert isinstance(result, Wrapped)
    np.testing.assert_array_equal(result.values, X + N)
    reduced = python_engine("sum(x)", data)
    assert isinstance(reduced, Wrapped)
    np.testing.assert_array_equal(reduced.values, X.sum())


def test_python_engine_computes_on_the_elements_of_lists():
    """Python's own operators would concatenate or repeat a list."""
    assert python_engine("a + a", {"a": [1, 2]}).tolist() == [2, 4]
    assert python_engine("a * 2", {"a": (1, 2)}).tolist() == [2, 4]
    assert python_engine("a == b", {"a": [1, 2], "b": [1, 3]}).tolist() == [
        True,
        False,
    ]


class SeriesLike(Wrapped):
    """Stands in for a pandas Series where pandas is not installed: indexed
    by label (`iloc`), with reductions of its own that NumPy's defer to and
    that, like pandas', have no axis -1."""

    iloc = None

    def to_numpy(self):
        return self.values

    def sum(self, axis=None, **kwargs):
        if axis == -1:
            msg = "No axis named -1 for object type Series"
            raise ValueError(msg)
        return self.values.sum(axis=axis, **kwargs)


def test_python_engine_reduces_series_as_their_values():
    series = SeriesLike([1.0, 2.0])
    assert python_engine("sum(s)", {"s": series}) == 3.0
    assert python_engine("max(s)", {"s": series}) == 2.0


def test_python_engine_reduces_pandas_series():
    pd = pytest.importorskip("pandas")
    series = pd.Series([1.0, 2.0], index=[5, 6])
    assert python_engine("sum(s)", {"s": series}) == 3.0
    assert python_engine("max(s)", {"s": series}) == 2.0
    assert python_engine("Length$(s)", {"s": series}, "root") == 2


@pytest.mark.parametrize(
    "expression", ["Sum$(x)", "Max$(x)", "Length$(x)", "x[0]", "Sum$(x + 1)"]
)
def test_python_engine_refuses_per_entry_work_on_object_arrays(expression):
    """A jagged branch read with uproot's library='np' is an array of arrays,
    which NumPy would reduce or index across the entries, silently."""
    jagged = np.empty(2, dtype=object)
    jagged[:] = [np.array([1.0, 2.0]), np.array([3.0])]
    with pytest.raises(TypeError, match="library='ak'"):
        python_engine(expression, {"x": jagged}, "root")


def test_python_engine_computes_elementwise_on_object_arrays():
    jagged = np.empty(2, dtype=object)
    jagged[:] = [np.array([1.0, 2.0]), np.array([3.0])]
    result = python_engine("x * 2", {"x": jagged}, "root")
    assert [entry.tolist() for entry in result] == [[2.0, 4.0], [6.0]]


def test_python_engine_preserves_pandas_series_and_index():
    pd = pytest.importorskip("pandas")
    index = [10, 20, 30, 40]
    frame = pd.DataFrame({"x": X, "n": N}, index=index)
    result = python_engine("x + n", frame)
    assert isinstance(result, pd.Series)
    assert list(result.index) == index
    np.testing.assert_array_equal(result.to_numpy(), X + N)
    bare = python_engine("x", frame)
    assert isinstance(bare, pd.Series)
    assert list(bare.index) == index


def test_python_engine_accepts_numpy_object_arrays():
    """uproot's library='np' for a jagged branch: an array of arrays."""
    pt = np.empty(2, dtype=object)
    pt[0] = np.array([1.0, 2.0])
    pt[1] = np.array([3.0, 4.0, 5.0])
    assert python_engine("pt", {"pt": pt}) is pt
    doubled = python_engine("pt * 2", {"pt": pt})
    assert doubled.dtype == object
    np.testing.assert_array_equal(doubled[0], [2.0, 4.0])
    np.testing.assert_array_equal(doubled[1], [6.0, 8.0, 10.0])


def test_python_engine_allows_callable_values_in_variables():
    fn = math.sin
    assert python_engine("f", {"f": fn}) is fn


def test_numexpr_engine_converts_other_containers_to_numpy():
    data = {"x": Wrapped(X), "n": Wrapped(N)}
    for expression, expected in (("x + n", X + N), ("sum(x)", X.sum())):
        result = numexpr_engine(expression, data)
        assert type(result) is np.ndarray
        np.testing.assert_array_equal(result, expected)


def test_numexpr_engine_dataframe_supplies_numpy_arrays():
    pd = pytest.importorskip("pandas")
    frame = pd.DataFrame({"x": X, "n": N}, index=[10, 20, 30, 40])
    for expression, expected in (("x + n", X + N), ("sum(x)", X.sum())):
        result = numexpr_engine(expression, frame)
        assert type(result) is np.ndarray
        np.testing.assert_array_equal(result, expected)


def test_numexpr_engine_refuses_object_arrays():
    """NumExpr cannot compute on object arrays."""
    pt = np.empty(2, dtype=object)
    pt[0] = np.array([1.0, 2.0])
    pt[1] = np.array([3.0, 4.0])
    with pytest.raises(TypeError, match="library='ak'"):
        numexpr_engine("Sum$(pt)", {"pt": pt}, syntax="root")


def test_any_mapping_like_object_supplies_variables():
    class Columns:
        def __getitem__(self, name):
            return {"x": X}[name]

    np.testing.assert_array_equal(formulate.evaluate("x + 1", Columns()), X + 1)


# --- NumExpr engine: NumExpr typing behavior ---

WIDENED = {
    "int8": "int32",
    "int16": "int32",
    "uint8": "int32",
    "uint16": "int32",
    "uint32": "int64",
    "uint64": "int64",
    "float16": "float32",
    "complex64": "complex128",
}
TYPED = np.array([0, 1, 3, 7])


@pytest.mark.parametrize("dtype", sorted(WIDENED))
def test_numexpr_engine_widens_inputs(dtype):
    result = numexpr_engine("x", {"x": TYPED.astype(dtype)})
    assert result.dtype == WIDENED[dtype]


def test_numexpr_engine_unsigned_integers_do_not_wrap():
    n_jet = np.array([0, 1, 3], dtype=np.uint32)
    result = numexpr_engine("nJet - 1", {"nJet": n_jet})
    assert result.tolist() == [-1, 0, 2]
    assert result.dtype == np.int64


def test_numexpr_engine_small_integers_do_not_overflow():
    x = np.array([200, 10], dtype=np.uint8)
    for expression, expected in (("x * 2", [400, 20]), ("x + x", [400, 20])):
        result = numexpr_engine(expression, {"x": x})
        assert result.tolist() == expected
    result = numexpr_engine("-x", {"x": x})
    assert result.tolist() == [-200, -10]


def test_numexpr_engine_floating_functions_and_literals():
    small = {"x": np.array([12], dtype=np.int8), "y": np.array([4], dtype=np.int16)}
    assert numexpr_engine("exp(x)", small).dtype == np.float64
    assert numexpr_engine("sqrt(y)", small).dtype == np.float64
    assert numexpr_engine("abs(-y)", small).dtype == np.float64
    assert numexpr_engine("sqrt(b)", {"b": np.array([True, False])}).dtype == np.float32

    data = {"n": np.array([1, 2], dtype=np.int32), "f": np.ones(2, dtype=np.float32)}
    result = numexpr_engine("n + 3000000000", data)
    assert result.tolist() == [3000000001, 3000000002]
    assert result.dtype == np.int64
    assert numexpr_engine("f * 0.5", data).dtype == np.float64
    assert numexpr_engine("f * pi", data).dtype == np.float64
    assert numexpr_engine("f * 2", data).dtype == np.float32
    assert numexpr_engine("n * 2", data).dtype == np.int32
    assert numexpr_engine("complex(f, f)", data).dtype == np.complex128
    assert numexpr_engine("where(n > 1, 1, 0)", data).dtype == np.int32


@pytest.mark.parametrize("dtype", sorted(WIDENED))
@pytest.mark.parametrize("jagged", [False, True], ids=["flat", "jagged"])
def test_numexpr_engine_widens_awkward_inputs(dtype, jagged):
    """awkward's NumExpr wrapper casts 'safe' unless told otherwise, which
    refuses the uint64 that plain NumExpr reads as an int64."""
    values = TYPED.astype(dtype)
    x = ak.unflatten(values, [2, 0, 2]) if jagged else ak.Array(values)
    result = numexpr_engine("x + 1", {"x": x})
    assert ak.to_list(ak.flatten(result, axis=None)) == [1, 2, 4, 8]
    assert _awkward_dtype(result) == WIDENED[dtype]


def test_numexpr_engine_awkward_empty_is_float64():
    result = numexpr_engine("where(x > 1, x, 0)", {"x": ak.Array([])})
    assert str(ak.type(result)) == "0 * float64"


@pytest.mark.parametrize(
    "expression",
    [
        "9223372036854775807 + 1",
        "4611686018427387904 * 4",
    ],
)
def test_numexpr_engine_literals_that_leave_int64_raise(expression):
    with pytest.raises(OverflowError):
        numexpr_engine(expression)


def test_documented_engine_differences():
    """Differences between Python/NumPy and NumExpr documented in issues.rst."""
    data = {"n": np.array([2**24 + 1], dtype=np.int32), "f": np.ones(1, np.float32)}
    assert python_engine("n * f", data).dtype == np.float64
    assert numexpr_engine("n * f", data).dtype == np.float32

    z = {"z": np.array([3 + 4j])}
    assert python_engine("abs(z)", z).tolist() == [5.0]
    assert numexpr_engine("abs(z)", z).tolist() == [5 + 0j]

    b = {"b": np.array([True, False])}
    for expression, python_dtype, numexpr_dtype in (
        ("conj(b)", "int8", "complex128"),
        ("real(b)", "bool", "float64"),
        ("imag(b)", "bool", "float64"),
    ):
        assert python_engine(expression, b).dtype == python_dtype
        assert numexpr_engine(expression, b).dtype == numexpr_dtype

    z2 = {"z": np.array([1 + 2j, 1 + 1j])}
    np.testing.assert_array_equal(
        python_engine("z > complex(1, 1.5)", z2), [True, False]
    )
    with pytest.raises(NotImplementedError):
        numexpr_engine("z > complex(1, 1.5)", z2)
    for engine in _evaluation.ENGINES:
        assert formulate.evaluate("min(z)", z2, engine=engine) == 1 + 1j
        assert formulate.evaluate("max(z)", z2, engine=engine) == 1 + 2j


# --- D9: The Mapping contract on variables ---


class _StrictVariables(Mapping):
    """Records every __getitem__ and __contains__ call, and fails on
    __iter__, __len__, or any unexpected key."""

    def __init__(self, data, allowed_getitem, allowed_contains=()):
        self._data = data
        self._allowed_getitem = set(allowed_getitem)
        self._allowed_contains = set(allowed_contains)
        self.getitem_calls = []
        self.contains_calls = []

    def __getitem__(self, key):
        self.getitem_calls.append(key)
        assert key in self._allowed_getitem, f"unexpected __getitem__({key!r})"
        return self._data[key]

    def __contains__(self, key):
        self.contains_calls.append(key)
        assert key in self._allowed_contains, f"unexpected __contains__({key!r})"
        return key in self._data

    def __iter__(self):
        msg = "evaluate() must not iterate over variables"
        raise AssertionError(msg)

    def __len__(self):
        msg = "evaluate() must not call len() on variables"
        raise AssertionError(msg)


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_variables_contract_reads_only_needed_keys(engine):
    variables = _StrictVariables(
        {"x": X, "y": Y, "unused": N},
        allowed_getitem={"x", "y"},
    )
    np.testing.assert_allclose(
        formulate.evaluate("x + x + y", variables, engine=engine), X + X + Y
    )
    assert variables.getitem_calls == ["x", "y"]
    assert variables.contains_calls == []


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_variables_contract_checks_bare_constants_with_contains_only(engine):
    variables = _StrictVariables(
        {"x": X, "y": Y, "unused": N},
        allowed_getitem={"x", "y"},
        allowed_contains={"pi"},
    )
    np.testing.assert_allclose(
        formulate.evaluate("pi * x + pi * y", variables, engine=engine),
        np.pi * X + np.pi * Y,
    )
    assert variables.getitem_calls == ["x", "y"]
    assert variables.contains_calls == ["pi"]


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_variables_contract_does_not_check_explicit_constants(engine):
    variables = _StrictVariables(
        {"x": X, "pi": N, "unused": N},
        allowed_getitem={"x"},
    )
    np.testing.assert_allclose(
        formulate.evaluate("TMath::Pi() * x", variables, syntax="root", engine=engine),
        np.pi * X,
    )
    assert variables.getitem_calls == ["x"]
    assert variables.contains_calls == []


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_variables_contract_dotted_lookup(engine):
    variables = _StrictVariables(
        {"x": X, "a": {"b": Y}, "unused": N},
        allowed_getitem={"a.b", "a", "x"},
    )
    np.testing.assert_allclose(
        formulate.evaluate("x + a.b", variables, engine=engine), X + Y
    )
    assert variables.getitem_calls == ["x", "a.b", "a"]
    assert variables.contains_calls == []


# --- ROOT's multiple outputs ---


def test_colon_gives_a_flat_tuple():
    result = python_engine("x:y:x+y", syntax="root")
    assert isinstance(result, tuple)
    assert len(result) == 3
    for got, expected in zip(result, (X, Y, X + Y), strict=True):
        np.testing.assert_array_equal(got, expected)


def test_colon_keeps_each_output_native():
    first, second = formulate.evaluate("1:x", {"x": X}, syntax="root")
    assert first == 1
    assert type(first) is int
    assert second is X


# --- Per-entry semantics on rectangular arrays ---

M = np.arange(6.0).reshape(3, 2)


def test_length_counts_per_entry():
    np.testing.assert_array_equal(
        python_engine("Length$(m)", {"m": M}, "root"), [2, 2, 2]
    )
    assert python_engine("Length$(x)", syntax="root") == len(X)


def test_length_of_a_scalar_is_an_error():
    with pytest.raises(ValueError, match="needs an array"):
        formulate.evaluate("Length$(1)", syntax="root")


def test_indexing_selects_within_each_entry():
    np.testing.assert_array_equal(python_engine("m[1]", {"m": M}, "root"), M[:, 1])
    cube = np.arange(24.0).reshape(2, 3, 4)
    np.testing.assert_array_equal(
        python_engine("c[2][3]", {"c": cube}, "root"), cube[:, 2, 3]
    )


def test_indexing_past_the_end_raises():
    with pytest.raises(IndexError):
        python_engine("m[2]", {"m": M}, "root")


@pytest.mark.parametrize(
    ("index", "written"),
    [
        ("n", "n"),
        ("1.0", "1.0"),
        ("n - 1", "n - 1"),
        ("+1", "+1"),
        # Not a negative integer, so not reported as one.
        ("-1.5", "-1.5"),
        # Starts with a parenthesis that does not enclose all of it.
        ("(n + 1)[0]", "(n + 1)[0]"),
    ],
)
def test_only_literal_indices_are_supported(index, written):
    """The index is named as written in ROOT, not in the AST's canonical form."""
    expected = (
        "Only non-negative integer literals can be used as indices in the "
        f"Python engine, not {written}."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        python_engine(f"m[{index}]", {"m": M, "n": N}, "root")


def test_negative_indices_say_they_are_unsupported():
    with pytest.raises(
        ValueError, match=r"not -1; negative indices are not supported\.$"
    ):
        python_engine("m[-1]", {"m": M}, "root")


def test_negative_literal_indices_are_rejected():
    """The parser reads `-1` as a negation, but a literal built directly can
    be negative, and NumPy would read it as counting from the end."""
    node = formulate.AST.Matrix(formulate.AST.Symbol("m"), (formulate.AST.Literal(-1),))
    with pytest.raises(
        ValueError, match=r"not -1; negative indices are not supported\.$"
    ):
        node.evaluate({"m": M})


@pytest.mark.parametrize(
    ("expression", "variables", "ndim"),
    [
        ("x[0]", {"x": X}, "1 dimension"),
        ("x[0]", {"x": ak.Array([1.0, 2.0])}, "1 dimension"),
        ("m[0][1]", {"m": M}, "2 dimensions"),
        ("w[0][1][0]", {"w": NESTED_VALUES}, "3 dimensions"),
        ("(x + 1)[0]", {"x": X}, "1 dimension"),
        ("2[0]", None, "0 dimensions"),
    ],
)
def test_indexing_without_an_axis_to_index_says_why(expression, variables, ndim):
    """The first axis is the entries, so `x[0]` needs a second one.

    NumPy would report two indices where one was written, and awkward an axis
    past the array's depth.
    """
    with pytest.raises(IndexError, match=f"has {ndim}\\. The first axis") as info:
        python_engine(expression, variables, "root")
    message = str(info.value)
    assert message.startswith(f"Cannot compute {expression}, since ")
    count = expression.count("[")
    assert f"needs at least {count + 1}, such as a 2-D or jagged array" in message


def test_indexing_entries_of_different_depths_says_why():
    """Awkward gives such a union array no depth, reporting -1."""
    with pytest.raises(
        IndexError,
        match=r"^Cannot compute u\[0\], since the entries of u have different depths",
    ):
        python_engine("u[0]", {"u": ak.Array([[1, 2], 3, [4]])}, "root")


def test_indexing_a_jagged_array_past_the_end_is_still_missing():
    """The dimension check does not turn a short entry into an error."""
    assert python_engine("v[2]", {"v": V}, "root").to_list() == [3.0, None, None]


# --- Jagged semantics, as measured in ROOT ---

JAGGED_CASES = [
    ("Sum$(v)", [6.0, 0.0, 9.0]),
    ("Min$(v)", [1.0, 0.0, 4.0]),
    ("Max$(v)", [3.0, 0.0, 5.0]),
    ("Length$(v)", [3, 0, 2]),
    # ROOT produces no value for an entry too short to have the position
    ("v[1]", [2.0, None, 5.0]),
    ("s + v", [[8.0, 9.0, 10.0], [], [11.0, 12.0]]),
    ("Sum$(v) + v", [[7.0, 8.0, 9.0], [], [13.0, 14.0]]),
    ("Sum$(v > 2)", [1, 0, 2]),
    ("TMath::Sqrt(v)", [[1.0, math.sqrt(2), math.sqrt(3)], [], [2.0, math.sqrt(5)]]),
]


@pytest.mark.parametrize(("expression", "expected"), JAGGED_CASES)
def test_jagged_arrays_follow_root(expression, expected):
    result = python_engine(expression, {"v": V, "s": S}, "root")
    assert isinstance(result, ak.Array)
    assert result.to_list() == expected


@pytest.mark.parametrize(
    ("expression", "syntax"),
    [
        ("s + v", "root"),
        ("v * s", "root"),
        ("TMath::Sqrt(v)", "root"),
        ("v > 2 && v < 5", "root"),
        ("!(v > 2)", "root"),
        ("where(v > 2, v, 0)", "numexpr"),
    ],
)
def test_numexpr_engine_handles_jagged_arrays(expression, syntax):
    """Through awkward's own NumExpr wrapper, which plain NumExpr cannot replace:
    it only reads arrays NumPy can make rectangular."""
    data = {"v": V, "s": S}
    result = formulate.evaluate(expression, data, syntax=syntax, engine="numexpr")
    assert isinstance(result, ak.Array)
    assert result.to_list() == python_engine(expression, data, syntax).to_list()


def test_numexpr_engine_keeps_missing_values():
    with_none = ak.Array([[1.0, None], [], [2.0]])
    result = formulate.evaluate("v * 2", {"v": with_none}, engine="numexpr")
    assert result.to_list() == [[2.0, None], [], [4.0]]


def test_numexpr_engine_keeps_the_array_library():
    """awkward in, awkward out; NumPy in, NumPy out."""
    flat = ak.Array([1.0, 2.0])
    assert isinstance(
        formulate.evaluate("x * 2", {"x": flat}, engine="numexpr"), ak.Array
    )
    assert isinstance(
        formulate.evaluate("x * 2", {"x": np.array([1.0, 2.0])}, engine="numexpr"),
        np.ndarray,
    )


# A vector<vector<double>> branch. ROOT reduces everything in an entry, as
# test_constants.py checks against TTreeFormula.
NESTED = NESTED_VALUES

NESTED_CASES = [
    ("Sum$(w)", [6.0, 0.0, 4.0, 26.0]),
    ("Min$(w)", [1.0, 0.0, 4.0, 5.0]),
    ("Max$(w)", [3.0, 0.0, 4.0, 8.0]),
    ("Length$(w)", [3, 0, 1, 4]),
    ("prod(w)", [6.0, 1.0, 4.0, 1680.0]),
    ("Sum$(w > 2)", [1, 0, 1, 4]),
    # The second entry has no w[0]: that is a missing value, as it is
    # without the Sum$, where ROOT gives a Sum$ of nothing, 0.
    ("Sum$(w[0])", [3.0, None, 0.0, 18.0]),
]


@pytest.mark.parametrize(("expression", "expected"), NESTED_CASES)
def test_reductions_of_nested_entries_reduce_all_of_them(expression, expected):
    result = python_engine(expression, {"w": NESTED}, "root")
    assert result.to_list() == expected


def test_reductions_of_nested_entries_keep_missing_entries_and_dtype():
    nested = ak.values_astype(ak.Array([[[1, 2], [None]], None, [[]]]), np.float32)
    assert python_engine("Min$(w)", {"w": nested}, "root").to_list() == [1, None, 0]
    assert python_engine("Length$(w)", {"w": nested}, "root").to_list() == [3, None, 0]
    result = python_engine("Sum$(w)", {"w": nested}, "root")
    assert str(ak.type(result)) == "3 * ?float32"


def test_reductions_of_fixed_size_entries_reduce_all_of_them():
    """A fixed-size branch such as `x[2][3]/D`, which ROOT totals per entry."""
    cube = np.arange(24.0).reshape(4, 2, 3)
    data = {"c": cube}
    for function in ("Sum$", "Min$", "Max$"):
        reduce = {"Sum$": np.sum, "Min$": np.min, "Max$": np.max}[function]
        np.testing.assert_array_equal(
            python_engine(f"{function}(c)", data, "root"), reduce(cube, axis=(1, 2))
        )
    np.testing.assert_array_equal(python_engine("Length$(c)", data, "root"), [6] * 4)
    empty = {"c": np.zeros((3, 0, 2), dtype=np.float32)}
    result = python_engine("Min$(c)", empty, "root")
    assert result.tolist() == [0.0] * 3
    assert result.dtype == np.float32
    np.testing.assert_array_equal(python_engine("Length$(c)", empty, "root"), [0] * 3)


def test_jagged_indexing_two_levels_deep():
    nested = ak.Array([[[1.0, 2.0], [3.0]], [[4.0]], []])
    result = python_engine("w[0][1]", {"w": nested}, "root")
    assert result.to_list() == [2.0, None, None]


def test_awkward_record_array_supplies_variables():
    events = ak.zip({"pt": V, "met": S}, depth_limit=1)
    result = formulate.evaluate("Sum$(pt > met - 4)", events, syntax="root")
    assert result.to_list() == [0, 0, 2]
    with pytest.raises(NameError, match="eta"):
        formulate.evaluate("eta", events)


# --- Errors ---


def test_missing_variables_are_all_reported():
    with pytest.raises(NameError, match=r"for: a, b\."):
        formulate.evaluate("a + x * b", {"x": X})


def test_variables_are_required_when_the_expression_has_any():
    with pytest.raises(NameError, match="for: x"):
        formulate.evaluate("x + 1")


def test_unsupported_function_names_the_engine():
    with pytest.raises(
        ValueError, match='"besseli0" is not supported in the Python engine'
    ):
        python_engine("TMath::BesselI0(x)", syntax="root")


def test_unsupported_construct_is_found_before_any_computation(monkeypatch):
    """The whole tree is checked first, so nothing is computed for nothing."""
    calls = []
    operators, _, _ = _evaluation._python_tables()
    monkeypatch.setitem(operators, "add", lambda *args: calls.append(args))
    with pytest.raises(ValueError, match="not supported"):
        python_engine("(x + y) * TMath::BesselI0(x)", syntax="root")
    assert calls == []


def test_unsupported_construct_is_reported_before_missing_variables():
    with pytest.raises(ValueError, match="not supported"):
        formulate.evaluate("TMath::BesselI0(x)", syntax="root")
    with pytest.raises(ValueError, match="not supported"):
        formulate.evaluate("TMath::Min(x, y)", syntax="root", engine="numexpr")


def test_unknown_engine():
    with pytest.raises(ValueError, match="Unknown engine 'jax'"):
        formulate.evaluate("1", engine="jax")


def test_unknown_syntax():
    with pytest.raises(ValueError, match="Unknown syntax 'cpp'"):
        formulate.evaluate("1", syntax="cpp")


def test_syntax_is_checked_for_a_parsed_expression_too():
    parsed = formulate.from_root("x + 1")
    with pytest.raises(ValueError, match="Unknown syntax 'bogus'"):
        formulate.evaluate(parsed, DATA, syntax="bogus")


@pytest.mark.parametrize("expression", [5, None, b"x + 1"])
def test_expression_must_be_a_string_or_parsed(expression):
    with pytest.raises(TypeError, match="string or a parsed expression"):
        formulate.evaluate(expression, DATA)


def test_syntax_selects_the_parser():
    """`^` is XOR in NumExpr and a power in ROOT."""
    a, b = np.array([True, False]), np.array([True, True])
    np.testing.assert_array_equal(formulate.evaluate("a ^ b", {"a": a, "b": b}), a ^ b)
    np.testing.assert_array_equal(
        formulate.evaluate("x ^ 2", {"x": X}, syntax="root"), X**2
    )


def test_parse_errors_propagate():
    with pytest.raises(formulate.ParseError):
        formulate.evaluate("x &&", syntax="root")


ROOT_HINT = "This is valid ROOT syntax. If it was written for ROOT, pass syntax='root'."


@pytest.mark.parametrize("expression", ["a && b", "a || !b", "a:b"])
def test_root_syntax_is_suggested_when_python_fails(expression):
    with pytest.raises(formulate.ParseError) as info:
        formulate.evaluate(expression, {"a": X, "b": Y, "x": M})
    message = str(info.value)
    assert ROOT_HINT in message
    # It comes first, ahead of the suggestions for rewriting as Python, which
    # are kept.
    suggestions = message.split("how to fix the error:\n")[1]
    assert suggestions.startswith(f"- {ROOT_HINT}")


@pytest.mark.parametrize("expression", ["a && b", "a || !b", "x[0] > 1", "a:b"])
def test_root_syntax_is_suggested_when_numexpr_fails(expression):
    with pytest.raises(formulate.ParseError) as info:
        formulate.evaluate(expression, {"a": X, "b": Y, "x": M}, syntax="numexpr")
    message = str(info.value)
    assert ROOT_HINT in message
    suggestions = message.split("how to fix the error:\n")[1]
    assert suggestions.startswith(f"- {ROOT_HINT}")


def test_numexpr_suggestions_are_kept_with_the_root_hint():
    with pytest.raises(formulate.ParseError, match="Use '&' instead of '&&'"):
        formulate.evaluate("a && b", {"a": X, "b": Y})


@pytest.mark.parametrize(
    "expression",
    [
        # Valid in neither language.
        "a &&",
        "a and b",
        # Valid ROOT syntax, but not a valid expression.
        "Foo(a) && b",
        # ROOT reads these as C++ does, `(0 < x) < 1`, which is not what a
        # chained comparison means to someone who wrote it for NumExpr.
        "0 < x < 1",
        "0 < x < 1 && a",
        "a == b != x",
        # `^` is a power in ROOT and XOR in NumExpr.
        "a ^ b && x",
        "a ** b ^ 2 || x",
        # `&` and `|` bind looser than a comparison in ROOT and tighter in
        # NumExpr, so ROOT reads these as `a & (b == 0)` and `(a == b) | x`.
        "a & b == 0 && x",
        "a == b | x && a",
    ],
)
def test_root_syntax_is_not_suggested_when_it_would_not_help(expression):
    with pytest.raises(formulate.ParseError) as info:
        formulate.evaluate(expression, {"a": X, "b": Y, "x": X})
    assert "syntax='root'" not in str(info.value)


def test_root_syntax_is_only_suggested_by_evaluate():
    """`from_numexpr` was asked for NumExpr, and has no `syntax` to pass."""
    with pytest.raises(formulate.ParseError) as info:
        formulate.from_numexpr("a && b")
    assert "syntax='root'" not in str(info.value)


@pytest.mark.parametrize("expression", ["a ** 2 > 1 && b", "(a & b) && x"])
def test_root_syntax_is_suggested_where_both_languages_agree(expression):
    """A power spelled `**`, and `&` without a comparison as an operand, mean
    the same in both."""
    with pytest.raises(formulate.ParseError, match=re.escape(ROOT_HINT)):
        formulate.evaluate(expression, {"a": X, "b": Y, "x": X})


def test_a_parenthesized_comparison_of_comparisons_still_gets_the_hint():
    """Only a comparison whose operand is a comparison is held back, so one
    nested inside another operation is no reason to suppress the hint."""
    with pytest.raises(formulate.ParseError, match=re.escape(ROOT_HINT)):
        formulate.evaluate("(a < b) + (b < x) > 0 && a", {"a": X, "b": Y, "x": X})


# --- Optional dependencies ---


@pytest.mark.parametrize("package", ["numpy", "numexpr"])
def test_missing_engine_library_says_how_to_install_it(monkeypatch, package):
    monkeypatch.setitem(sys.modules, package, None)
    with pytest.raises(
        ModuleNotFoundError, match=rf'pip install "formulate\[{package}\]"'
    ):
        getattr(extras, package)()


@pytest.mark.parametrize("package", ["numpy", "numexpr"])
def test_extras_return_the_module(package):
    assert getattr(extras, package)() is sys.modules[package]


def test_numexpr_function_table_is_covered_by_the_python_engine():
    """What the NumExpr engine can run, the Python engine can too, but `contains`."""
    _, functions, _ = _evaluation._python_tables()
    assert set(NUMEXPR_FUNCTIONS) - set(functions) == {"contains"}


# --- Warnings and edge cases ---


@pytest.mark.parametrize("variables", [[1, 2], 42], ids=["list", "int"])
def test_variables_of_the_wrong_type_are_not_reported_as_missing(variables):
    with pytest.raises(TypeError):
        formulate.evaluate("x + 1", variables)


def test_python_engine_does_not_suppress_numpy_warnings():
    """Division by zero and invalid operations emit NumPy's native
    RuntimeWarning in the Python engine."""
    x = np.array([0.0, 2.0, -1.0])
    with pytest.warns(RuntimeWarning, match="divide by zero"):
        result = python_engine("1 / x", {"x": x})
    assert np.isinf(result[0])

    with pytest.warns(RuntimeWarning, match="invalid value"):
        result = python_engine("0 / x", {"x": x})
    assert np.isnan(result[0])

    with pytest.warns(RuntimeWarning, match="divide by zero"):
        result = python_engine("where(x > 0, 1 / x, 0)", {"x": x})
    np.testing.assert_array_equal(result, [0.0, 0.5, 0.0])

    with pytest.warns(RuntimeWarning, match="divide by zero"):
        jagged = python_engine("1 / v", {"v": ak.Array([[0.0, 2.0], []])})
    assert jagged.to_list() == [[math.inf, 0.5], []]


def test_numexpr_engine_division_by_zero_does_not_warn():
    x = np.array([0.0, 2.0, -1.0])
    np.testing.assert_array_equal(
        numexpr_engine("where(x > 0, 1 / x, 0)", {"x": x}), [0.0, 0.5, 0.0]
    )
    assert np.isinf(numexpr_engine("1 / x", {"x": x})[0])
    assert np.isnan(numexpr_engine("0 / x", {"x": x})[0])


def test_overflow_still_follows_numpy_settings():
    with pytest.raises(RuntimeWarning, match="overflow"):
        formulate.evaluate("x * 1e308", {"x": np.array([10.0])})


# --- Function arity ---


def python_engine_functions():
    _, functions, _ = _evaluation._python_tables()
    return set(functions)


def test_arity_table_covers_every_function_an_engine_runs():
    assert set(ARITIES) == python_engine_functions() | set(NUMEXPR_FUNCTIONS)


def call(function, count):
    """`function` applied to `count` arguments; NumExpr's `where` wants a
    boolean condition first, and `round`'s second argument is a scalar int."""
    if function == "round" and count == 2:
        return Call(function, (Symbol("x"), Literal(1)))
    first = "c" if function == "where" else "x"
    names = [first, *["x"] * (count - 1)] if count else []
    return Call(function, tuple(Symbol(name) for name in names))


ARITY_DATA = {"x": X + 4, "c": X > 0}
UNIT_DOMAIN = {"arccos", "arcsin", "arctanh"}


@pytest.mark.parametrize("function", sorted(python_engine_functions()))
def test_arity_table_matches_the_python_engine(function):
    """Every function runs with the count(s) the table gives, and no other."""
    expected = ARITIES[function]
    allowed = expected if isinstance(expected, tuple) else (expected,)
    data = (
        {"x": np.array([0.25, 0.5]), "c": np.array([True, False])}
        if function in UNIT_DOMAIN
        else ARITY_DATA
    )
    for count in allowed:
        call(function, count).evaluate(data)
    pattern = (
        rf"takes {' or '.join(str(n) for n in allowed)} arguments"
        if isinstance(expected, tuple)
        else rf"takes {expected} argument"
    )
    for count in (min(allowed) - 1, max(allowed) + 1):
        with pytest.raises(ValueError, match=pattern):
            call(function, count).evaluate(data)


@pytest.mark.parametrize(
    "function", sorted(set(NUMEXPR_FUNCTIONS) - {"contains", "pow"})
)
def test_arity_table_matches_the_numexpr_engine(function):
    expected = ARITIES[function]
    if function == "round":
        call(function, 1).evaluate(ARITY_DATA, engine="numexpr")
        for count in (0, 2):
            with pytest.raises(ValueError, match="takes 1 argument"):
                call(function, count).evaluate(ARITY_DATA, engine="numexpr")
        return
    call(function, expected).evaluate(ARITY_DATA, engine="numexpr")
    with pytest.raises(ValueError, match=rf"takes {expected} argument"):
        call(function, expected + 1).evaluate(ARITY_DATA, engine="numexpr")


def test_contains_arity_is_checked_by_the_numexpr_engine():
    strings = np.array([b"abc", b"xyz"])
    result = formulate.evaluate(
        "contains(s, s)", {"s": strings}, syntax="numexpr", engine="numexpr"
    )
    np.testing.assert_array_equal(result, [True, True])
    with pytest.raises(ValueError, match='"contains" takes 2 arguments, not 1'):
        formulate.evaluate(
            "contains(s)", {"s": strings}, syntax="numexpr", engine="numexpr"
        )


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_an_extra_argument_does_not_overwrite_an_array(engine):
    """NumPy would take it as `out=` and write the result into it."""
    y = Y.copy()
    with pytest.raises(ValueError, match='"sqrt" takes 1 argument, not 2'):
        formulate.evaluate("sqrt(x, y)", {"x": X, "y": y}, engine=engine)
    np.testing.assert_array_equal(y, Y)


def test_arity_errors_use_the_spelling_the_user_wrote():
    with pytest.raises(ValueError, match='"TMath::Min" takes 2 arguments, not 1'):
        python_engine("TMath::Min(x)", syntax="root")
    with pytest.raises(ValueError, match='"where" takes 3 arguments, not 1'):
        python_engine("where(x > 2)")


def test_arity_is_checked_before_any_computation(monkeypatch):
    calls = []
    operators, _, _ = _evaluation._python_tables()
    monkeypatch.setitem(operators, "add", lambda *args: calls.append(args))
    with pytest.raises(ValueError, match="takes 1 argument"):
        python_engine("(x + y) * sum(x, y)")
    assert calls == []


# --- Constants and variables of the same name ---


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize("syntax", ["numexpr", "root"])
@pytest.mark.parametrize(
    "variables",
    [
        {"tau": X},
        ak.Array({"tau": X}),
        np.zeros(4, dtype=[("tau", "f8")]),
    ],
    ids=["dict", "awkward", "structured"],
)
def test_a_constant_cannot_hide_a_variable(variables, syntax, engine):
    with pytest.raises(ValueError, match="'tau' is read as the constant 'tau'"):
        formulate.evaluate("tau > 3", variables, syntax=syntax, engine=engine)


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize(
    "variables",
    [
        {"tau": X},
        ak.Array({"tau": X}),
        np.zeros(4, dtype=[("tau", "f8")]),
    ],
    ids=["dict", "awkward", "structured"],
)
def test_python_syntax_variables_shadow_bare_constants(variables, engine):
    expected = variables["tau"] > 3
    actual = formulate.evaluate("tau > 3", variables, syntax="python", engine=engine)
    np.testing.assert_array_equal(actual, expected)


def test_python_syntax_explicit_constants_are_not_shadowed():
    data = {"pi": np.array([1.0, 2.0])}
    np.testing.assert_allclose(
        formulate.evaluate("np.pi + pi", data), np.pi + data["pi"]
    )
    # True and False are keywords in Python and cannot be shadowed
    with pytest.raises(ValueError, match="'True' is read as the constant 'true'"):
        formulate.evaluate("True", {"True": np.array([0])})


def test_a_constant_cannot_hide_a_variable_under_another_spelling():
    with pytest.raises(ValueError, match="'twopi' is read as the constant 'tau'"):
        formulate.evaluate("twopi * x", {"twopi": X, "x": X}, syntax="numexpr")


@pytest.mark.parametrize(
    "variables",
    [
        {"x": X},
        ak.Array({"x": X}),
        np.array(list(zip(X, strict=True)), dtype=[("x", "f8")]),
    ],
    ids=["dict", "awkward", "structured"],
)
def test_constants_are_used_when_no_variable_shares_their_name(variables):
    np.testing.assert_allclose(
        formulate.evaluate("pi * x", variables), np.pi * X, rtol=1e-15
    )


@pytest.mark.parametrize("variables", [[1, 2], 42, np.array([1, 2])])
def test_constants_with_variables_that_cannot_be_indexed_by_name(variables):
    """Nothing is read from them, so there is nothing for a constant to hide."""
    assert formulate.evaluate("pi", variables) == math.pi


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize(
    ("expression", "syntax"),
    [
        ("TMath::TwoPi() - phi", "root"),
        ("TMath::Pi() * phi", "root"),
        ("TMath::C() * phi", "root"),
        ("c() * phi", "numexpr"),
        ("twopi - phi", "numexpr"),
    ],
)
def test_a_constant_not_written_as_that_name_hides_nothing(expression, syntax, engine):
    """tau-lepton branches are common, and a constant written as a call, or
    under another name, could never have meant them."""
    events = ak.Array(
        {"phi": [0.1, 0.2], "tau": [[1.0], []], "pi": [1, 2], "c": [3, 4]}
    )
    result = formulate.evaluate(expression, events, syntax=syntax, engine=engine)
    assert len(result) == 2


def test_a_constant_written_as_a_bare_name_is_checked_in_any_container():
    class Columns:
        """Indexable by name, but with no other way to ask about a name."""

        def __getitem__(self, name):
            return {"pi": X, "x": X}[name]

    with pytest.raises(ValueError, match="'pi' is read as the constant 'pi'"):
        formulate.evaluate("pi * x", Columns(), syntax="numexpr")
    np.testing.assert_allclose(
        formulate.evaluate("tau * x", Columns(), syntax="numexpr"), 2 * np.pi * X
    )
    # In Python syntax, the variable shadows the bare constant instead.
    np.testing.assert_allclose(formulate.evaluate("pi * x", Columns()), X * X)
    np.testing.assert_allclose(formulate.evaluate("tau * x", Columns()), 2 * np.pi * X)


def test_checking_for_a_constant_reads_no_data():
    """A lazily loaded column is not loaded just to be checked for."""

    class Lazy(dict):
        def __getitem__(self, name):
            read.append(name)
            return super().__getitem__(name)

    read = []
    variables = Lazy(x=X, tau=X)
    with pytest.raises(ValueError, match="'tau' is read"):
        formulate.evaluate("tau * x", variables, syntax="numexpr")
    formulate.evaluate("pi * x", variables, syntax="numexpr")
    assert set(read) == {"x"}

    # In Python syntax, an absent constant is still never read via __getitem__.
    read.clear()
    formulate.evaluate("pi * x", variables)
    assert set(read) == {"x"}


def test_the_spelling_of_a_constant_is_recorded_only_for_bare_names():
    """And it leaves the tree canonical: every rendering uses the name."""
    assert formulate.from_numexpr("twopi").bare_name == "twopi"
    assert formulate.from_root("tau").bare_name == "tau"
    assert formulate.from_root("TMath::TwoPi()").bare_name is None
    assert formulate.from_root("x").bare_name is None
    assert formulate.from_numexpr("twopi").to_root() == "TMath::TwoPi()"
    assert repr(formulate.from_numexpr("twopi")) == "Symbol(name='tau')"


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_evaluating_expression_parsed_with_variables_allows_constant_names(engine):
    data = {"pi": np.array([1.0, 2.0]), "x": np.array([10.0, 20.0])}
    expr = formulate.from_root("TMath::Pi() + pi + x", variables=data)
    np.testing.assert_allclose(
        expr.evaluate(data, engine=engine), np.pi + data["pi"] + data["x"]
    )
    expr_ne = formulate.from_numexpr("pi + x", variables=data)
    np.testing.assert_allclose(
        expr_ne.evaluate(data, engine=engine), data["pi"] + data["x"]
    )


# --- The NumExpr engine's limits ---


@pytest.mark.parametrize(
    "expression", ["sum(x) + 1", "1 + sum(x)", "sum(sum(x))", "where(x > 0, max(x), 0)"]
)
def test_numexpr_engine_reduces_only_at_the_root(expression):
    with pytest.raises(ValueError, match=r"outermost operation.*engine='python'"):
        numexpr_engine(expression)


def test_numexpr_engine_does_not_blame_a_variable_outside_the_reduction():
    data = {"x": X, "y": np.ones((4, 2))}
    with pytest.raises(ValueError, match="outermost") as info:
        numexpr_engine("sum(x) + y", data)
    assert "'y'" not in str(info.value)
    np.testing.assert_array_equal(python_engine("sum(x) + y", data), X.sum() + 1)


def test_numexpr_engine_explains_a_too_deeply_nested_expression():
    expression = " + ".join(["x"] * 250)
    with pytest.raises(ValueError, match=r"nested parentheses.*engine='python'"):
        numexpr_engine(expression)
    np.testing.assert_array_equal(python_engine(expression), X * 250)


def test_numexpr_engine_reports_other_missing_operations_as_they_are():
    with pytest.raises(NotImplementedError, match="invert_dd"):
        numexpr_engine("~x")


# --- ROOT syntax computes as TTreeFormula does: in floating point ---

A = np.array([0.0, 2.0, 3.0])
B = np.array([2.0, 0.0, 3.0])

ROOT_BOOLEAN_ARITHMETIC = [
    ("(a > 1) + (b > 1)", [1, 1, 2]),
    ("(a > 1) + (b > 1) == 2", [False, False, True]),
    ("(a > 1) - (b > 1)", [-1, 1, 0]),
    ("(a > 1) * (b > 1)", [0, 0, 1]),
    ("(a > 1) / (b >= 0)", [0.0, 1.0, 1.0]),
    ("(a > 1) % (b >= 0)", [0, 0, 0]),
    ("(a > 1) / 2", [0.0, 0.5, 0.5]),
    ("(a > 1) % 2", [0, 1, 1]),
    ("-(a > 1)", [0, -1, -1]),
    ("+(a > 1)", [0, 1, 1]),
    ("(a > 1) ^ (b > 1)", [0, 1, 1]),
    ("true + true", 2),
]


@pytest.mark.parametrize(("expression", "expected"), ROOT_BOOLEAN_ARITHMETIC)
def test_root_syntax_booleans_count_as_numbers_in_arithmetic(expression, expected):
    """In ROOT syntax, booleans are numbers in arithmetic, as in TTreeFormula,
    so `(a > 1) + (b > 1)` counts passed cuts. They become float32, which holds
    0 and 1 exactly."""
    result = formulate.evaluate(expression, {"a": A, "b": B}, syntax="root")
    np.testing.assert_array_equal(result, expected)
    if "==" in expression:
        assert result.dtype == bool
    else:
        assert np.asarray(result).dtype == np.float32


@pytest.mark.parametrize(
    ("expression", "data", "expected", "dtype"),
    [
        # An unsigned 0 minus 1 is -1 in ROOT, not 4294967295.
        ("u - 1", {"u": np.array([0, 5], dtype=np.uint32)}, [-1, 4], np.float64),
        ("-u", {"u": np.array([0, 5], dtype=np.uint32)}, [0, -5], np.float64),
        # A negative power of an integer is a fraction, not an error.
        ("n^-1", {"n": np.array([1, 2])}, [1.0, 0.5], np.float64),
        ("pow(n, -1)", {"n": np.array([1, 2])}, [1.0, 0.5], np.float64),
        # A function takes a double: no int8 wraparound in abs.
        ("abs(a)", {"a": np.array([-128], dtype=np.int8)}, [128], np.float64),
        ("Sum$(v)", {"v": np.array([[1, 2], [3, 4]])}, [3, 7], np.float64),
        # An index into an integer array is read as a double too.
        ("v[0] - 2", {"v": np.array([[1, 2]], dtype=np.uint8)}, [-1], np.float64),
        # A float keeps its own type, as do integer literals next to it.
        ("f * 2", {"f": np.array([1.5], dtype=np.float32)}, [3.0], np.float32),
        # A plain Python integer is read the same way.
        ("n^-1", {"n": 2}, 0.5, np.float64),
    ],
)
def test_root_syntax_computes_integers_as_floats(expression, data, expected, dtype):
    result = formulate.evaluate(expression, data, syntax="root")
    np.testing.assert_array_equal(result, expected)
    assert np.asarray(result).dtype == dtype


def test_root_syntax_length_still_counts_in_integers():
    result = formulate.evaluate("Length$(v)", {"v": V}, syntax="root")
    assert result.to_list() == [3, 0, 2]
    assert str(result.type.content) == "int64"


def test_root_syntax_leaves_values_with_no_number_type_alone():
    """Only integers and booleans convert: an awkward float or record, an
    object array, and anything with no dtype pass through as they are."""
    to_float = _evaluation._to_float
    for value in (V, ak.Array([{"x": 1}]), np.array([1.5]), 1.5, Wrapped(X)):
        assert to_float(value) is value
    objects = np.empty(1, dtype=object)
    assert to_float(objects) is objects
    converted = to_float(ak.Array([[1, 2], []]))
    assert converted.to_list() == [[1.0, 2.0], []]
    assert str(converted.type.content.content) == "float64"


def test_root_syntax_conversion_is_part_of_the_tree():
    """The conversion is a node of its own, shown by str(), so a tree read
    from ROOT and one read from NumExpr that compute differently also look
    different. Every rendering already reads the operand as it should, so
    the to_* methods are unchanged."""
    root_ast = formulate.from_root("(a > 1) + b")
    numexpr_ast = formulate.from_numexpr("(a > 1) + b")
    assert str(root_ast) == "add(tofloat(gt(a, 1)), tofloat(b))"
    assert str(numexpr_ast) == "add(gt(a, 1), b)"
    for render in ("to_root", "to_numexpr", "to_python"):
        assert getattr(root_ast, render)() == getattr(numexpr_ast, render)()
    # A ROOT tree written out as NumExpr reads back as NumExpr, and computes
    # as NumExpr does: the change in meaning is visible in the trees.
    reread = formulate.from_numexpr(root_ast.to_numexpr())
    assert str(reread) == str(numexpr_ast)
    data = {"a": np.array([2.0]), "b": np.array([True])}
    assert root_ast.evaluate(data).tolist() == [2.0]
    assert reread.evaluate(data).tolist() == [True]


def test_root_syntax_converts_only_what_could_be_an_integer():
    assert str(formulate.from_root("x * 2.5 + pi")) == "add(mul(tofloat(x), 2.5), pi)"
    assert str(formulate.from_root("sqrt(x) + 1")) == "add(sqrt(tofloat(x)), 1)"
    assert str(formulate.from_root("Length$(x) * 2")) == ("mul(tofloat(length(x)), 2)")
    assert str(formulate.from_root("true + (a && b)")) == (
        "add(tofloat(true), tofloat(and(a, b)))"
    )
    # Comparisons, logical and bitwise operations take their operands as
    # they are.
    assert str(formulate.from_root("(a & 4) > b[0]")) == "gt(bitand(a, 4), b[0])"


def test_root_syntax_leaves_expressions_of_literals_alone_to_numpy():
    """Literals are not converted, so a function of integer literals alone
    is NumPy's integer, which refuses a negative integer power; with data in
    the expression, the data is converted and the result is a float."""
    assert str(formulate.from_root("abs(-1)^-1")) == "pow(abs(neg(1)), neg(1))"
    with pytest.raises(ValueError, match="negative integer powers"):
        python_engine("abs(-1)^-1", syntax="root")
    assert python_engine("abs(n)^-1", {"n": -2}, syntax="root") == 0.5


def test_root_syntax_booleans_count_as_numbers_in_awkward_arithmetic():
    result = python_engine("(v > 2) + (v > 1)", {"v": V}, "root")
    assert result.to_list() == [[0, 1, 2], [], [2, 2]]
    assert python_engine("-(v > 2)", {"v": V}, "root").to_list() == [
        [0, 0, -1],
        [],
        [-1, -1],
    ]


def test_root_syntax_booleans_preserve_pandas_series_index():
    pd = pytest.importorskip("pandas")
    index = [10, 20, 30]
    frame = pd.DataFrame({"a": A, "b": B}, index=index)
    result = python_engine("(a > 1) + (b > 1)", frame, "root")
    assert isinstance(result, pd.Series)
    assert list(result.index) == index
    np.testing.assert_array_equal(result.to_numpy(), [1, 1, 2])


def test_numexpr_syntax_uses_native_numpy_boolean_arithmetic():
    """In NumExpr syntax, the Python engine follows native NumPy semantics:
    bool + bool is logical OR, and bool subtraction/negation raise TypeError."""
    data = {"a": A, "b": B}
    result = python_engine("(a > 1) + (b > 1)", data, syntax="numexpr")
    assert result.dtype == bool
    np.testing.assert_array_equal(result, [True, True, True])
    with pytest.raises(TypeError):
        python_engine("-(a > 1)", data, syntax="numexpr")
    with pytest.raises(TypeError):
        python_engine("(a > 1) - (b > 1)", data, syntax="numexpr")
    jagged = python_engine("(v > 2) + (v > 1)", {"v": V}, syntax="numexpr")
    assert jagged.to_list() == [[False, True, True], [], [True, True]]


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize("syntax", ["numexpr", "root"])
@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("(pt > 20) * pt", [0.0, 30.0]),
        ("pt * (pt > 20)", [0.0, 30.0]),
        ("(pt > 20) + pt", [10.0, 31.0]),
        ("(pt > 20) / pt", [0.0, 1 / 30]),
    ],
)
def test_booleans_next_to_floats_keep_the_float_type(
    expression, expected, syntax, engine
):
    """A cut times a float32 branch stays float32 in both syntaxes and engines."""
    pt = np.array([10.0, 30.0], dtype=np.float32)
    result = formulate.evaluate(expression, {"pt": pt}, syntax=syntax, engine=engine)
    assert result.dtype == np.float32
    np.testing.assert_allclose(result, expected, rtol=1e-6)


def test_booleans_next_to_awkward_floats_keep_the_float_type():
    pt = ak.values_astype(ak.Array([[10.0, 30.0], []]), np.float32)
    for syntax in ("numexpr", "root"):
        result = python_engine("(pt > 20) * pt", {"pt": pt}, syntax)
        assert result.to_list() == [[0.0, 30.0], []]
        assert str(result.type.content.content) == "float32"


def test_logical_and_comparison_operators_keep_booleans():
    data = {"a": A, "b": B}
    for expression in ("(a > 1) && (b > 1)", "!(a > 1)", "(a > 1) == (b > 1)"):
        assert formulate.evaluate(expression, data, syntax="root").dtype == bool
    assert formulate.evaluate("(a > 1) & (b > 1)", data).dtype == bool
    assert formulate.evaluate("(a > 1) ^ (b > 1)", data).dtype == bool


def test_numexpr_engine_keeps_numexpr_boolean_arithmetic():
    """Documented in issues.rst: NumExpr adds booleans as a logical OR and has
    no subtraction or negation of them."""
    data = {"a": A, "b": B}
    result = formulate.evaluate(
        "(a > 1) + (b > 1)", data, syntax="root", engine="numexpr"
    )
    np.testing.assert_array_equal(result, [True, True, True])
    with pytest.raises(NotImplementedError):
        formulate.evaluate("(a > 1) - (b > 1)", data, syntax="root", engine="numexpr")


# --- Bitwise operators ---


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("(n & 4) != 0", [False, False, True, False]),
        ("(n | 1) == n", [True, False, False, False]),
        ("n ^ 3", [2, 1, 7, 11]),
        ("~n", [-2, -3, -5, -9]),
    ],
)
def test_numexpr_bitwise_operators_are_bitwise_in_both_engines(
    expression, expected, engine
):
    result = formulate.evaluate(expression, {"n": N}, engine=engine)
    np.testing.assert_array_equal(result, expected)


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_xor_of_floats_suggests_a_power(engine):
    with pytest.raises(TypeError, match=r"'\^' is XOR.*'\*\*'.*syntax='root'"):
        formulate.evaluate("x ^ 2", {"x": X}, engine=engine)
    jagged = {"v": V}
    with pytest.raises(TypeError, match="is XOR"):
        formulate.evaluate("v ^ 2", jagged)


# --- Dotted names ---
#
# A dotted name is looked up as one key first, then split at its dots, longest
# key first, and looked up inside whatever the first part names. What uproot's
# tree.arrays() gives for a ROOT file is the main case: a split object's
# sub-branch `jet.pt` comes out as a flat field named "jet.pt", while a
# leaf-list branch `b` with leaves x and y, or an unsplit object, comes out as a
# record `b` with fields x and y.

ENGINES = pytest.mark.parametrize("engine", _evaluation.ENGINES)
SYNTAXES = pytest.mark.parametrize("syntax", ["numexpr", "root"])


@ENGINES
@SYNTAXES
def test_dotted_name_reads_a_nested_awkward_record(engine, syntax):
    events = ak.Array({"jet": {"pt": [[10.0, 20.0], []]}})
    result = formulate.evaluate("jet.pt * 2", events, syntax=syntax, engine=engine)
    assert result.to_list() == [[20.0, 40.0], []]


@ENGINES
@SYNTAXES
def test_dotted_name_reads_a_leaf_list_as_uproot_gives_it(engine, syntax):
    events = ak.Array({"b": {"x": [1.0, 2.0], "y": [3.0, 4.0]}, "c": [5.0, 6.0]})
    result = formulate.evaluate("b.x + b.y * c", events, syntax=syntax, engine=engine)
    assert result.to_list() == [16.0, 26.0]


@ENGINES
def test_dotted_name_reads_a_dict_of_dicts(engine):
    data = {"a": {"b": {"c": X}}}
    np.testing.assert_array_equal(
        formulate.evaluate("a.b.c + 1", data, engine=engine), X + 1
    )


@ENGINES
def test_dotted_name_reads_a_nested_structured_array(engine):
    data = np.zeros(2, dtype=[("jet", [("pt", "f8"), ("eta", "f8")]), ("met", "f8")])
    data["jet"]["pt"] = [1.0, 2.0]
    data["met"] = [10.0, 20.0]
    np.testing.assert_array_equal(
        formulate.evaluate("jet.pt + met", data, engine=engine), [11.0, 22.0]
    )


@ENGINES
def test_dotted_name_reads_a_flat_key_as_uproot_gives_it(engine):
    events = ak.Array({"jet.pt": [[10.0, 20.0], []], "jet.eta": [[0.5, 1.0], []]})
    result = formulate.evaluate("jet.pt * jet.eta", events, engine=engine)
    assert result.to_list() == [[5.0, 20.0], []]


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        # The exact key wins over any split of it.
        ({"a.b.c": 1, "a.b": {"c": 2}, "a": {"b.c": 3, "b": {"c": 4}}}, 1),
        ({"a.b": {"c": 2}, "a": {"b.c": 3, "b": {"c": 4}}}, 2),
        ({"a": {"b.c": 3, "b": {"c": 4}}}, 3),
        ({"a": {"b": {"c": 4}}}, 4),
        # A longer key that is there, but has nothing under it, is backed out
        # of, and the shorter key is tried.
        ({"a.b": {"d": 2}, "a": {"b": {"c": 4}}}, 4),
        ({"a.b": 2.0, "a": {"b": {"c": 4}}}, 4),
        ({"a.b": [2], "a": {"b": {"c": 4}}}, 4),
    ],
)
def test_dotted_name_lookup_order(data, expected):
    assert formulate.evaluate("a.b.c", data) == expected


def test_undotted_name_costs_one_lookup():
    seen = []

    class Columns:
        def __getitem__(self, name):
            seen.append(name)
            return {"x": X, "a": {"b": X}}[name]

    formulate.evaluate("x + a.b", Columns())
    assert seen == ["x", "a.b", "a"]


@ENGINES
@SYNTAXES
def test_name_with_a_dot_that_is_not_structure(engine, syntax):
    """An LHCb tuple tool writes branches such as `header_0.30_cc_asy_PT`,
    where 0.30 is a cone size (scikit-hep/formulate#21)."""
    name = "header_0.30_cc_asy_PT"
    data = {name: X, "header_0": {"30_cc_asy_PT": Y}}
    np.testing.assert_array_equal(
        formulate.evaluate(f"{name} * 2", data, syntax=syntax, engine=engine), X * 2
    )
    # Not a key, but split it is: the fallback is taken as for any name.
    np.testing.assert_array_equal(
        formulate.evaluate(name, {"header_0": {"30_cc_asy_PT": Y}}, engine=engine), Y
    )


@ENGINES
@pytest.mark.parametrize(
    "variables",
    [
        {"jet": {"eta": X}},
        {"jet": X},
        {"jet": 1.0},
        {"jet": [1.0]},
        ak.Array({"jet": {"eta": [1.0]}}),
        ak.Array({"jet": [[1.0]]}),
        np.zeros(1, dtype=[("jet", [("eta", "f8")])]),
        np.zeros(1, dtype=[("jet", "f8")]),
    ],
)
def test_dotted_name_that_is_nowhere_is_missing(engine, variables):
    with pytest.raises(NameError, match=r"for: jet\.pt\.$"):
        formulate.evaluate("jet.pt", variables, engine=engine)


class _LabelledColumn:
    """What makes a pandas Series a trap: indexing it by name reads a row label."""

    iloc = None
    ndim = 1

    def __getitem__(self, label):
        return {"pt": 1.0, "eta": 2.0}[label]


def test_dotted_name_does_not_read_a_row_label():
    with pytest.raises(NameError, match=r"for: jet\.pt\.$"):
        formulate.evaluate("jet.pt", {"jet": _LabelledColumn()})


def test_dotted_name_does_not_read_a_dataframe_index():
    pd = pytest.importorskip("pandas")
    data = pd.DataFrame({"jet": [1.0, 2.0]}, index=["pt", "eta"])
    with pytest.raises(NameError, match=r"for: jet\.pt\.$"):
        formulate.evaluate("jet.pt * 2", data)


def test_dotted_name_reads_a_column_of_a_nested_dataframe():
    pd = pytest.importorskip("pandas")
    data = {"jet": pd.DataFrame({"pt": [1.0, 2.0]})}
    np.testing.assert_array_equal(formulate.evaluate("jet.pt * 2", data), [2.0, 4.0])


def test_structured_array_missing_name_is_missing():
    data = np.zeros(1, dtype=[("x", "f8")])
    with pytest.raises(NameError, match=r"for: y\.$"):
        formulate.evaluate("x + y", data)


def test_missing_variables_without_any_given_say_where_to_put_them():
    with pytest.raises(NameError, match="not read from the calling scope"):
        formulate.evaluate("x + 1")
    with pytest.raises(NameError) as excinfo:
        formulate.evaluate("x + y", {"x": X})
    assert "calling scope" not in str(excinfo.value)


@ENGINES
def test_numexpr_engine_keeps_an_encoded_spelling_apart_from_the_dotted_name(engine):
    """`jet.pt` is `jet_2e_pt` in to_numexpr(); the engine must not mistake a
    variable really called that for it."""
    data = {"jet.pt": X, "jet_2e_pt": Y}
    np.testing.assert_array_equal(
        formulate.evaluate("jet.pt - jet_2e_pt", data, engine=engine), X - Y
    )


@ENGINES
def test_reduction_keeps_an_encoded_spelling_apart_from_the_dotted_name(engine):
    """The argument of a reduction is rendered on its own, and must be given
    the same names as the whole expression."""
    data = {"jet.pt": M, "jet_2e_pt": 2 * M}
    np.testing.assert_array_equal(
        formulate.evaluate(
            "Sum$(jet.pt - jet_2e_pt)", data, engine=engine, syntax="root"
        ),
        -M.sum(1),
    )


def test_numexpr_engine_reads_variables_named_like_numexpr_functions():
    data = {"where": X, "sum": Y}
    np.testing.assert_array_equal(
        formulate.evaluate("where + sum", data, engine="numexpr"), X + Y
    )


# --- Built-in plain NumPy functions ---


def test_builtin_numpy_functions_evaluate():
    x = np.array([-3.7, -0.5, 0.0, 1.5, 8.0])
    y = np.array([1.0, -2.0, 3.0, -4.0, 2.0])
    special = np.array([-np.inf, -1.5, 0.0, np.nan, np.inf])

    cases = [
        ("absolute(x)", np.absolute(x)),
        ("cbrt(x)", np.cbrt(x)),
        ("copysign(x, y)", np.copysign(x, y)),
        ("exp2(x)", np.exp2(x)),
        ("fabs(x)", np.fabs(x)),
        ("fmax(x, y)", np.fmax(x, y)),
        ("fmin(x, y)", np.fmin(x, y)),
        ("hypot(x, y)", np.hypot(x, y)),
        ("neg(x)", np.negative(x)),
        ("nextafter(x, y)", np.nextafter(x, y)),
        ("rint(x)", np.rint(x)),
        ("round(x)", np.round(x)),
        ("round(x, 1)", np.round(x, 1)),
        ("signbit(x)", np.signbit(x)),
        ("trunc(x)", np.trunc(x)),
        ("logical_and(x > 0, y > 0)", np.logical_and(x > 0, y > 0)),
        ("logical_or(x > 0, y > 0)", np.logical_or(x > 0, y > 0)),
    ]
    for expr, expected in cases:
        np.testing.assert_array_equal(
            formulate.evaluate(expr, {"x": x, "y": y}), expected
        )

    for expr, expected in [
        ("isfinite(s)", np.isfinite(special)),
        ("isinf(s)", np.isinf(special)),
        ("isnan(s)", np.isnan(special)),
    ]:
        np.testing.assert_array_equal(
            formulate.evaluate(expr, {"s": special}), expected
        )

    z = np.array([1.0 + 2.0j, -3.0 - 4.0j])
    np.testing.assert_array_equal(
        formulate.evaluate("conjugate(z)", {"z": z}), np.conjugate(z)
    )


def test_builtin_functions_agree_with_numexpr_engine():
    x = np.array([-3.7, -0.5, 0.0, 1.5, 8.0])
    y = np.array([1.0, -2.0, 3.0, -4.0, 2.0])
    special = np.array([-np.inf, -1.5, 0.0, np.nan, np.inf])
    for expr in (
        "copysign(x, y)",
        "hypot(x, y)",
        "nextafter(x, y)",
        "round(x)",
        "signbit(x)",
        "trunc(x)",
    ):
        np.testing.assert_allclose(
            formulate.evaluate(expr, {"x": x, "y": y}, engine="python"),
            formulate.evaluate(expr, {"x": x, "y": y}, engine="numexpr"),
            rtol=1e-12,
        )
    for expr in ("isfinite(s)", "isinf(s)", "isnan(s)"):
        np.testing.assert_array_equal(
            formulate.evaluate(expr, {"s": special}, engine="python"),
            formulate.evaluate(expr, {"s": special}, engine="numexpr"),
        )


# --- Pure-NumPy special functions ---


def test_special_erf_and_erfc_accuracy():
    xs = np.concatenate(
        [
            np.linspace(-10.0, 10.0, 401),
            np.linspace(-0.5, 0.5, 101),
            np.array(
                [
                    -30.0,
                    -26.5,
                    -4.0,
                    -0.46875,
                    -1e-10,
                    -0.0,
                    0.0,
                    1e-10,
                    0.46875,
                    4.0,
                    10.0,
                    20.0,
                    26.5,
                    27.0,
                    100.0,
                ]
            ),
        ]
    )
    erf_ref = np.array([math.erf(v) for v in xs])
    erfc_ref = np.array([math.erfc(v) for v in xs])
    np.testing.assert_allclose(
        formulate.evaluate("erf(x)", {"x": xs}), erf_ref, rtol=1e-14, atol=1e-15
    )
    np.testing.assert_allclose(
        formulate.evaluate("erfc(x)", {"x": xs}), erfc_ref, rtol=1e-14, atol=1e-300
    )

    # Boundary values: -inf, +inf, nan
    bounds = np.array([-np.inf, np.inf, np.nan])
    np.testing.assert_equal(
        formulate.evaluate("erf(x)", {"x": bounds}), np.array([-1.0, 1.0, np.nan])
    )
    np.testing.assert_equal(
        formulate.evaluate("erfc(x)", {"x": bounds}), np.array([2.0, 0.0, np.nan])
    )


def test_special_gamma_and_lgamma_accuracy():
    xs = np.concatenate(
        [
            np.linspace(0.05, 20.0, 200),
            np.linspace(20.0, 170.0, 50),
            np.array([1e-8, 0.5, 1.0, 1.5, 2.0, 3.0, 10.0, 171.0]),
            np.array([-10.5, -5.25, -2.5, -1.5, -0.5, -0.1, -1e-6, -50.3]),
        ]
    )
    gamma_ref = np.array([math.gamma(v) for v in xs])
    lgamma_ref = np.array([math.lgamma(v) for v in xs])

    for name in ("gamma", "tgamma"):
        np.testing.assert_allclose(
            formulate.evaluate(f"{name}(x)", {"x": xs}),
            gamma_ref,
            rtol=1e-12,
            atol=1e-15,
        )
    for name in ("lgamma", "lngamma"):
        np.testing.assert_allclose(
            formulate.evaluate(f"{name}(x)", {"x": xs}),
            lgamma_ref,
            rtol=1e-13,
            atol=1e-14,
        )

    # Poles, infinities, NaN, and overflow (including |x| >= 738.6 where
    # exp(-t) underflows to 0 while t**half_exp overflows to inf)
    special = np.array(
        [
            -np.inf,
            -1000.5,
            -2.0,
            -1.0,
            -0.0,
            0.0,
            1.0,
            2.0,
            200.0,
            1000.0,
            np.inf,
            np.nan,
        ]
    )
    g = formulate.evaluate("gamma(x)", {"x": special})
    np.testing.assert_equal(
        g,
        np.array(
            [
                np.nan,
                0.0,
                np.nan,
                np.nan,
                -np.inf,
                np.inf,
                1.0,
                1.0,
                np.inf,
                np.inf,
                np.inf,
                np.nan,
            ]
        ),
    )
    assert g[1] == 0.0
    assert math.isfinite(g[1])
    lg = formulate.evaluate("lgamma(x)", {"x": special})
    np.testing.assert_equal(
        lg[[0, 2, 3, 4, 5, 6, 7]],
        np.array([np.inf, np.inf, np.inf, np.inf, np.inf, 0.0, 0.0]),
    )
    assert math.isfinite(lg[8])
    assert math.isfinite(lg[9])
    assert math.isinf(lg[10])
    assert lg[10] > 0
    assert math.isnan(lg[11])

    # float32 overflow casts to inf without emitting RuntimeWarning
    overflow_f32 = formulate.evaluate(
        "gamma(x)", {"x": np.array([40.0], dtype=np.float32)}
    )
    assert overflow_f32.dtype == np.float32
    assert math.isinf(overflow_f32[0])
    assert overflow_f32[0] > 0


def test_special_factorial_accuracy():
    ns = np.arange(0, 171)
    ref = np.array([float(math.factorial(int(n))) for n in ns])
    np.testing.assert_allclose(
        formulate.evaluate("factorial(n)", {"n": ns}), ref, rtol=1e-12
    )
    # Fractional, negative, overflow (including large x >= 738.6), inf, nan
    vals = np.array([-2.0, -0.5, 0.0, 0.5, 5.0, 171.0, 1000.0, np.inf, np.nan])
    got = formulate.evaluate("factorial(x)", {"x": vals})
    assert math.isnan(got[0])
    assert math.isnan(got[1])
    assert got[2] == pytest.approx(1.0)
    assert got[3] == pytest.approx(math.gamma(1.5))
    assert got[4] == pytest.approx(120.0)
    assert math.isinf(got[5])
    assert got[5] > 0
    assert math.isinf(got[6])
    assert got[6] > 0
    assert math.isinf(got[7])
    assert got[7] > 0
    assert math.isnan(got[8])


@pytest.mark.parametrize(
    ("expr", "ref_fn"),
    [
        ("erf(x)", math.erf),
        ("erfc(x)", math.erfc),
        ("factorial(x)", lambda v: math.gamma(v + 1.0)),
        ("gamma(x)", math.gamma),
        ("lgamma(x)", math.lgamma),
    ],
)
def test_special_functions_preserve_containers_and_dtypes(expr, ref_fn):
    # Python scalar
    scalar = formulate.evaluate(expr, {"x": 1.5})
    assert np.ndim(scalar) == 0
    assert scalar == pytest.approx(ref_fn(1.5), rel=1e-12)

    # float32 keeps float32
    f32 = np.array([0.5, 1.5, 2.5], dtype=np.float32)
    res_f32 = formulate.evaluate(expr, {"x": f32})
    assert res_f32.dtype == np.float32
    np.testing.assert_allclose(res_f32, [ref_fn(float(v)) for v in f32], rtol=1e-6)

    # Awkward jagged array (including empty entry and None option)
    jagged = ak.Array([[0.5, 1.5], [], [2.5, None]])
    res_ak = formulate.evaluate(expr, {"x": jagged})
    assert isinstance(res_ak, ak.Array)
    assert res_ak[1].to_list() == []
    assert res_ak[2][1] is None
    np.testing.assert_allclose(
        res_ak[0].to_list(), [ref_fn(0.5), ref_fn(1.5)], rtol=1e-12
    )
    assert res_ak[2][0] == pytest.approx(ref_fn(2.5), rel=1e-12)

    # NumPy object array (uproot library="np" jagged branch)
    obj = np.empty(2, dtype=object)
    obj[0] = np.array([0.5, 1.5], dtype=np.float64)
    obj[1] = np.array([2.5], dtype=np.float64)
    res_obj = formulate.evaluate(expr, {"x": obj})
    assert isinstance(res_obj, np.ndarray)
    assert res_obj.dtype == object
    np.testing.assert_allclose(res_obj[0], [ref_fn(0.5), ref_fn(1.5)], rtol=1e-12)
    np.testing.assert_allclose(res_obj[1], [ref_fn(2.5)], rtol=1e-12)

    # pandas-like Series (keeps index and name even when pandas is not installed)
    class FakeSeries:
        iloc = None

        def __init__(self, values, index=None, name=None):
            self.values = np.asarray(values)
            self.index = index
            self.name = name

        def to_numpy(self):
            return self.values

    fake = FakeSeries([0.5, 1.5], index=["a", "b"], name="col")
    res_fake = formulate.evaluate(expr, {"x": fake})
    assert isinstance(res_fake, FakeSeries)
    assert res_fake.index == ["a", "b"]
    assert res_fake.name == "col"
    np.testing.assert_allclose(res_fake.values, [ref_fn(0.5), ref_fn(1.5)], rtol=1e-12)


@pytest.mark.parametrize("func", ["erf", "erfc", "factorial", "gamma", "lgamma"])
def test_special_functions_keep_equal_length_object_entries_apart(func):
    # Equal-length entries would be stacked by NumPy if assigned all at once
    obj = np.empty(3, dtype=object)
    obj[0] = np.array([0.5, 1.0])
    obj[1] = np.array([0.1, 0.2])
    obj[2] = np.array([1.5, 2.5])
    result = formulate.evaluate(f"{func}(x)", {"x": obj})
    assert result.dtype == object
    assert result.shape == (3,)
    for entry, values in zip(result, obj, strict=True):
        expected = formulate.evaluate(f"{func}(x)", {"x": values})
        np.testing.assert_array_equal(entry, expected)

    # Scalar entries stay scalars, and object arrays keep their shape
    scalars = np.array([0.5, 1.5], dtype=object)
    result = formulate.evaluate(f"{func}(x)", {"x": scalars})
    assert np.ndim(result[0]) == 0
    grid = np.empty((2, 1), dtype=object)
    grid[0, 0] = np.array([1.0])
    grid[1, 0] = np.array([2.0, 3.0])
    assert formulate.evaluate(f"{func}(x)", {"x": grid}).shape == (2, 1)


@pytest.mark.parametrize("func", ["erf", "erfc", "factorial", "gamma", "lgamma"])
@pytest.mark.parametrize(
    "value",
    [
        np.array([1 + 1j]),
        1 + 1j,
        np.array(["a"]),
        np.array([np.array([1j])], dtype=object),
    ],
    ids=["complex-array", "complex-scalar", "strings", "complex-object-entry"],
)
def test_special_functions_refuse_non_real_input(func, value):
    canonical = "lngamma" if func == "lgamma" else func
    with pytest.raises(TypeError, match=f'"{canonical}" supports only real numbers'):
        formulate.evaluate(f"{func}(x)", {"x": value})


def test_special_functions_refuse_complex_results_of_the_expression():
    data = {"a": np.array([1.0]), "b": np.array([1.0])}
    with pytest.raises(TypeError, match="supports only real numbers"):
        formulate.evaluate("gamma(complex(a, b))", data)


def test_special_functions_work_via_root_syntax():
    x = np.array([0.5, 1.5, 2.5])
    np.testing.assert_allclose(
        formulate.evaluate("TMath::Erf(x)", {"x": x}, syntax="root"),
        [math.erf(v) for v in x],
        rtol=1e-14,
    )
    np.testing.assert_allclose(
        formulate.evaluate("TMath::Erfc(x)", {"x": x}, syntax="root"),
        [math.erfc(v) for v in x],
        rtol=1e-14,
    )
    np.testing.assert_allclose(
        formulate.evaluate("TMath::Gamma(x)", {"x": x}, syntax="root"),
        [math.gamma(v) for v in x],
        rtol=1e-12,
    )
    np.testing.assert_allclose(
        formulate.evaluate("TMath::LnGamma(x)", {"x": x}, syntax="root"),
        [math.lgamma(v) for v in x],
        rtol=1e-13,
    )
    np.testing.assert_allclose(
        formulate.evaluate(
            "TMath::Factorial(n)", {"n": np.array([0, 3, 5])}, syntax="root"
        ),
        [1.0, 6.0, 120.0],
        rtol=1e-12,
    )
