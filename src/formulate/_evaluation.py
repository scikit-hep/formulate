# Licensed under a 3-clause BSD style license, see LICENSE.

"""The engines behind :func:`formulate.evaluate`.

``"numpy"`` walks the AST itself, applying a NumPy function at every node; the
tables it does that with are built here, the first time they are needed, so
that importing formulate never imports NumPy. ``"numexpr"`` renders the
expression as :meth:`~formulate.AST.AST.to_numexpr` does, with each variable
under a generated name, and hands the string to NumExpr.

Both read data the same way: the first axis of an array is the entries, and a
reduction such as ``sum`` works along the last one, so it totals each entry of
a 2-D or jagged array, as ROOT's ``Sum$`` does, and a 1-D array as a whole, as
NumExpr's ``sum`` does.
"""

import functools
import math
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import ModuleType
from typing import TYPE_CHECKING, Any

from . import extras
from ._traversal import fold
from .identifiers import NUMEXPR_CONSTANTS, PYTHON_FUNCTIONS

if TYPE_CHECKING:  # pragma: no cover
    from .AST import AST

ENGINES = ("numpy", "numexpr")
"""The values `engine` accepts."""

REDUCTIONS = frozenset({"sum", "prod", "min", "max"})
"""Functions that reduce an array along its last axis."""


@dataclass(frozen=True, slots=True)
class _Evaluator:
    """What evaluating a tree needs, as `_Backend` is what rendering one needs.

    The tables map canonical names to callables rather than to spellings, and
    are built below, the first time they are needed, so that the AST module
    never has to import the array library they come from. `values` holds the data each
    variable was bound to; every name the expression reads is already in it.
    """

    name: str
    operators: Mapping[str, Callable[..., Any]]
    functions: Mapping[str, Callable[..., Any]]
    constants: Mapping[str, Any]
    index: Callable[..., Any]
    values: Mapping[str, Any]


def evaluate(ast: "AST", variables: Any, engine: str) -> Any:
    """Evaluate `ast` with `engine`, reading its variables from `variables`."""
    if engine == "numpy":
        return _evaluate_numpy(ast, variables)
    if engine == "numexpr":
        return _evaluate_numexpr(ast, variables)
    expected = ", ".join(repr(name) for name in ENGINES)
    msg = f"Unknown engine {engine!r}; expected one of {expected}."
    raise ValueError(msg)


# What a lookup that misses raises. KeyError from a dict or a DataFrame, the
# IndexError subclass an awkward record array raises, and the ValueError of a
# NumPy structured array. Anything else, such as the TypeError from passing a
# list, is a mistake to report as it is -- except below the top level, where
# the container is a value found in the data rather than the caller's choice,
# and a float or a plain list that has no fields simply has no such field.
_MISSES = (LookupError, ValueError)
_NESTED_MISSES = (*_MISSES, TypeError)

_NOT_FOUND = object()


def _lookup(variables: Any, name: str) -> Any:
    """The value of `name` in `variables`, or `_NOT_FOUND`.

    A dotted name is first looked up as one key, so a flat container keyed by
    ROOT branch names, as uproot's ``tree.arrays()`` is, always finds its own
    `branch.leaf`. Only if that misses is the name split at a dot and the rest
    looked up inside what the first part names, which is how a leaf-list branch
    or an unsplit object comes out of uproot: a record `b` with a field `x`.

    The search is depth first, trying the longest key at every level before a
    shorter one, so `a.b.c` tries ``v["a.b.c"]``, ``v["a.b"]["c"]``,
    ``v["a"]["b.c"]`` and then ``v["a"]["b"]["c"]``, and the first that exists
    is the value. A name no container splits in more than one way costs exactly
    one lookup per level.
    """
    parts = name.split(".")
    # (container, first part, one past the last part) of each key still to
    # try. A hit pushes its own descent after the shorter key at its level, so
    # the descent is tried first.
    pending = [(variables, 0, len(parts))]
    while pending:
        container, start, stop = pending.pop()
        if stop - 1 > start:
            pending.append((container, start, stop - 1))
        misses = _NESTED_MISSES if start else _MISSES
        try:
            value = container[".".join(parts[start:stop])]
        except misses:
            continue
        if stop == len(parts):
            return value
        pending.append((value, stop, len(parts)))
    return _NOT_FOUND


def _bind(ast: "AST", variables: Any) -> dict[str, Any]:
    """Look up every variable `ast` reads, reporting all missing ones at once."""
    values: dict[str, Any] = {}
    missing: list[str] = []
    for name in ast.variables:
        value = _NOT_FOUND if variables is None else _lookup(variables, name)
        if value is _NOT_FOUND:
            missing.append(name)
        else:
            values[name] = value
    if missing:
        msg = f"Values were not given for: {', '.join(missing)}."
        if variables is None:
            # numexpr.evaluate reads the caller's variables when it is given
            # none; this does not, which is easy to forget when switching.
            msg += (
                " Pass them as the 'variables' argument, such as a dict of"
                " arrays: they are not read from the calling scope."
            )
        raise NameError(msg)
    return values


def _awkward(array: Any) -> ModuleType | None:
    """Awkward Array's module if `array` is one of its arrays, else None.

    Read from `sys.modules` rather than imported: an awkward array cannot exist
    unless awkward is already loaded, and anything else must not pay for, or
    require, importing it.
    """
    ak = sys.modules.get("awkward")
    if ak is not None and isinstance(array, ak.Array):
        return ak
    return None


# --- The NumPy engine ---


@functools.cache
def _numpy_tables() -> tuple[
    dict[str, Callable[..., Any]], dict[str, Callable[..., Any]], dict[str, Any]
]:
    """The operator, function and constant tables of the NumPy engine."""
    np = extras.numpy()

    def power(base: Any, exponent: Any) -> Any:
        # NumPy refuses to raise an integer to a negative integer power, and
        # makes the result's dtype depend on which one it got if it is allowed
        # to. ROOT computes in floating point throughout, and so does this: an
        # integer or boolean base is promoted (multiplying by the weakly-typed
        # Python 1.0 leaves float32 and complex bases alone), so that
        # `n ** -1` is a fraction, and the result's dtype never depends on the
        # values that happen to be in the data.
        dtype = getattr(base, "dtype", None)
        if dtype is None or dtype.kind not in "fc":
            base = np.multiply(base, 1.0)
        return np.power(base, exponent)

    def reduction(name: str) -> Callable[[Any], Any]:
        reduce = getattr(np, name)
        # What ROOT's Min$ and Max$ give for an entry with no elements, rather
        # than None or an error.
        empty = 0 if name in {"min", "max"} else None

        def apply(array: Any) -> Any:
            if (ak := _awkward(array)) is not None:
                result = getattr(ak, name)(array, axis=-1)
                if empty is None:
                    return result
                # A 1-D array reduces to a scalar, or to None if it is empty,
                # neither of which fill_none accepts.
                if isinstance(result, ak.Array):
                    return ak.fill_none(result, empty)
                return empty if result is None else result
            shape = np.shape(array)
            if empty is not None and shape and shape[-1] == 0:
                return np.zeros(shape[:-1], dtype=getattr(array, "dtype", None))
            return reduce(array, axis=-1)

        return apply

    def length(array: Any) -> Any:
        if (ak := _awkward(array)) is not None:
            return ak.num(array, axis=-1)
        shape = np.shape(array)
        if not shape:
            msg = "length() needs an array, not a scalar."
            raise ValueError(msg)
        return np.full(shape[:-1], shape[-1])

    def complex_(real: Any, imag: Any) -> Any:
        return np.add(real, np.multiply(imag, 1j))

    operators: dict[str, Callable[..., Any]] = {
        "pos": np.positive,
        "neg": np.negative,
        # Logical, not bitwise, whichever language the expression came from.
        # ROOT's operators are logical, and NumExpr's bitwise ones are meant
        # for comparisons and other booleans, where the two agree. On
        # integers they differ -- NumExpr reads `~5` as -6 -- and the NumExpr
        # engine, which runs NumExpr's own operators, does too.
        "inv": np.logical_not,
        "and": np.logical_and,
        "or": np.logical_or,
        "xor": np.logical_xor,
        "add": np.add,
        "sub": np.subtract,
        "mul": np.multiply,
        "div": np.true_divide,
        "mod": np.remainder,
        "pow": power,
        "lt": np.less,
        "gt": np.greater,
        "lte": np.less_equal,
        "gte": np.greater_equal,
        "eq": np.equal,
        "neq": np.not_equal,
    }
    functions: dict[str, Callable[..., Any]] = {
        name: getattr(np, numpy_name) for name, numpy_name in PYTHON_FUNCTIONS.items()
    }
    functions |= {
        "pow": power,
        "log2": np.log2,
        "complex": complex_,
        "length": length,
        **{name: reduction(name) for name in REDUCTIONS},
    }
    constants: dict[str, Any] = {
        **NUMEXPR_CONSTANTS,
        "inf": math.inf,
        "neginf": -math.inf,
        "nan": math.nan,
    }
    return operators, functions, constants


def _index(array: Any, *indices: int) -> Any:
    """Select the same position within every entry, ROOT's ``arr[i]``.

    An entry too short to have that position has no value there, as in ROOT; in
    an awkward array that is a missing value. NumPy has no way to express one,
    but nor can a rectangular array have a short entry, so it simply raises
    IndexError if the position is past the end.
    """
    if (ak := _awkward(array)) is not None:
        for axis, index in enumerate(indices, start=1):
            array = ak.pad_none(array, index + 1, axis=axis)
    return array[(slice(None), *indices)]


def _as_array(value: Any) -> Any:
    """`value` as something NumPy's functions will treat as an array.

    Arrays of any library NumPy dispatches to -- NumPy's own, awkward, pandas
    -- are passed through untouched. Anything else, a list in particular, is
    converted, since `[1, 2] + [3]` would otherwise concatenate.
    """
    np = extras.numpy()
    if isinstance(value, np.generic) or not hasattr(value, "__array_ufunc__"):
        return np.asarray(value)
    return value


def _evaluate_numpy(ast: "AST", variables: Any) -> Any:
    operators, functions, constants = _numpy_tables()

    def evaluator(values: Mapping[str, Any]) -> _Evaluator:
        return _Evaluator(
            name="the NumPy engine",
            operators=operators,
            functions=functions,
            constants=constants,
            index=_index,
            values=values,
        )

    # Every node is checked before any array work starts, so an expression the
    # engine cannot handle fails at once rather than after computing whatever
    # came before the unsupported part. The walk is in the order `fold`
    # expands, so the error reported is the one evaluating would have hit.
    unchecked = evaluator(dict.fromkeys(ast.variables))
    for node in ast._walk():
        node._evaluator(unchecked)

    values = {name: _as_array(value) for name, value in _bind(ast, variables).items()}
    ready = evaluator(values)
    # Division by zero and invalid operations give inf and nan without a
    # warning, as they do in NumExpr (ROOT gives 0 for `/ 0`). NumPy computes
    # both branches of `where` eagerly, so otherwise a guarded
    # `where(x > 0, 1 / x, 0)` warns about the very values it guards against.
    # Overflow and underflow keep whatever the caller has set.
    with extras.numpy().errstate(divide="ignore", invalid="ignore"):
        result = fold(ast, lambda node: (node._children(), node._evaluator(ready)))
    if isinstance(result, tuple):
        return tuple(_as_array(output) for output in result)
    return _as_array(result)


# --- The NumExpr engine ---


def _evaluate_numexpr(ast: "AST", variables: Any) -> Any:
    ne = extras.numexpr()
    np = extras.numpy()
    # Every variable is written under a generated name rather than its own.
    # Its own would do for most, but a dotted one has to be renamed, and the
    # encoding `to_numexpr` uses could collide with another variable that
    # really is called `branch_2e_leaf`; a name like `where` would be read as
    # NumExpr's function. No NumExpr function starts with an underscore.
    placeholders = {name: f"_{index}" for index, name in enumerate(ast.variables)}
    source = ast._to_numexpr_with_names(placeholders)
    values = _bind(ast, variables)
    reduces = any(getattr(node, "function", None) in REDUCTIONS for node in ast._walk())
    if reduces:
        for name, value in values.items():
            # np.ndim would try, and fail, to make a jagged awkward array
            # rectangular; awkward knows its own depth.
            ndim = value.ndim if _awkward(value) is not None else np.ndim(value)
            if ndim > 1:
                msg = (
                    f"The NumExpr engine cannot reduce '{name}', which has more "
                    f"than one dimension: NumExpr would reduce the whole array "
                    f"instead of each entry. Use engine='numpy'."
                )
                raise ValueError(msg)
    local_dict = {placeholders[name]: value for name, value in values.items()}
    # NumExpr itself only reads arrays NumPy can make rectangular, so awkward
    # input goes through awkward's wrapper around it, which runs NumExpr on the
    # flat contents and broadcasts per entry, as the NumPy engine does. That
    # wrapper cannot reduce, but nor does it need to: a reduction is only
    # allowed above when every input is one-dimensional, and then plain NumExpr
    # reads the awkward arrays as NumPy ones.
    evaluate = ne.evaluate
    if not reduces:
        for value in values.values():
            if (ak := _awkward(value)) is not None:
                evaluate = ak.numexpr.evaluate
                break
    # An empty global_dict stops NumExpr from looking for anything in the
    # caller's frame; every name it needs is in local_dict.
    return evaluate(source, local_dict=local_dict, global_dict={})
