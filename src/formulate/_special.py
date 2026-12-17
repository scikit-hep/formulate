# Licensed under a 3-clause BSD style license, see LICENSE.

"""Pure-NumPy implementations of special math functions.

Used by the ``"python"`` evaluation engine for ``erf``, ``erfc``,
``factorial``, ``gamma`` and ``lngamma`` so that evaluating them does not
require SciPy. NumPy is imported lazily through :mod:`formulate.extras`,
keeping formulate's own import free of NumPy.

The algorithms are standard double-precision approximations:

- ``erf`` and ``erfc`` use Cody's (1969) rational Chebyshev approximations
  across three regions of ``|x|``, giving ~1e-15 relative accuracy across the
  real line without cancellation in ``erfc`` for large positive ``x``.
- ``gamma`` and ``lngamma`` use Godfrey's Lanczos approximation (``g = 7``,
  9 terms) with Euler's reflection formula for ``x < 0.5``.
- ``factorial(x)`` computes ``gamma(x + 1)`` for ``x >= 0`` and ``nan`` for
  negative inputs.
"""

from __future__ import annotations

import math
import sys
from typing import TYPE_CHECKING, Any

from . import extras

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable

# --- Cody (1969) rational Chebyshev coefficients for erf / erfc ---

_ERF_A = (
    3.16112374387056560e00,
    1.13864154151050156e02,
    3.77485237685302021e02,
    3.20937758913846947e03,
    1.85777706184603153e-1,
)
_ERF_B = (
    2.36012909523441209e01,
    2.44024637934444173e02,
    1.28261652607737228e03,
    2.84423683343917062e03,
)
_ERFC_C = (
    5.64188496988670089e-1,
    8.88314979438837594e00,
    6.61191906371416295e01,
    2.98635138197400131e02,
    8.81952221241769090e02,
    1.71204761263407058e03,
    2.05107837782607147e03,
    1.23033935479799725e03,
    2.15311535474403846e-8,
)
_ERFC_D = (
    1.57449261107098347e01,
    1.17693950891312499e02,
    5.37181101862009858e02,
    1.62138957456669019e03,
    3.29079923573345963e03,
    4.36261909014324716e03,
    3.43936767414372164e03,
    1.23033935480374942e03,
)
_ERFC_P = (
    3.05326634961232344e-1,
    3.60344899949804439e-1,
    1.25781726111229246e-1,
    1.60837851487422766e-2,
    6.58749161529837803e-4,
    1.63153871373020978e-2,
)
_ERFC_Q = (
    2.56852019228982242e00,
    1.87295284992346047e00,
    5.27905102951428412e-1,
    6.05183413124413191e-2,
    2.33520497626869185e-3,
)
_INV_SQRT_PI = 1.0 / math.sqrt(math.pi)

# --- Godfrey's Lanczos coefficients (g = 7, n = 9) for gamma / lgamma ---

_LANCZOS_G = 7.0
_LANCZOS_P = (
    0.99999999999980993,
    676.5203681218851,
    -1259.1392167224028,
    771.32342877765313,
    -176.61502916214059,
    12.507343278686905,
    -0.13857109526572012,
    9.9843695780195716e-6,
    1.5056327351493116e-7,
)
_HALF_LOG_2PI = 0.5 * math.log(2.0 * math.pi)
_SQRT_2PI = math.sqrt(2.0 * math.pi)
_LOG_PI = math.log(math.pi)


def _apply_kernel(kernel: Callable[[Any], Any], value: Any, name: str) -> Any:
    """Apply a float64 NumPy kernel while preserving the caller's container.

    Handles awkward arrays (arbitrary nesting and option types), pandas Series
    (preserving index and name), NumPy object arrays (jagged ``library='np'``
    branches), NumPy ndarrays (keeping float32/float16 precision), and scalars.
    `name` is the function's name for the error raised on complex or other
    non-real input, which the float64 cast would otherwise silently mangle.
    """
    np = extras.numpy()

    def run(arr: Any) -> Any:
        raw = np.asarray(arr)
        if raw.dtype.kind not in "biuf":
            # Casting would drop an imaginary part (or fail on strings) with
            # at most a warning; the kernels are real-valued only.
            msg = (
                f'Function "{name}" supports only real numbers, '
                f"not values of dtype {raw.dtype}."
            )
            raise TypeError(msg)
        result = kernel(raw.astype(np.float64, copy=False))
        if raw.dtype.kind == "f" and raw.dtype.itemsize < 8:
            with np.errstate(over="ignore"):
                return result.astype(raw.dtype)
        return result

    ak = sys.modules.get("awkward")
    if ak is not None and isinstance(value, ak.Array):

        def transform(layout: Any, **_kwargs: Any) -> Any:
            if layout.is_numpy:
                return ak.contents.NumpyArray(run(layout.data))
            return None

        return ak.transform(transform, value)

    if hasattr(value, "iloc") and hasattr(value, "name"):
        return type(value)(run(value.to_numpy()), index=value.index, name=value.name)

    if isinstance(value, np.ndarray) and value.dtype == object:
        # Assign entry by entry: assigning a list of equal-length arrays at
        # once would make NumPy stack them and spread their numbers over the
        # slots, one number per entry.
        out = np.empty(value.shape, dtype=object)
        for index in np.ndindex(value.shape):
            item = value[index]
            result = run(item)
            out[index] = result[()] if np.ndim(item) == 0 else result
        return out

    result = run(value)
    if np.ndim(value) == 0:
        return result[()]
    return result


def _erfc_parts(y: Any) -> tuple[Any, Any]:
    """Compute ``erf(y)`` (for ``y <= 0.46875``) and ``erfc(y)`` for ``y >= 0``."""
    np = extras.numpy()
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        # Region 1: y <= 0.46875
        ysq = y * y
        num1 = _ERF_A[4] * ysq + _ERF_A[0]
        den1 = ysq + _ERF_B[0]
        for a, b in zip(_ERF_A[1:4], _ERF_B[1:4], strict=True):
            num1 = num1 * ysq + a
            den1 = den1 * ysq + b
        erf1 = y * (num1 / den1)

        # Region 2: 0.46875 < y <= 4.0
        num2 = _ERFC_C[8] * y + _ERFC_C[0]
        den2 = y + _ERFC_D[0]
        for c, d in zip(_ERFC_C[1:8], _ERFC_D[1:8], strict=True):
            num2 = num2 * y + c
            den2 = den2 * y + d
        ysq2 = np.trunc(y * 16.0) / 16.0
        delta = (y - ysq2) * (y + ysq2)
        exp_neg_ysq = np.exp(-ysq2 * ysq2) * np.exp(-delta)
        erfc2 = exp_neg_ysq * (num2 / den2)

        # Region 3: 4.0 < y < 26.543
        inv_ysq = 1.0 / ysq
        num3 = _ERFC_P[5] * inv_ysq + _ERFC_P[0]
        den3 = inv_ysq + _ERFC_Q[0]
        for p, q in zip(_ERFC_P[1:5], _ERFC_Q[1:5], strict=True):
            num3 = num3 * inv_ysq + p
            den3 = den3 * inv_ysq + q
        erfc3 = exp_neg_ysq * (_INV_SQRT_PI - inv_ysq * (num3 / den3)) / y

        erfc_y = np.where(
            y <= 0.46875,
            1.0 - erf1,
            np.where(y <= 4.0, erfc2, np.where(y < 26.543, erfc3, 0.0)),
        )
        return erf1, erfc_y


def _erf_kernel(x: Any) -> Any:
    np = extras.numpy()
    y = np.abs(x)
    erf1, erfc_y = _erfc_parts(y)
    result = np.where(y <= 0.46875, erf1, 1.0 - erfc_y)
    result = np.where(np.isnan(x), np.nan, result)
    return np.copysign(result, x)


def _erfc_kernel(x: Any) -> Any:
    np = extras.numpy()
    y = np.abs(x)
    _, erfc_y = _erfc_parts(y)
    result = np.where(x < 0.0, 2.0 - erfc_y, erfc_y)
    return np.where(np.isnan(x), np.nan, result)


def _lanczos_series(z: Any) -> Any:
    """Evaluate the Lanczos sum ``A_g(z - 1)`` for ``z >= 0.5``."""
    np = extras.numpy()
    zm1 = z - 1.0
    acc = np.full_like(z, _LANCZOS_P[0])
    for i, coeff in enumerate(_LANCZOS_P[1:], start=1):
        acc = acc + coeff / (zm1 + i)
    return acc


def _gamma_kernel(x: Any) -> Any:
    np = extras.numpy()
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        reflect = x < 0.5
        z = np.where(reflect, 1.0 - x, x)
        t = z + (_LANCZOS_G - 0.5)
        series = _lanczos_series(z)
        half_exp = 0.5 * (z - 0.5)
        t_half = np.power(t, half_exp)
        g = _SQRT_2PI * t_half * np.exp(-t) * t_half * series
        # For large z (> 172), exp(-t) underflows to 0 while t_half overflows
        # to inf, producing inf * 0 = nan; Gamma(z) overflows float64 there.
        g = np.where(z > 172.0, np.inf, g)

        # Reflection: Gamma(x) = pi / (sin(pi * x) * Gamma(1 - x)).
        # Shift by round(x) first so sin(pi * x) stays accurate at large |x|.
        n = np.round(x)
        sign = np.where((n % 2.0) == 0.0, 1.0, -1.0)
        sin_pi_x = sign * np.sin(math.pi * (x - n))
        g_ref = math.pi / (sin_pi_x * g)

        result = np.where(reflect, g_ref, g)
        is_neg_int = (x < 0.0) & (x == np.floor(x)) & np.isfinite(x)
        result = np.where(is_neg_int, np.nan, result)
        result = np.where(x == 0.0, np.copysign(np.inf, x), result)
        result = np.where((x == 1.0) | (x == 2.0), 1.0, result)
        result = np.where(np.isposinf(x), np.inf, result)
        result = np.where(np.isneginf(x), np.nan, result)
        return np.where(np.isnan(x), np.nan, result)


def _lgamma_kernel(x: Any) -> Any:
    np = extras.numpy()
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        reflect = x < 0.5
        z = np.where(reflect, 1.0 - x, x)
        t = z + (_LANCZOS_G - 0.5)
        series = _lanczos_series(z)
        lg = _HALF_LOG_2PI + (z - 0.5) * np.log(t) - t + np.log(series)

        frac = x - np.round(x)
        sin_pi_x = np.abs(np.sin(math.pi * frac))
        lg_ref = _LOG_PI - np.log(sin_pi_x) - lg

        result = np.where(reflect, lg_ref, lg)
        is_pole = (x <= 0.0) & (x == np.floor(x)) & np.isfinite(x)
        result = np.where(is_pole, np.inf, result)
        result = np.where((x == 1.0) | (x == 2.0), 0.0, result)
        result = np.where(np.isinf(x), np.inf, result)
        return np.where(np.isnan(x), np.nan, result)


def _factorial_kernel(x: Any) -> Any:
    np = extras.numpy()
    result = _gamma_kernel(x + 1.0)
    return np.where(x < 0.0, np.nan, result)


def erf(x: Any) -> Any:
    """Element-wise error function."""
    return _apply_kernel(_erf_kernel, x, "erf")


def erfc(x: Any) -> Any:
    """Element-wise complementary error function ``1 - erf(x)``."""
    return _apply_kernel(_erfc_kernel, x, "erfc")


def gamma(x: Any) -> Any:
    """Element-wise gamma function."""
    return _apply_kernel(_gamma_kernel, x, "gamma")


def lgamma(x: Any) -> Any:
    """Element-wise natural logarithm of ``|gamma(x)|``."""
    return _apply_kernel(_lgamma_kernel, x, "lngamma")


def factorial(x: Any) -> Any:
    """Element-wise factorial ``gamma(x + 1)`` for ``x >= 0``."""
    return _apply_kernel(_factorial_kernel, x, "factorial")
