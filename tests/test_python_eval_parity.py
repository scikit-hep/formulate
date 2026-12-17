"""Differential parity tests comparing ``formulate.evaluate(..., syntax="python")``
against Python's own ``eval`` in both values and dtype.

This is the R8 starter corpus for the Python syntax: every expression is
evaluated through formulate and through ``eval`` on the same inputs, asserting
that values, dtypes, and container types (NumPy arrays across all integer and
float dtypes, awkward arrays, NumPy object arrays, and pandas Series) agree.
"""

from __future__ import annotations

import awkward as ak
import numpy as np
import pytest

import formulate

EVAL_GLOBALS = {
    "__builtins__": {},
    "np": np,
    "numpy": np,
    "abs": np.abs,
    "absolute": np.absolute,
    "arccos": np.arccos,
    "arccosh": np.arccosh,
    "arcsin": np.arcsin,
    "arcsinh": np.arcsinh,
    "arctan": np.arctan,
    "arctan2": np.arctan2,
    "arctanh": np.arctanh,
    "cbrt": np.cbrt,
    "ceil": np.ceil,
    "conj": np.conj,
    "conjugate": np.conjugate,
    "copysign": np.copysign,
    "cos": np.cos,
    "cosh": np.cosh,
    "exp": np.exp,
    "exp2": np.exp2,
    "expm1": np.expm1,
    "fabs": np.fabs,
    "floor": np.floor,
    "fmax": np.fmax,
    "fmin": np.fmin,
    "hypot": np.hypot,
    "isfinite": np.isfinite,
    "isinf": np.isinf,
    "isnan": np.isnan,
    "log": np.log,
    "log10": np.log10,
    "log1p": np.log1p,
    "log2": np.log2,
    "logical_and": np.logical_and,
    "logical_not": np.logical_not,
    "logical_or": np.logical_or,
    "maximum": np.maximum,
    "minimum": np.minimum,
    "neg": np.negative,
    "nextafter": np.nextafter,
    "pi": np.pi,
    "pow": pow,
    "rint": np.rint,
    "round": np.round,
    "signbit": np.signbit,
    "sin": np.sin,
    "sinh": np.sinh,
    "sqrt": np.sqrt,
    "tan": np.tan,
    "tanh": np.tanh,
    "tau": 2.0 * np.pi,
    "trunc": np.trunc,
    "where": np.where,
}

INT_DTYPES = [
    "int8",
    "int16",
    "int32",
    "int64",
    "uint8",
    "uint16",
    "uint32",
    "uint64",
]
FLOAT_DTYPES = ["float32", "float64"]
ALL_NUMERIC_DTYPES = [*INT_DTYPES, *FLOAT_DTYPES]


def _assert_parity(actual, expected):
    """Assert that `actual` and `expected` agree in container, dtype, and values."""
    if isinstance(expected, ak.Array):
        assert isinstance(actual, ak.Array)
        assert str(actual.type) == str(expected.type)
        assert ak.almost_equal(actual, expected, rtol=1e-6, atol=1e-12)
        return

    if hasattr(expected, "iloc"):
        assert type(actual) is type(expected)
        assert actual.dtype == expected.dtype
        assert actual.index.equals(expected.index)
        np.testing.assert_allclose(
            actual.to_numpy(), expected.to_numpy(), rtol=1e-6, atol=1e-12
        )
        return

    if isinstance(expected, np.ndarray) and expected.dtype == object:
        assert isinstance(actual, np.ndarray)
        assert actual.dtype == object
        assert len(actual) == len(expected)
        for a_item, e_item in zip(actual, expected, strict=True):
            _assert_parity(a_item, e_item)
        return

    if isinstance(expected, (np.ndarray, np.generic)):
        assert isinstance(actual, (np.ndarray, np.generic))
        assert actual.dtype == expected.dtype
        if expected.dtype.kind == "f":
            np.testing.assert_allclose(actual, expected, rtol=1e-6, atol=1e-12)
        else:
            np.testing.assert_array_equal(actual, expected)
        return

    assert type(actual) is type(expected)
    assert actual == expected


def _run_parity(expr: str, data: dict):
    expected = eval(expr, EVAL_GLOBALS, data)
    actual = formulate.evaluate(expr, data, syntax="python", engine="python")
    _assert_parity(actual, expected)


# --- NumPy arrays across int8..uint64 and float32/float64 ---


NUMERIC_EXPRESSIONS = [
    "x",
    "x + y",
    "x - y",
    "x * y",
    "x / y",
    "x // y",
    "x % y",
    "x ** 2",
    "x * 0.5",
    "x + 1",
    "+x",
    "x < y",
    "x <= y",
    "x > y",
    "x >= y",
    "x == y",
    "x != y",
    "(x > 1) & (y > 1)",
    "(x > 1) | (y > 1)",
    "(x > 1) ^ (y > 1)",
    "~(x > 1)",
    "abs(x)",
    "absolute(x)",
    "np.abs(x)",
    "np.absolute(x)",
    "minimum(x, y)",
    "np.maximum(x, y)",
    "fmin(x, y)",
    "fmax(x, y)",
    "isfinite(x)",
    "isinf(x)",
    "isnan(x)",
    "signbit(x)",
    "where(x > y, x, y)",
    "np.where(x > 2, x, 0)",
    "logical_and(x > 1, y > 1)",
    "logical_or(x > 1, y > 1)",
    "logical_not(x > 1)",
    "np.logical_and(x > 1, y > 1)",
    "np.logical_or(x > 1, y > 1)",
    "np.logical_not(x > 1)",
    "x * pi + tau",
    "x * np.pi + np.e",
]

SIGNED_AND_FLOAT_EXPRESSIONS = [
    "-x",
    "neg(x)",
    "np.negative(x)",
    "-(x ** 2)",
    "sqrt(x)",
    "cbrt(x)",
    "np.sqrt(x)",
    "exp2(x * 0.5)",
    "fabs(x)",
    "hypot(x, y)",
    "copysign(x, y)",
    "nextafter(x, y)",
    "rint(x * 0.5)",
    "round(x * 0.5)",
    "round(x * 0.333, 1)",
    "trunc(x * 0.5)",
    "sin(x) + cos(y)",
    "tan(x * 0.1)",
    "exp(x * 0.1) + log(y)",
    "log10(x) + log2(y)",
    "log1p(x) + expm1(x * 0.1)",
    "ceil(x * 0.5) + floor(y * 0.5)",
    "arctan2(x, y)",
    "sinh(x * 0.1) + cosh(y * 0.1) + tanh(x * 0.1)",
]

INT_BITWISE_EXPRESSIONS = [
    "x & y",
    "x | y",
    "x ^ y",
    "~x",
    "x << 1",
    "x >> 1",
    "(x << 1) | (y >> 1)",
    "x + y << 1",
    "x & y ^ x | y",
    "(x // 2) + (y % 2)",
]


@pytest.mark.parametrize("dtype", ALL_NUMERIC_DTYPES)
@pytest.mark.parametrize("expr", NUMERIC_EXPRESSIONS)
def test_numpy_numeric_parity(dtype, expr):
    rng = np.random.default_rng(42)
    if np.dtype(dtype).kind == "f":
        x = rng.uniform(1.0, 10.0, size=8).astype(dtype)
        y = rng.uniform(1.0, 10.0, size=8).astype(dtype)
    else:
        # Small positive values that stay in range for int8..uint64
        x = rng.integers(1, 10, size=8).astype(dtype)
        y = rng.integers(1, 10, size=8).astype(dtype)
    _run_parity(expr, {"x": x, "y": y})


@pytest.mark.parametrize("dtype", ["int8", "int16", "int32", "int64", *FLOAT_DTYPES])
@pytest.mark.parametrize("expr", SIGNED_AND_FLOAT_EXPRESSIONS)
def test_numpy_signed_and_float_parity(dtype, expr):
    x = np.array([1, 2, 3, 4], dtype=dtype)
    y = np.array([2, 3, 4, 5], dtype=dtype)
    _run_parity(expr, {"x": x, "y": y})


@pytest.mark.parametrize("dtype", INT_DTYPES)
@pytest.mark.parametrize("expr", INT_BITWISE_EXPRESSIONS)
def test_numpy_int_bitwise_parity(dtype, expr):
    x = np.array([1, 2, 5, 7], dtype=dtype)
    y = np.array([3, 1, 4, 2], dtype=dtype)
    _run_parity(expr, {"x": x, "y": y})


@pytest.mark.parametrize(
    "expr",
    [
        "a & b",
        "a | b",
        "a ^ b",
        "~a",
        "a + b",
        "a * 1",
        "a == True",
        "b != False",
        "where(a, 1, 0)",
    ],
)
def test_numpy_bool_parity(expr):
    a = np.array([True, False, True, False])
    b = np.array([True, True, False, False])
    _run_parity(expr, {"a": a, "b": b})


# --- Awkward arrays ---


@pytest.mark.parametrize(
    "expr",
    [
        "x",
        "x + y",
        "x * 0.5",
        "x // 2",
        "x ** 2",
        "sqrt(x) + abs(y)",
        "hypot(x, y) + cbrt(x)",
        "round(x * 0.333, 1)",
        "isfinite(x) & ~isnan(y)",
        "(x > 1) & (y > 1)",
        "where(x > y, x, y)",
        "x * pi",
    ],
)
@pytest.mark.parametrize("dtype", ["float32", "float64", "int32"])
def test_awkward_parity(expr, dtype):
    x = ak.values_astype(ak.Array([[1, 2, 3], [], [4, 5]]), dtype)
    y = ak.values_astype(ak.Array([[2, 1, 4], [], [3, 6]]), dtype)
    _run_parity(expr, {"x": x, "y": y})


@pytest.mark.parametrize("expr", ["x << 1", "x >> 1", "x & y", "x | y", "x ^ y", "~x"])
def test_awkward_int_bitwise_parity(expr):
    x = ak.Array([[1, 2, 5], [], [7]])
    y = ak.Array([[3, 1, 4], [], [2]])
    _run_parity(expr, {"x": x, "y": y})


# --- NumPy object arrays (uproot library="np" jagged branches) ---


@pytest.mark.parametrize(
    "expr",
    [
        "x",
        "x + y",
        "x - y",
        "x * 2",
        "x * 0.5",
        "x / y",
        "x // 2",
    ],
)
def test_numpy_object_array_parity(expr):
    x = np.empty(3, dtype=object)
    x[0] = np.array([1.0, 2.0], dtype=np.float32)
    x[1] = np.array([], dtype=np.float32)
    x[2] = np.array([4.0, 5.0, 6.0], dtype=np.float32)

    y = np.empty(3, dtype=object)
    y[0] = np.array([2.0, 1.0], dtype=np.float32)
    y[1] = np.array([], dtype=np.float32)
    y[2] = np.array([3.0, 5.0, 2.0], dtype=np.float32)

    _run_parity(expr, {"x": x, "y": y})


# --- pandas Series ---


@pytest.mark.parametrize(
    "expr",
    [
        "x",
        "x + y",
        "x * 0.5",
        "x // 2",
        "x ** 2",
        "(x > 1) & (y > 1)",
        "sqrt(x) + abs(y)",
        "x * pi",
    ],
)
def test_pandas_series_parity(expr):
    pd = pytest.importorskip("pandas")
    index = pd.Index(["a", "b", "c", "d"], name="entry")
    x = pd.Series([1.0, 2.0, 3.0, 4.0], index=index, dtype="float32")
    y = pd.Series([2.0, 1.0, 4.0, 3.0], index=index, dtype="float32")
    _run_parity(expr, {"x": x, "y": y})


# --- getter= parity ---


def test_getter_parity():
    data = {
        "evt/P3/P3.Py": np.array([1.0, 2.0, 3.0], dtype=np.float32),
        "ArrayI32[10]": np.array([4, 5, 6], dtype=np.int32),
    }
    expr = "get('evt/P3/P3.Py') * 0.5 + get('ArrayI32[10]')"
    expected = eval(expr, {**EVAL_GLOBALS, "get": data.__getitem__}, {})
    actual = formulate.from_python(expr, getter="get").evaluate(data)
    _assert_parity(actual, expected)
