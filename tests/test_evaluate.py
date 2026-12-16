"""Evaluation of parsed expressions, with both engines.

The NumPy engine is checked against NumPy written out by hand, and against the
NumExpr engine wherever both accept an expression, since agreeing with NumExpr
is what lets the NumPy engine stand in for it. The jagged semantics -- what
``Sum$``, ``Min$`` and ``arr[i]`` do with a variable number of values per entry
-- were taken from ROOT's TTreeFormula on a ``v[n]/D`` branch holding
``[[1, 2, 3], [], [4, 5]]``, and are pinned here with awkward arrays.
"""

from __future__ import annotations

import math
import re
import sys

import awkward as ak
import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.extra import numpy as hnp

import formulate
from formulate import _evaluation, extras
from formulate._evaluation import _awkward_dtype
from formulate.AST import Call, Symbol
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


def numpy_engine(expression, variables=DATA, syntax="numexpr"):
    return formulate.evaluate(expression, variables, syntax=syntax)


def numexpr_engine(expression, variables=DATA, syntax="numexpr"):
    return formulate.evaluate(expression, variables, syntax=syntax, engine="numexpr")


# --- The tables ---


def test_every_operator_has_an_implementation():
    """`multi_out` is the exception: it builds a tuple and is not looked up."""
    operators, _, _ = _evaluation._numpy_tables()
    assert set(operators) == (UNARY_OPERATORS | BINARY_OPERATORS) - {"multi_out"}


def test_every_constant_has_a_value():
    _, _, constants = _evaluation._numpy_tables()
    assert set(constants) == CONSTANTS


def test_function_table_only_uses_canonical_names():
    _, functions, _ = _evaluation._numpy_tables()
    assert set(functions) <= FUNCTIONS


@pytest.mark.parametrize("name", sorted(CONSTANTS))
def test_constants_evaluate_to_their_value(name):
    _, _, constants = _evaluation._numpy_tables()
    result = formulate.evaluate(name)
    expected = constants[name]
    if isinstance(expected, float) and math.isnan(expected):
        assert np.isnan(result)
    else:
        assert result == expected


# --- Agreement with NumPy written by hand ---

NUMPY_CASES = [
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


@pytest.mark.parametrize(("expression", "expected"), NUMPY_CASES)
def test_numpy_engine_matches_numpy(expression, expected):
    np.testing.assert_array_equal(numpy_engine(expression), expected)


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
    np.testing.assert_array_equal(numpy_engine(expression, syntax="root"), expected)


def test_parsed_expression_evaluates_directly():
    parsed = formulate.from_root("TMath::Sqrt(x*x + y*y)")
    np.testing.assert_array_equal(parsed.evaluate(DATA), np.sqrt(X * X + Y * Y))
    np.testing.assert_array_equal(
        formulate.evaluate(parsed, DATA), parsed.evaluate(DATA)
    )


# --- Agreement with the NumExpr engine ---

SHARED = [case for case, _ in NUMPY_CASES if "complex" not in case] + [
    "where((x > 0) & (y < 1), x * pi, -y)",
    "sqrt(x ** 2 + y ** 2) > 1",
]


@pytest.mark.parametrize("expression", SHARED)
def test_engines_agree(expression):
    np.testing.assert_allclose(
        numpy_engine(expression), numexpr_engine(expression), rtol=1e-12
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
        numpy_engine(expression, {"x": x, "y": y}),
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
    """NumExpr computes the argument, and the NumPy engine's reduction reduces
    it per entry, whatever the input's shape and missing values."""
    expression = f"{function}({argument})"
    expected = numpy_engine(expression, {"v": value})
    result = numexpr_engine(expression, {"v": value})
    assert type(result) is type(expected)
    if isinstance(expected, ak.Array):
        assert ak.type(result) == ak.type(expected)
        # assert_equal, unlike ==, counts NaN as equal to NaN.
        np.testing.assert_equal(result.to_list(), expected.to_list())
    else:
        assert result.dtype == expected.dtype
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
    result = numpy_engine("Min$(v)", {"v": v}, "root")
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
    reference = numpy_engine(expression)
    assert result.shape == reference.shape == ()
    assert result.dtype == reference.dtype
    assert result == reference == expected


def test_reductions_work_per_entry():
    np.testing.assert_array_equal(numpy_engine("Sum$(m)", {"m": M}, "root"), M.sum(1))
    np.testing.assert_array_equal(numpy_engine("Min$(m)", {"m": M}, "root"), M.min(1))
    np.testing.assert_array_equal(numpy_engine("Max$(m)", {"m": M}, "root"), M.max(1))
    np.testing.assert_array_equal(numpy_engine("prod(m)", {"m": M}), M.prod(1))


def test_min_and_max_of_empty_entries_are_zero():
    empty = np.zeros((3, 0))
    for function in ("Min$", "Max$"):
        np.testing.assert_array_equal(
            numpy_engine(f"{function}(m)", {"m": empty}, "root"), np.zeros(3)
        )
    np.testing.assert_array_equal(numpy_engine("Sum$(m)", {"m": empty}, "root"), 0)


def test_min_and_max_of_a_one_dimensional_awkward_array():
    """These reduce to a scalar, or to None when empty, rather than an array."""
    flat = ak.Array([3.0, 1.0, 2.0])
    for function, expected in (("min", 1.0), ("max", 3.0)):
        result = formulate.evaluate(f"{function}(x)", {"x": flat})
        assert isinstance(result, np.ndarray)
        assert result.shape == ()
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
    result = numpy_engine(f"{function}(v)", {"v": v}, "root")
    assert str(ak.type(result)) == "3 * float32"
    empty = ak.Array(np.array([], dtype=np.float32))
    result = numpy_engine(f"{function}(v)", {"v": empty}, "root")
    assert result.dtype == np.float32
    assert result == 0


def test_awkward_min_keeps_missing_entries_missing():
    """Only an entry with nothing in it is 0; a missing one stays missing, as
    it does for Sum$ and Length$."""
    v = ak.Array([[1.0, 2.0], None, [], [None]])
    data = {"v": v}
    assert numpy_engine("Min$(v)", data, "root").to_list() == [1.0, None, 0.0, 0.0]
    assert numpy_engine("Sum$(v)", data, "root").to_list() == [3.0, None, 0.0, 0.0]
    assert numpy_engine("Length$(v)", data, "root").to_list() == [2, None, 0, 1]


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


# --- Dtypes and result types ---


def test_power_is_floating_point():
    """ROOT gives 1/n; NumPy alone would raise on an integer to a negative power."""
    np.testing.assert_array_equal(numpy_engine("n ** -1"), 1 / N)
    assert numpy_engine("n ** 2").dtype == np.float64
    assert numpy_engine("2 ** -1") == 0.5


def test_power_keeps_float32_and_complex():
    x32 = X.astype(np.float32)
    assert formulate.evaluate("x ** 2", {"x": x32}).dtype == np.float32
    assert formulate.evaluate("pow(x, 2)", {"x": X + 1j}).dtype == np.complex128


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize(
    ("expression", "expected"),
    [("b ** f", [1.0, 0.0]), ("2 ** f", [4.0, 8.0])],
)
def test_power_with_a_float32_exponent_stays_float32(expression, expected, engine):
    """The base is only promoted to make the result floating point, which a
    floating-point exponent already does; promoting it anyway gave float64."""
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


# --- Input types, which follow NumExpr's in both engines ---

# NumExpr computes in bool, int32, int64, float32, float64 and complex128 only,
# and so does the NumPy engine: every other input type is converted first.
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
TYPED = np.array([0, 1, 3, 7])

AGREE_ON_REAL_NUMBERS = [
    "x",
    "x + 0",
    "x * 2",
    "x + x",
    "-x",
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
    "x * -2",
    "x - -3",
    "x * (1 + 2)",
    "x + (2 - 3)",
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
AGREE_ON_BOOLEANS = [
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
AGREE_ON_COMPLEX_NUMBERS = ["x", "x + 0", "x * 2", "-x", "x * 0.5", "sqrt(x)", "exp(x)"]


@pytest.mark.parametrize(
    ("expression", "dtype"),
    [(e, d) for e in AGREE_ON_REAL_NUMBERS for d in REAL_DTYPES]
    + [(e, "bool") for e in AGREE_ON_BOOLEANS]
    + [(e, d) for e in AGREE_ON_COMPLEX_NUMBERS for d in ("complex64", "complex128")],
)
def test_engines_agree_on_the_type_of_the_result(expression, dtype):
    data = {"x": TYPED.astype(dtype)}
    expected = numexpr_engine(expression, data)
    result = numpy_engine(expression, data)
    assert result.dtype == expected.dtype
    # NumExpr has float32 functions of its own, which can differ in the last
    # place from NumPy's.
    np.testing.assert_allclose(result, expected, rtol=1e-6)


@pytest.mark.parametrize("dtype", sorted(WIDENED))
def test_inputs_are_widened_as_numexpr_does(dtype):
    for engine in _evaluation.ENGINES:
        result = formulate.evaluate("x", {"x": TYPED.astype(dtype)}, engine=engine)
        assert result.dtype == WIDENED[dtype]


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_unsigned_integers_do_not_wrap_around(engine):
    """NanoAOD's nJet is a UInt_t, a uint32 in uproot; ROOT gives -1 here."""
    n_jet = np.array([0, 1, 3], dtype=np.uint32)
    result = formulate.evaluate("nJet - 1", {"nJet": n_jet}, engine=engine)
    assert result.tolist() == [-1, 0, 2]
    assert result.dtype == np.int64


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_small_integers_do_not_overflow(engine):
    x = np.array([200, 10], dtype=np.uint8)
    for expression, expected in (("x * 2", [400, 20]), ("x + x", [400, 20])):
        result = formulate.evaluate(expression, {"x": x}, engine=engine)
        assert result.tolist() == expected
    result = formulate.evaluate("-x", {"x": x}, engine=engine)
    assert result.tolist() == [-200, -10]


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_functions_of_integers_are_float64(engine):
    """NumPy alone would compute exp of an int8 in float16, overflowing at 12."""
    small = {"x": np.array([12], dtype=np.int8), "y": np.array([4], dtype=np.int16)}
    result = formulate.evaluate("exp(x)", small, engine=engine)
    assert result.dtype == np.float64
    assert np.isfinite(result).all()
    assert formulate.evaluate("sqrt(y)", small, engine=engine).dtype == np.float64
    assert formulate.evaluate("abs(-y)", small, engine=engine).dtype == np.float64


def test_functions_of_booleans_are_float64():
    """Where NumExpr makes them float32, a documented difference."""
    data = {"b": np.array([True, False])}
    assert numpy_engine("sqrt(b)", data).dtype == np.float64
    assert numexpr_engine("sqrt(b)", data).dtype == np.float32


def test_awkward_inputs_are_widened_without_losing_their_structure():
    n = ak.values_astype(ak.Array([[0, 1], None, [], [3, None]]), np.uint32)
    for engine in _evaluation.ENGINES:
        result = formulate.evaluate("n - 1", {"n": n}, engine=engine)
        assert result.to_list() == [[-1, 0], None, [], [2, None]]
        assert str(ak.type(result)) == "4 * option[var * ?int64]"
    small = ak.values_astype(ak.Array([[4], []]), np.int16)
    result = numpy_engine("sqrt(x)", {"x": small})
    assert str(ak.type(result)) == "2 * var * float64"


@pytest.mark.parametrize("dtype", sorted(WIDENED))
@pytest.mark.parametrize("jagged", [False, True], ids=["flat", "jagged"])
def test_awkward_inputs_are_widened_in_the_numexpr_engine(dtype, jagged):
    """awkward's NumExpr wrapper casts 'safe' unless told otherwise, which
    refuses the uint64 that plain NumExpr reads as an int64."""
    values = TYPED.astype(dtype)
    x = ak.unflatten(values, [2, 0, 2]) if jagged else ak.Array(values)
    result = numexpr_engine("x + 1", {"x": x})
    assert ak.to_list(ak.flatten(result, axis=None)) == [1, 2, 4, 8]
    assert _awkward_dtype(result) == WIDENED[dtype]
    assert ak.to_list(result) == ak.to_list(numpy_engine("x + 1", {"x": x}))


def test_awkward_records_are_left_for_awkward_to_refuse():
    records = ak.Array([{"a": 1, "b": 2.0}])
    with pytest.raises(ValueError, match="cannot broadcast records"):
        numpy_engine("-x", {"x": records})


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_an_awkward_array_of_unknown_type_is_float64(engine):
    """``ak.Array([])`` has no type yet; NumExpr reads it as float64."""
    result = formulate.evaluate(
        "where(x > 1, x, 0)", {"x": ak.Array([])}, engine=engine
    )
    assert str(ak.type(result)) == "0 * float64"


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize(
    "value", [np.uint32(0), np.array(0, dtype=np.uint8)], ids=["scalar", "0-d"]
)
def test_zero_dimensional_inputs_are_widened(value, engine):
    result = formulate.evaluate("x - 1", {"x": value}, engine=engine)
    assert result.shape == ()
    assert result == -1


@pytest.mark.parametrize(
    "expression",
    [
        "2",
        "-3",
        "1 + 2",
        "7 % 4",
        "~1",
        "1 & 3",
        "2147483647 + 1",
        "2147483648 - 1",
        "-2147483648",
        "-9223372036854775808",
        "where(true, 1, 0)",
        "1 + 2 > 2",
        "1 / 2",
    ],
)
def test_engines_agree_on_the_type_of_literals(expression):
    """An integer literal is NumExpr's int32 on its own too, as is any
    integer computed from literals alone, rather than NumPy's int64."""
    expected = numexpr_engine(expression)
    result = numpy_engine(expression)
    assert result.dtype == expected.dtype
    assert result == expected


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize(
    ("expression", "data", "expected"),
    [
        ("where(b, 1, 0)", {"b": np.array([True, False])}, "int32"),
        ("where(b, b, 2)", {"b": np.array([True, False])}, "int32"),
        ("where(b, 1, b)", {"b": np.array([True, False])}, "int32"),
        ("where(b, 3000000000, 0)", {"b": np.array([True, False])}, "int64"),
        (
            "where(b, 1, n)",
            {"b": np.array([True]), "n": np.array([5], np.int64)},
            "int64",
        ),
        (
            "where(b, 1, f)",
            {"b": np.array([True]), "f": np.ones(1, np.float32)},
            "float32",
        ),
    ],
)
def test_integer_literals_in_where_are_int32(expression, data, expected, engine):
    """Next to nothing but literals and booleans, there is no type for an
    integer literal to take, so it is NumExpr's int32, as it is there."""
    assert formulate.evaluate(expression, data, engine=engine).dtype == expected


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_integer_literals_in_jagged_where_are_int32(engine):
    data = {"a": ak.Array([[0.5, 2.0], [], [3.0]])}
    result = formulate.evaluate("where(a > 1, 1, 0)", data, engine=engine)
    assert result.to_list() == [[0, 1], [], [1]]
    assert str(ak.type(result)) == "3 * var * int32"


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize(
    "expression",
    [
        "9223372036854775807 + 1",
        "4611686018427387904 * 4",
        "-(-9223372036854775807 - 1) + 0",
    ],
)
def test_literals_that_leave_int64_raise(expression, engine):
    """Rather than wrapping around silently, as NumPy's int64 would."""
    with pytest.raises(OverflowError):
        formulate.evaluate(expression, engine=engine)


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("(2147483647 + 1) + n", [2147483649]),
        ("where(b, 2147483647 + 1, n)", [2147483648]),
    ],
)
def test_folded_literals_too_big_for_int32_are_int64(expression, expected, engine):
    """As a literal written that big is, rather than overflowing the int32."""
    data = {"n": np.array([1], dtype=np.int32), "b": np.array([True])}
    result = formulate.evaluate(expression, data, engine=engine)
    assert result.tolist() == expected
    assert result.dtype == np.int64


def test_functions_of_literals_alone_are_float64():
    """NumExpr computes a function of literals alone in Python, as it parses
    the expression, so its type there is whatever Python and NumPy make of
    the answer; the NumPy engine applies FLOATING as it does to an array."""
    assert numpy_engine("abs(-3)").dtype == np.float64
    assert numpy_engine("floor(3)").dtype == np.float64


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_literals_are_typed_as_numexpr_types_them(engine):
    """A float literal or constant is float64, and an integer too big for an
    int32 is an int64, rather than taking the type of the array."""
    data = {"n": np.array([1, 2], dtype=np.int32), "f": np.ones(2, dtype=np.float32)}
    result = formulate.evaluate("n + 3000000000", data, engine=engine)
    assert result.tolist() == [3000000001, 3000000002]
    assert result.dtype == np.int64
    assert formulate.evaluate("f * 0.5", data, engine=engine).dtype == np.float64
    assert formulate.evaluate("f * pi", data, engine=engine).dtype == np.float64
    assert formulate.evaluate("f * 2", data, engine=engine).dtype == np.float32
    assert formulate.evaluate("n * 2", data, engine=engine).dtype == np.int32


def test_integers_with_float32_follow_numpy():
    """A documented difference: NumExpr computes these in float32, which
    cannot hold every int32."""
    data = {"n": np.array([2**24 + 1], dtype=np.int32), "f": np.ones(1, np.float32)}
    result = numpy_engine("n * f", data)
    assert result.dtype == np.float64
    assert result.tolist() == [2**24 + 1]
    assert numexpr_engine("n * f", data).dtype == np.float32


def test_abs_of_a_complex_number_is_real():
    """A documented difference: NumExpr's is complex, with no imaginary part."""
    data = {"z": np.array([3 + 4j])}
    assert numpy_engine("abs(z)", data).tolist() == [5.0]
    assert numexpr_engine("abs(z)", data).tolist() == [5 + 0j]


def test_complex_parts_of_booleans_follow_each_library():
    """A documented difference: NumExpr makes the argument complex first."""
    data = {"b": np.array([True, False])}
    for expression, numpy_dtype, numexpr_dtype in (
        ("conj(b)", "int8", "complex128"),
        ("real(b)", "bool", "float64"),
        ("imag(b)", "bool", "float64"),
    ):
        assert numpy_engine(expression, data).dtype == numpy_dtype
        assert numexpr_engine(expression, data).dtype == numexpr_dtype


def test_complex_numbers_are_ordered_only_by_numpy():
    """A documented difference: lexicographic, as NumPy orders them, where
    NumExpr has no ordering of complex numbers; min and max are NumPy's in
    both engines."""
    data = {"z": np.array([1 + 2j, 1 + 1j])}
    np.testing.assert_array_equal(
        numpy_engine("z > complex(1, 1.5)", data), [True, False]
    )
    with pytest.raises(NotImplementedError):
        numexpr_engine("z > complex(1, 1.5)", data)
    for engine in _evaluation.ENGINES:
        assert formulate.evaluate("min(z)", data, engine=engine) == 1 + 1j
        assert formulate.evaluate("max(z)", data, engine=engine) == 1 + 2j


def test_complex_is_complex128():
    data = {"x": np.ones(2, dtype=np.float32)}
    for engine in _evaluation.ENGINES:
        assert formulate.evaluate("complex(x, x)", data, engine=engine).dtype == (
            np.complex128
        )


def test_division_of_integers_is_true_division():
    np.testing.assert_array_equal(numpy_engine("n / 3"), N / 3)


def test_logical_operators_are_logical_on_integers():
    """ROOT's `!` and `&&` on integers, which NumPy's `~` and `&` get wrong."""
    np.testing.assert_array_equal(numpy_engine("!n", syntax="root"), N == 0)
    np.testing.assert_array_equal(
        numpy_engine("n && 2", syntax="root"), np.ones(4, dtype=bool)
    )


def test_scalar_result_is_a_zero_dimensional_array():
    result = formulate.evaluate("1 + 2")
    assert isinstance(result, np.ndarray)
    assert result.shape == ()
    assert result == 3
    assert isinstance(numpy_engine("sum(x)"), np.ndarray)


def test_lists_are_converted_to_arrays():
    """Otherwise `+` would concatenate them."""
    np.testing.assert_array_equal(
        formulate.evaluate("a + b", {"a": [1, 2], "b": [3, 4]}), [4, 6]
    )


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


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_arrays_of_other_libraries_become_numpy_arrays(engine):
    data = {"x": Wrapped(X), "n": Wrapped(N)}
    for expression, expected in (("x + n", X + N), ("sum(x)", X.sum())):
        result = formulate.evaluate(expression, data, engine=engine)
        assert type(result) is np.ndarray
        np.testing.assert_array_equal(result, expected)


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_a_dataframe_supplies_its_columns_as_numpy_arrays(engine):
    pd = pytest.importorskip("pandas")
    frame = pd.DataFrame({"x": X, "n": N}, index=[10, 20, 30, 40])
    for expression, expected in (("x + n", X + N), ("sum(x)", X.sum())):
        result = formulate.evaluate(expression, frame, engine=engine)
        assert type(result) is np.ndarray
        np.testing.assert_array_equal(result, expected)


def test_any_mapping_like_object_supplies_variables():
    class Columns:
        def __getitem__(self, name):
            return {"x": X}[name]

    np.testing.assert_array_equal(formulate.evaluate("x + 1", Columns()), X + 1)


# --- ROOT's multiple outputs ---


def test_colon_gives_a_flat_tuple():
    result = numpy_engine("x:y:x+y", syntax="root")
    assert isinstance(result, tuple)
    assert len(result) == 3
    for got, expected in zip(result, (X, Y, X + Y), strict=True):
        np.testing.assert_array_equal(got, expected)


def test_colon_converts_each_output():
    first, second = formulate.evaluate("1:x", {"x": X}, syntax="root")
    assert isinstance(first, np.ndarray)
    np.testing.assert_array_equal(second, X)


# --- Per-entry semantics on rectangular arrays ---

M = np.arange(6.0).reshape(3, 2)


def test_length_counts_per_entry():
    np.testing.assert_array_equal(
        numpy_engine("Length$(m)", {"m": M}, "root"), [2, 2, 2]
    )
    assert numpy_engine("Length$(x)", syntax="root") == len(X)


def test_length_of_a_scalar_is_an_error():
    with pytest.raises(ValueError, match="needs an array"):
        formulate.evaluate("Length$(1)", syntax="root")


def test_indexing_selects_within_each_entry():
    np.testing.assert_array_equal(numpy_engine("m[1]", {"m": M}, "root"), M[:, 1])
    cube = np.arange(24.0).reshape(2, 3, 4)
    np.testing.assert_array_equal(
        numpy_engine("c[2][3]", {"c": cube}, "root"), cube[:, 2, 3]
    )


def test_indexing_past_the_end_raises():
    with pytest.raises(IndexError):
        numpy_engine("m[2]", {"m": M}, "root")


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
        f"NumPy engine, not {written}."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        numpy_engine(f"m[{index}]", {"m": M, "n": N}, "root")


def test_negative_indices_say_they_are_unsupported():
    with pytest.raises(
        ValueError, match=r"not -1; negative indices are not supported\.$"
    ):
        numpy_engine("m[-1]", {"m": M}, "root")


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
        numpy_engine(expression, variables, "root")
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
        numpy_engine("u[0]", {"u": ak.Array([[1, 2], 3, [4]])}, "root")


def test_indexing_a_jagged_array_past_the_end_is_still_missing():
    """The dimension check does not turn a short entry into an error."""
    assert numpy_engine("v[2]", {"v": V}, "root").to_list() == [3.0, None, None]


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
    result = numpy_engine(expression, {"v": V, "s": S}, "root")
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
    assert result.to_list() == numpy_engine(expression, data, syntax).to_list()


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
    result = numpy_engine(expression, {"w": NESTED}, "root")
    assert result.to_list() == expected


def test_reductions_of_nested_entries_keep_missing_entries_and_dtype():
    nested = ak.values_astype(ak.Array([[[1, 2], [None]], None, [[]]]), np.float32)
    assert numpy_engine("Min$(w)", {"w": nested}, "root").to_list() == [1, None, 0]
    assert numpy_engine("Length$(w)", {"w": nested}, "root").to_list() == [3, None, 0]
    result = numpy_engine("Sum$(w)", {"w": nested}, "root")
    assert str(ak.type(result)) == "3 * ?float32"


def test_reductions_of_fixed_size_entries_reduce_all_of_them():
    """A fixed-size branch such as `x[2][3]/D`, which ROOT totals per entry."""
    cube = np.arange(24.0).reshape(4, 2, 3)
    data = {"c": cube}
    for function in ("Sum$", "Min$", "Max$"):
        reduce = {"Sum$": np.sum, "Min$": np.min, "Max$": np.max}[function]
        np.testing.assert_array_equal(
            numpy_engine(f"{function}(c)", data, "root"), reduce(cube, axis=(1, 2))
        )
    np.testing.assert_array_equal(numpy_engine("Length$(c)", data, "root"), [6] * 4)
    empty = {"c": np.zeros((3, 0, 2), dtype=np.float32)}
    result = numpy_engine("Min$(c)", empty, "root")
    assert result.tolist() == [0.0] * 3
    assert result.dtype == np.float32
    np.testing.assert_array_equal(numpy_engine("Length$(c)", empty, "root"), [0] * 3)


def test_jagged_indexing_two_levels_deep():
    nested = ak.Array([[[1.0, 2.0], [3.0]], [[4.0]], []])
    result = numpy_engine("w[0][1]", {"w": nested}, "root")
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
    with pytest.raises(ValueError, match='"erf" is not supported in the NumPy engine'):
        numpy_engine("TMath::Erf(x)", syntax="root")


def test_unsupported_construct_is_found_before_any_computation(monkeypatch):
    """The whole tree is checked first, so nothing is computed for nothing."""
    calls = []
    operators, _, _ = _evaluation._numpy_tables()
    monkeypatch.setitem(operators, "add", lambda *args: calls.append(args))
    with pytest.raises(ValueError, match="not supported"):
        numpy_engine("(x + y) * TMath::Erf(x)", syntax="root")
    assert calls == []


def test_unsupported_construct_is_reported_before_missing_variables():
    with pytest.raises(ValueError, match="not supported"):
        formulate.evaluate("TMath::Erf(x)", syntax="root")
    with pytest.raises(ValueError, match="not supported"):
        formulate.evaluate("TMath::Min(x, y)", syntax="root", engine="numexpr")


def test_unknown_engine():
    with pytest.raises(ValueError, match="Unknown engine 'jax'"):
        formulate.evaluate("1", engine="jax")


def test_unknown_syntax():
    with pytest.raises(ValueError, match="Unknown syntax 'python'"):
        formulate.evaluate("1", syntax="python")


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


@pytest.mark.parametrize("expression", ["a && b", "a || !b", "x[0] > 1", "a:b"])
def test_root_syntax_is_suggested_when_numexpr_fails(expression):
    with pytest.raises(formulate.ParseError) as info:
        formulate.evaluate(expression, {"a": X, "b": Y, "x": M})
    message = str(info.value)
    assert ROOT_HINT in message
    # It comes first, ahead of the suggestions for rewriting as NumExpr, which
    # are kept.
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


def test_numexpr_function_table_is_covered_by_the_numpy_engine():
    """What the NumExpr engine can run, the NumPy engine can too, but `contains`."""
    _, functions, _ = _evaluation._numpy_tables()
    assert set(NUMEXPR_FUNCTIONS) - set(functions) == {"contains"}


# --- Edge cases ---


@pytest.mark.parametrize("variables", [[1, 2], 42], ids=["list", "int"])
def test_variables_of_the_wrong_type_are_not_reported_as_missing(variables):
    with pytest.raises(TypeError):
        formulate.evaluate("x + 1", variables)


def test_guarded_division_and_log_do_not_warn():
    """Both branches of `where` are computed, as NumPy is eager; the suite runs
    with warnings as errors, so a warning here fails the test."""
    x = np.array([0.0, 2.0, -1.0])
    np.testing.assert_array_equal(
        formulate.evaluate("where(x > 0, 1 / x, 0)", {"x": x}), [0.0, 0.5, 0.0]
    )
    np.testing.assert_array_equal(
        formulate.evaluate("where(x > 0, log(x), 0)", {"x": x}), [0.0, np.log(2), 0.0]
    )
    result = formulate.evaluate("1 / x", {"x": x})
    assert np.isinf(result[0])
    assert np.isnan(formulate.evaluate("0 / x", {"x": x})[0])


def test_overflow_still_follows_numpy_settings():
    with pytest.raises(RuntimeWarning, match="overflow"):
        formulate.evaluate("x * 1e308", {"x": np.array([10.0])})


def test_jagged_division_by_zero_does_not_warn():
    result = formulate.evaluate("1 / v", {"v": ak.Array([[0.0, 2.0], []])})
    assert result.to_list() == [[math.inf, 0.5], []]


# --- Function arity ---


def numpy_engine_functions():
    _, functions, _ = _evaluation._numpy_tables()
    return set(functions)


def test_arity_table_covers_every_function_an_engine_runs():
    assert set(ARITIES) == numpy_engine_functions() | set(NUMEXPR_FUNCTIONS)


def call(function, count):
    """`function` applied to `count` arguments; NumExpr's `where` wants a
    boolean condition first."""
    first = "c" if function == "where" else "x"
    names = [first, *["x"] * (count - 1)] if count else []
    return Call(function, tuple(Symbol(name) for name in names))


ARITY_DATA = {"x": X + 4, "c": X > 0}


@pytest.mark.parametrize("function", sorted(numpy_engine_functions()))
def test_arity_table_matches_the_numpy_engine(function):
    """Every function runs with the count the table gives, and no other."""
    expected = ARITIES[function]
    call(function, expected).evaluate(ARITY_DATA)
    for count in (expected - 1, expected + 1):
        with pytest.raises(ValueError, match=rf"takes {expected} argument"):
            call(function, count).evaluate(ARITY_DATA)


@pytest.mark.parametrize(
    "function", sorted(set(NUMEXPR_FUNCTIONS) - {"contains", "pow"})
)
def test_arity_table_matches_the_numexpr_engine(function):
    expected = ARITIES[function]
    call(function, expected).evaluate(ARITY_DATA, engine="numexpr")
    with pytest.raises(ValueError, match=rf"takes {expected} argument"):
        call(function, expected + 1).evaluate(ARITY_DATA, engine="numexpr")


def test_contains_arity_is_checked_by_the_numexpr_engine():
    strings = np.array([b"abc", b"xyz"])
    result = formulate.evaluate("contains(s, s)", {"s": strings}, engine="numexpr")
    np.testing.assert_array_equal(result, [True, True])
    with pytest.raises(ValueError, match='"contains" takes 2 arguments, not 1'):
        formulate.evaluate("contains(s)", {"s": strings}, engine="numexpr")


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_an_extra_argument_does_not_overwrite_an_array(engine):
    """NumPy would take it as `out=` and write the result into it."""
    y = Y.copy()
    with pytest.raises(ValueError, match='"sqrt" takes 1 argument, not 2'):
        formulate.evaluate("sqrt(x, y)", {"x": X, "y": y}, engine=engine)
    np.testing.assert_array_equal(y, Y)


def test_arity_errors_use_the_spelling_the_user_wrote():
    with pytest.raises(ValueError, match='"TMath::Min" takes 2 arguments, not 1'):
        numpy_engine("TMath::Min(x)", syntax="root")
    with pytest.raises(ValueError, match='"where" takes 3 arguments, not 1'):
        numpy_engine("where(x > 2)")


def test_arity_is_checked_before_any_computation(monkeypatch):
    calls = []
    operators, _, _ = _evaluation._numpy_tables()
    monkeypatch.setitem(operators, "add", lambda *args: calls.append(args))
    with pytest.raises(ValueError, match="takes 1 argument"):
        numpy_engine("(x + y) * sum(x, y)")
    assert calls == []


# --- Constants and variables of the same name ---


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
def test_a_constant_cannot_hide_a_variable(variables, engine):
    with pytest.raises(ValueError, match="'tau' is read as the constant 'tau'"):
        formulate.evaluate("tau > 3", variables, engine=engine)


def test_a_constant_cannot_hide_a_variable_under_another_spelling():
    with pytest.raises(ValueError, match="'twopi' is read as the constant 'tau'"):
        formulate.evaluate("twopi * x", {"twopi": X, "x": X})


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
        formulate.evaluate("pi * x", Columns())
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
        formulate.evaluate("tau * x", variables)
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


# --- Object arrays ---


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
def test_object_arrays_are_refused(engine):
    """uproot's library="np" for a jagged branch: an array of arrays."""
    pt = np.empty(2, dtype=object)
    pt[0] = np.array([1.0, 2.0])
    pt[1] = np.array([3.0, 4.0])
    with pytest.raises(TypeError, match="library='ak'"):
        formulate.evaluate("Sum$(pt)", {"pt": pt}, syntax="root", engine=engine)


# --- The NumExpr engine's limits ---


@pytest.mark.parametrize(
    "expression", ["sum(x) + 1", "1 + sum(x)", "sum(sum(x))", "where(x > 0, max(x), 0)"]
)
def test_numexpr_engine_reduces_only_at_the_root(expression):
    with pytest.raises(ValueError, match=r"outermost operation.*engine='numpy'"):
        numexpr_engine(expression)


def test_numexpr_engine_does_not_blame_a_variable_outside_the_reduction():
    data = {"x": X, "y": np.ones((4, 2))}
    with pytest.raises(ValueError, match="outermost") as info:
        numexpr_engine("sum(x) + y", data)
    assert "'y'" not in str(info.value)
    np.testing.assert_array_equal(numpy_engine("sum(x) + y", data), X.sum() + 1)


def test_numexpr_engine_explains_a_too_deeply_nested_expression():
    expression = " + ".join(["x"] * 250)
    with pytest.raises(ValueError, match=r"nested parentheses.*engine='numpy'"):
        numexpr_engine(expression)
    np.testing.assert_array_equal(numpy_engine(expression), X * 250)


def test_numexpr_engine_reports_other_missing_operations_as_they_are():
    with pytest.raises(NotImplementedError, match="invert_dd"):
        numexpr_engine("~x")


# --- Booleans in arithmetic ---

A = np.array([0.0, 2.0, 3.0])
B = np.array([2.0, 0.0, 3.0])

BOOLEAN_ARITHMETIC = [
    ("(a > 1) + (b > 1)", [1, 1, 2]),
    ("(a > 1) + (b > 1) == 2", [False, False, True]),
    ("(a > 1) - (b > 1)", [-1, 1, 0]),
    ("(a > 1) * (b > 1)", [0, 0, 1]),
    ("(a > 1) / 2", [0.0, 0.5, 0.5]),
    ("(a > 1) % 2", [0, 1, 1]),
    ("-(a > 1)", [0, -1, -1]),
    ("+(a > 1)", [0, 1, 1]),
    ("true + true", 2),
]


@pytest.mark.parametrize(("expression", "expected"), BOOLEAN_ARITHMETIC)
def test_booleans_count_as_numbers_in_arithmetic(expression, expected):
    """As in ROOT, where a passed cut is 1."""
    result = formulate.evaluate(expression, {"a": A, "b": B}, syntax="root")
    np.testing.assert_array_equal(result, expected)
    assert result.dtype.kind != "b" or "==" in expression


def test_booleans_count_as_numbers_in_awkward_arithmetic():
    result = numpy_engine("(v > 2) + (v > 1)", {"v": V}, "root")
    assert result.to_list() == [[0, 1, 2], [], [2, 2]]
    assert numpy_engine("-(v > 2)", {"v": V}, "root").to_list() == [
        [0, 0, -1],
        [],
        [-1, -1],
    ]


@pytest.mark.parametrize("engine", _evaluation.ENGINES)
@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("(pt > 20) * pt", [0.0, 30.0]),
        ("pt * (pt > 20)", [0.0, 30.0]),
        ("(pt > 20) + pt", [10.0, 31.0]),
        ("(pt > 20) / pt", [0.0, 1 / 30]),
    ],
)
def test_booleans_next_to_floats_keep_the_float_type(expression, expected, engine):
    """A cut times a float32 branch stays float32, as in NumExpr and NumPy."""
    pt = np.array([10.0, 30.0], dtype=np.float32)
    result = formulate.evaluate(expression, {"pt": pt}, engine=engine)
    assert result.dtype == np.float32
    np.testing.assert_allclose(result, expected, rtol=1e-6)


def test_booleans_next_to_awkward_floats_keep_the_float_type():
    pt = ak.values_astype(ak.Array([[10.0, 30.0], []]), np.float32)
    result = numpy_engine("(pt > 20) * pt", {"pt": pt}, "numexpr")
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
