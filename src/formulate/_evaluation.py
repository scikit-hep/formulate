# Licensed under a 3-clause BSD style license, see LICENSE.

"""The engines behind :func:`formulate.evaluate`.

``"python"`` walks the AST itself, dispatching through Python's :mod:`operator`
module and NumPy ufuncs with native Python/NumPy typing; the tables it does
that with are built here, the first time they are needed, so that importing
formulate never imports NumPy. ``"numexpr"`` renders the expression as
:meth:`~formulate.AST.AST.to_numexpr` does, with each variable under a
generated name, and hands the string to NumExpr, or, for a reduction, only its
argument: the ``"python"`` engine's own reduction then reduces what NumExpr
computed.

Both read data the same way: the first axis of an array is the entries, and a
reduction such as ``sum`` works along every other axis, so it totals each entry
of a 2-D, jagged or more deeply nested array, as ROOT's ``Sum$`` does, and a
1-D array, which has no other axis, as a whole, as NumExpr's ``sum`` does.
"""

import functools
import math
import operator
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import ModuleType
from typing import TYPE_CHECKING, Any, Literal

from . import _special, extras
from ._traversal import fold
from .identifiers import FUNCTION_ALIASES, NUMEXPR_CONSTANTS, PYTHON_FUNCTIONS

if TYPE_CHECKING:  # pragma: no cover
    from .AST import AST, Matrix

ENGINES = ("python", "numexpr")
"""The values `engine` accepts."""

REDUCTIONS = frozenset({"sum", "prod", "min", "max"})
"""Functions that reduce each entry of an array to one value."""

_XOR_HINT = (
    "'^' is XOR in Python and NumExpr syntax, which is only defined for "
    "integers and booleans; use '**' for powers, or pass syntax='root', "
    "where '^' is a power."
)

# Non-underscore attributes that expose Python frame/code/globals internals
# (matching Jinja's sandbox denylist). Any attribute starting with "_" is also
# refused by `_getattr`.
_UNSAFE_ATTRIBUTES = frozenset(
    {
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
    }
)


def _normalize_user_functions(
    functions: Mapping[str, Callable[..., Any]] | None,
) -> dict[str, Callable[..., Any]]:
    """Map user function names and any built-in spellings to canonical names.

    A key can be any spelling Python syntax reads as a built-in, such as the
    alias ``atan2`` or ``minimum``, which is ``TMath::Min``. An explicit
    canonical key in `functions` takes precedence over another spelling (for
    example ``{"atan2": f, "arctan2": g}`` keeps ``g`` for ``arctan2``).
    """
    if not functions:
        return {}
    # Imported here because toast imports the AST module, which imports this.
    from .toast import _PYTHON_BARE_FUNC_NAMES  # noqa: PLC0415

    resolved = dict(functions)
    for name, fn in functions.items():
        canonical = _PYTHON_BARE_FUNC_NAMES.get(name, FUNCTION_ALIASES.get(name))
        if canonical is not None and canonical not in resolved:
            resolved[canonical] = fn
    return resolved


def _getattr(attr: str, obj: Any) -> Any:
    """Read `attr` from `obj`, refusing private, unsafe, and callable attributes."""
    if attr.startswith("_") or attr in _UNSAFE_ATTRIBUTES:
        msg = f"Access to attribute {attr!r} is not allowed."
        raise AttributeError(msg)
    value = getattr(obj, attr)
    if callable(value):
        msg = f"Access to callable attribute {attr!r} is not allowed."
        raise AttributeError(msg)  # noqa: TRY004
    return value


def _subscript(value: Any, *indices: Any) -> Any:
    """Evaluate a Python subscript ``value[i]`` or ``value[i, j, ...]``."""
    key = indices[0] if len(indices) == 1 else indices
    return operator.getitem(value, key)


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
    to_float: Callable[[Any], Any]
    getattr: Callable[[str, Any], Any]
    subscript: Callable[..., Any]
    values: Mapping[str, Any]
    user_functions: Mapping[str, Callable[..., Any]] = field(default_factory=dict)


def evaluate(
    ast: "AST",
    variables: Any,
    engine: Literal["python", "numexpr"],
    *,
    functions: Mapping[str, Callable[..., Any]] | None = None,
) -> Any:
    """Evaluate `ast` with `engine`, reading its variables from `variables`."""
    if engine == "python":
        return _evaluate_python(ast, variables, functions=functions)
    if engine == "numexpr":
        return _evaluate_numexpr(ast, variables, functions=functions)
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
        # A pandas Series indexed by name reads a row label, not a field, so
        # one is never looked inside.
        if not (hasattr(value, "iloc") and getattr(value, "ndim", 0) == 1):
            pending.append((value, stop, len(parts)))
    return _NOT_FOUND


def _bind(
    ast: "AST",
    variables: Any,
    *,
    functions: Mapping[str, Callable[..., Any]] | None = None,
    builtin_values: Mapping[str, Callable[..., Any]] | None = None,
) -> dict[str, Any]:
    """Look up every variable `ast` reads, reporting all missing ones at once.

    Resolution order for bare names: `variables`, then user `functions`, then
    built-in functions as values (in the Python engine).
    """
    values: dict[str, Any] = {}
    missing: list[str] = []
    for name in ast.variables:
        value = _NOT_FOUND if variables is None else _lookup(variables, name)
        if value is _NOT_FOUND and functions is not None and name in functions:
            value = functions[name]
        if value is _NOT_FOUND and builtin_values is not None:
            value = builtin_values.get(name, _NOT_FOUND)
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


def _resolve_constants(
    ast: "AST",
    variables: Any,
    *,
    functions: Mapping[str, Callable[..., Any]] | None = None,
    check_shadowable: bool = True,
) -> dict[str, Any]:
    """Handle bare constants that share a name with `variables` or `functions`.

    For shadowable bare constants (parsed from Python syntax), a matching key
    in `variables` (or `functions`) shadows the constant and is returned in the
    mapping. For non-shadowable bare constants (ROOT and NumExpr syntax, or
    Python's ``True``/``False``), a matching key in `variables` raises
    ``ValueError`` rather than silently ignoring the variable.
    """
    # Imported here because the AST module imports this one.
    from .AST import Symbol  # noqa: PLC0415

    shadowed: dict[str, Any] = {}
    seen: set[str] = set()
    for node in ast.walk():
        if (
            not isinstance(node, Symbol)
            or node.bare_name is None
            or node.bare_name in seen
        ):
            continue
        seen.add(node.bare_name)
        if node.shadowable:
            if not check_shadowable:
                continue
            if variables is not None and _has_key(variables, node.bare_name):
                shadowed[node.bare_name] = _lookup(variables, node.bare_name)
            elif functions is not None and node.bare_name in functions:
                shadowed[node.bare_name] = functions[node.bare_name]
        elif variables is not None and _has_key(variables, node.bare_name):
            msg = (
                f"{node.bare_name!r} is read as the constant {node.name!r}, so "
                f"the value given for it in 'variables' cannot be used. Rename "
                f"that variable."
            )
            raise ValueError(msg)
    return shadowed


def _has_key(variables: Any, name: str) -> bool:
    """Whether `variables` has a value for `name`, without reading it.

    Asked of the container rather than found by indexing it, where it can be,
    so that a lazily loaded array is not loaded just to be checked: the field
    names of an awkward record array or a NumPy structured array, and ``in``
    for anything else that supports it (a ``dict``, or a pandas
    ``DataFrame``, which tests its columns). Anything else is indexed, as
    `_bind` does; a miss is KeyError from a mapping, the IndexError subclass
    an awkward record array raises or the ValueError of a structured array,
    and a container that cannot be indexed by name has nothing to hide.
    """
    if (ak := _awkward(variables)) is not None:
        return name in ak.fields(variables)
    if isinstance(variables, extras.numpy().ndarray):
        return name in (variables.dtype.names or ())
    if hasattr(type(variables), "__contains__"):
        return name in variables
    try:
        variables[name]
    except (LookupError, ValueError, TypeError):
        return False
    return True


def _check_dtypes(values: Mapping[str, Any]) -> None:
    """Refuse NumPy arrays of Python objects in the NumExpr engine.

    That is how uproot's ``library="np"`` returns a jagged branch: one array
    per entry, inside an array of objects. NumExpr cannot compute on object
    arrays.
    """
    for name, value in values.items():
        if _is_object_array(value):
            msg = (
                f"{name!r} is a NumPy array of Python objects, which is how "
                f"uproot returns a jagged branch with library='np'. Its entries "
                f"would not be treated as arrays. Use an awkward array instead: "
                f"read it with library='ak', or convert it with ak.Array."
            )
            raise TypeError(msg)


def _is_object_array(value: Any) -> bool:
    """Whether `value` holds Python objects, as a jagged ``library="np"`` does."""
    return bool(getattr(getattr(value, "dtype", None), "kind", None) == "O")


def _refuse_object_array(array: Any, what: str) -> None:
    """Refuse to compute `what` within each entry of an array of objects.

    Each element of such an array is a whole entry, but NumPy sees one value
    per element, so a reduction would combine the entries instead of each
    entry's values, and an index would pick an entry instead of a value
    within each. The elementwise operators are right on it, and still work.
    """
    if _is_object_array(array):
        msg = (
            f"Cannot compute {what} within each entry of a NumPy array of "
            f"Python objects, which is how uproot returns a jagged branch with "
            f"library='np': NumPy would treat each entry as a single value. "
            f"Use an awkward array instead: read it with library='ak', or "
            f"convert it with ak.Array."
        )
        raise TypeError(msg)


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


# --- The Python engine ---


@functools.cache
def _python_tables() -> tuple[
    dict[str, Callable[..., Any]],
    dict[str, Callable[..., Any]],
    dict[str, Any],
]:
    """The operator, function and constant tables of the Python engine."""
    np = extras.numpy()

    def per_entry(array: Any, what: str) -> Any:
        # ROOT reduces everything in an entry, so `Sum$` of a vector<vector>
        # or of a fixed-size `x[2][3]` branch totals all of its values. Every
        # axis after the first is flattened into one, and the reduction is
        # along that. A 1-D array is left alone, and reduced as a whole.
        # A pandas Series is reduced as the NumPy array of its values: its
        # own reductions take over NumPy's and have no axis -1, and a
        # reduction keeps no index anyway.
        if hasattr(array, "iloc"):
            array = array.to_numpy()
        _refuse_object_array(array, what)
        if (ak := _awkward(array)) is not None:
            while array.ndim > 2:
                array = ak.flatten(array, axis=2)
            return array
        shape = np.shape(array)
        if len(shape) > 2:
            return np.reshape(array, (shape[0], math.prod(shape[1:])))
        return array

    def reduction(name: str) -> Callable[[Any], Any]:
        # min and max skip NaN, as awkward's do, so that the result does not
        # depend on whether the data is jagged; NaN only for an entry of
        # nothing else, the one value it has.
        reduce = {"min": np.fmin.reduce, "max": np.fmax.reduce}.get(
            name, getattr(np, name)
        )
        # What ROOT's Min$ and Max$ give for an entry with no elements, rather
        # than None or an error. Sum$ and the product have an identity of
        # their own, and NumPy and awkward both already give it.
        fills_empty = name in {"min", "max"}

        def apply(array: Any) -> Any:
            array = per_entry(array, name)
            if (ak := _awkward(array)) is not None:
                if not fills_empty:
                    return getattr(ak, name)(array, axis=-1)
                # Without mask_identity, an empty entry gets the reduction's
                # identity, such as inf, instead of None, so the result has an
                # option type only where the input already had one, and a
                # missing entry stays missing. ak.count, which skips missing
                # values, finds the entries with nothing to reduce: those are
                # replaced with a 0 of the input's own dtype, since a Python 0
                # would widen float32 to float64.
                dtype = _awkward_dtype(array)
                number = np.float64 if dtype is None else dtype.type
                empty = ak.count(array, axis=-1) == 0
                # NaN is skipped as np.fmin.reduce skips it, by making it a
                # missing value: awkward skips it in a jagged array but not in
                # a flat one. An entry of nothing but NaN is then NaN.
                all_nan = None
                if dtype is not None and dtype.kind == "f":
                    all_nan = ak.all(np.isnan(array), axis=-1) & ~empty
                    array = ak.nan_to_none(array)
                result = getattr(ak, name)(array, axis=-1, mask_identity=False)
                result = _choose(ak, empty, number(0), result)
                if all_nan is None:
                    return result
                return _choose(ak, all_nan, number(math.nan), result)
            shape = np.shape(array)
            if fills_empty and shape and shape[-1] == 0:
                return np.zeros(shape[:-1], dtype=getattr(array, "dtype", None))
            return reduce(array, axis=-1)

        return apply

    def length(array: Any) -> Any:
        array = per_entry(array, "length")
        if (ak := _awkward(array)) is not None:
            return ak.num(array, axis=-1)
        shape = np.shape(array)
        if not shape:
            msg = "length() needs an array, not a scalar."
            raise ValueError(msg)
        return np.full(shape[:-1], shape[-1])

    def complex_(real: Any, imag: Any) -> Any:
        return real + imag * 1j

    def xor(left: Any, right: Any) -> Any:
        # Bitwise, like the `&`, `|` and `~` it comes with: it is only ever
        # NumExpr's `^`, which is XOR on integers and on booleans, where it is
        # also logical. NumPy refuses it on floats, and the likeliest reason
        # for a float is that `^` was meant as ROOT's power.
        try:
            return operator.xor(left, right)
        except TypeError as err:
            raise TypeError(_XOR_HINT) from err

    operators: dict[str, Callable[..., Any]] = {
        "pos": operator.pos,
        "neg": operator.neg,
        # Logical and bitwise operators are distinct nodes, and each is the
        # operation it is in the language it came from: ROOT's `&&`, `||` and
        # `!` are logical, and NumExpr's `&`, `|`, `~` and `^` are bitwise,
        # so `(flags & 4) != 0` tests a bit. On booleans the two families
        # agree. The NumExpr engine runs NumExpr's own operators, which has
        # no logical ones, so there ROOT's are bitwise too.
        "inv": np.logical_not,
        "and": np.logical_and,
        "or": np.logical_or,
        "xor": xor,
        "bitnot": operator.invert,
        "bitand": operator.and_,
        "bitor": operator.or_,
        "add": operator.add,
        "sub": operator.sub,
        "mul": operator.mul,
        "div": operator.truediv,
        "floordiv": operator.floordiv,
        "mod": operator.mod,
        "lshift": operator.lshift,
        "rshift": operator.rshift,
        "pow": operator.pow,
        "lt": operator.lt,
        "gt": operator.gt,
        "lte": operator.le,
        "gte": operator.ge,
        "eq": operator.eq,
        "neq": operator.ne,
    }
    functions: dict[str, Callable[..., Any]] = {
        name: getattr(np, numpy_name) for name, numpy_name in PYTHON_FUNCTIONS.items()
    }
    functions |= {
        "pow": operator.pow,
        "complex": complex_,
        "erf": _special.erf,
        "erfc": _special.erfc,
        "factorial": _special.factorial,
        "gamma": _special.gamma,
        "lngamma": _special.lgamma,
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


@functools.cache
def _python_builtin_values() -> dict[str, Callable[..., Any]]:
    """Built-in functions usable as first-class values (e.g. ``apply(sqrt, x)``).

    Each spelling is the very function that name runs when it is called, so
    ``apply(sum, x)`` reduces every entry as ``sum(x)`` does, rather than
    being NumPy's ``np.sum`` of the whole array.
    """
    # Imported here because toast imports the AST module, which imports this.
    from .toast import (  # noqa: PLC0415
        _NUMPY_FUNC_NAMES,
        _NUMPY_UNARY_OP_FUNCS,
        _PYTHON_BARE_FUNC_NAMES,
        _PYTHON_BINARY_OP_FUNCS,
        _PYTHON_UNARY_OP_FUNCS,
    )

    operators, functions, _ = _python_tables()

    def values(
        names: Mapping[str, str], unary_ops: Mapping[str, str]
    ) -> dict[str, Callable[..., Any]]:
        return {
            **{name: functions[canonical] for name, canonical in names.items()},
            **{name: operators[op] for name, op in unary_ops.items()},
            **{name: operators[op] for name, op in _PYTHON_BINARY_OP_FUNCS.items()},
        }

    numpy_values = values(_NUMPY_FUNC_NAMES, _NUMPY_UNARY_OP_FUNCS)
    return {
        **values(_PYTHON_BARE_FUNC_NAMES, _PYTHON_UNARY_OP_FUNCS),
        **{
            f"{prefix}{name}": fn
            for prefix in ("np.", "numpy.")
            for name, fn in numpy_values.items()
        },
    }


def _to_float(value: Any) -> Any:
    """`value` with integers and booleans as floats, as ROOT reads them.

    See `AST.ToFloat`. Integers become ``float64``, which holds every
    ``int32`` and ``uint32`` exactly. Booleans become ``float32``, which holds
    0 and 1 exactly and, unlike ``float64``, does not widen the ``float32``
    branch a cut is so often multiplied with. Floats, and anything without a
    numeric type, such as an awkward record or a NumPy array of objects, are
    returned as they are. The container is kept: an awkward array stays one,
    and a pandas Series keeps its index.
    """
    np = extras.numpy()
    if (ak := _awkward(value)) is not None:
        kind = getattr(_awkward_dtype(value), "kind", None)
        if kind is None or kind not in "biu":
            return value
        return ak.values_astype(value, _FLOAT_FOR[kind], including_unknown=True)
    kind = getattr(getattr(value, "dtype", None), "kind", None)
    if kind is not None:
        return value.astype(_FLOAT_FOR[kind]) if kind in "biu" else value
    if isinstance(value, bool):
        return np.float32(value)
    if isinstance(value, int):
        return np.float64(value)
    return value


# The float `_to_float` makes of each kind of NumPy number it converts.
_FLOAT_FOR = {"b": "float32", "i": "float64", "u": "float64"}


def _choose(ak: ModuleType, condition: Any, value: Any, otherwise: Any) -> Any:
    """`value` where `condition` holds, else `otherwise`, per entry.

    A reduction of a 1-D awkward array is a single NumPy value rather than an
    array, which ak.where does not accept.
    """
    if isinstance(condition, ak.Array):
        return ak.where(condition, value, otherwise)
    return value if condition else otherwise


def _awkward_dtype(array: Any) -> Any:
    """The NumPy dtype of the numbers in an awkward array, or None.

    Read from the array's form, the innermost of its nested list and option
    types, so no data is touched. None means there is no single dtype: the
    array holds records, or only missing values.
    """
    primitive = getattr(_innermost_form(array), "primitive", None)
    return None if primitive is None else extras.numpy().dtype(primitive)


def _innermost_form(array: Any) -> Any:
    """The form of what an awkward array's lists and options hold."""
    form = array.layout.form
    while hasattr(form, "content"):
        form = form.content
    return form


def _index(node: "Matrix", array: Any, *indices: int) -> Any:
    """Select the same position within every entry, ROOT's ``arr[i]``.

    An entry too short to have that position has no value there, as in ROOT; in
    an awkward array that is a missing value. NumPy has no way to express one,
    but nor can a rectangular array have a short entry, so it simply raises
    IndexError if the position is past the end. `node` is the indexing, for
    the error raised when `array` has no axis left to index.
    """
    if _is_object_array(array):
        _refuse_object_array(array, node.to_root())
    ak = _awkward(array)
    # The first axis is the entries, so every index needs one more. Without
    # this, NumPy reports too many indices for one more than were written, and
    # awkward an axis past the array's depth.
    ndim = array.ndim if ak is not None else extras.numpy().ndim(array)
    # Awkward has no single depth for a union of entries of different depths,
    # such as `[[1, 2], 3]`, and reports -1.
    if ndim < 0:
        msg = (
            f"Cannot compute {node.to_root()}, since the entries of "
            f"{node.var.to_root()} have different depths, so an index cannot "
            f"pick the same position within every entry."
        )
        raise IndexError(msg)
    if ndim <= len(indices):
        written = node.to_root()
        msg = (
            f"Cannot compute {written}, since {node.var.to_root()} has {ndim} "
            f"dimension{'' if ndim == 1 else 's'}. The first axis of an array "
            f"is the entries, and an index picks a position within every "
            f"entry, so {written} needs at least {len(indices) + 1}, such as "
            f"a 2-D or jagged array for one index."
        )
        raise IndexError(msg)
    if ak is not None:
        for axis, index in enumerate(indices, start=1):
            array = ak.pad_none(array, index + 1, axis=axis)
    return array[(slice(None), *indices)]


def _as_array(value: Any) -> Any:
    """`value` as a NumPy or awkward array, for the NumExpr engine's reductions."""
    np = extras.numpy()
    if isinstance(value, np.ndarray) or _awkward(value) is not None:
        return value
    return np.asarray(value)


def _passed_to_user_functions(
    ast: "AST", user_functions: Mapping[str, Callable[..., Any]]
) -> set[str]:
    """Names passed bare to a user function, as in ``apply(sqrt, x)``.

    Only a user function can do anything with a function, so these are the
    only names a built-in function stands in for when no value is given:
    anywhere else, a missing ``sqrt`` is a missing variable.
    """
    # Imported here because the AST module imports this one.
    from .AST import Call, Symbol  # noqa: PLC0415

    return {
        argument.name
        for node in ast.walk()
        if isinstance(node, Call) and node._user_function(user_functions) is not None
        for argument in node._children()
        if isinstance(argument, Symbol) and not argument.is_constant
    }


def _evaluate_python(
    ast: "AST",
    variables: Any,
    *,
    functions: Mapping[str, Callable[..., Any]] | None = None,
) -> Any:
    operators, builtin_functions, constants = _python_tables()
    builtin_values = _python_builtin_values()
    user_functions = _normalize_user_functions(functions)

    def evaluator(values: Mapping[str, Any]) -> _Evaluator:
        return _Evaluator(
            name="the Python engine",
            operators=operators,
            functions=builtin_functions,
            constants=constants,
            index=_index,
            to_float=_to_float,
            getattr=_getattr,
            subscript=_subscript,
            values=values,
            user_functions=user_functions,
        )

    # Every node is checked before any array work starts, so an expression the
    # engine cannot handle fails at once rather than after computing whatever
    # came before the unsupported part. The walk is in the order `fold`
    # expands, so the error reported is the one evaluating would have hit.
    unchecked = evaluator(dict.fromkeys(ast.variables))
    for node in ast.walk():
        node._evaluator(unchecked)

    # A list or tuple is data, but Python's operators would concatenate or
    # repeat it rather than compute on its elements. Only a bare variable,
    # which nothing is computed on, is returned exactly as it was given.
    # Imported here because the AST module imports this one.
    from .AST import Symbol  # noqa: PLC0415

    values = _bind(
        ast,
        variables,
        functions=functions,
        builtin_values={
            name: fn
            for name in _passed_to_user_functions(ast, user_functions)
            if (fn := builtin_values.get(name)) is not None
        },
    )
    shadowed = _resolve_constants(ast, variables, functions=functions)
    values.update(shadowed)
    if not isinstance(ast, Symbol):
        np = extras.numpy()
        values = {
            name: np.asarray(value) if isinstance(value, (list, tuple)) else value
            for name, value in values.items()
        }
    ready = evaluator(values)
    return fold(ast, lambda node: (node._children(), node._evaluator(ready)))


# --- The NumExpr engine ---


def _evaluate_numexpr(
    ast: "AST",
    variables: Any,
    *,
    functions: Mapping[str, Callable[..., Any]] | None = None,
) -> Any:
    ne = extras.numexpr()
    # Imported here because the AST module imports this one.
    from .AST import Call, Symbol  # noqa: PLC0415

    if user_functions := _normalize_user_functions(functions):
        shadowed_funcs = dict.fromkeys(
            node.function
            for node in ast.walk()
            if isinstance(node, Call)
            and node._user_function(user_functions) is not None
        )
        if shadowed_funcs:
            names = ", ".join(repr(name) for name in shadowed_funcs)
            msg = (
                f"Custom 'functions' ({names}) are not supported in the "
                f"NumExpr engine. Use engine='python'."
            )
            raise ValueError(msg)

    # Find shadowable bare constants (Python syntax) present in `variables`
    # before rendering, so they get placeholder names just like variables.
    shadowed_names: list[str] = []
    if variables is not None:
        seen_shadow: set[str] = set()
        for node in ast.walk():
            if (
                isinstance(node, Symbol)
                and node.is_constant
                and node.shadowable
                and node.bare_name is not None
                and node.bare_name not in seen_shadow
            ):
                seen_shadow.add(node.bare_name)
                if _has_key(variables, node.bare_name):
                    shadowed_names.append(node.bare_name)

    # Every variable is written under a generated name rather than its own.
    # Its own would do for most, but a dotted one has to be renamed, and the
    # encoding `to_numexpr` uses could collide with another variable that
    # really is called `branch_2e_leaf`; a name like `where` would be read as
    # NumExpr's function. No NumExpr function starts with an underscore.
    all_names = [*ast.variables, *shadowed_names]
    placeholders = {name: f"_{index}" for index, name in enumerate(all_names)}
    source = ast._to_numexpr_with_names(placeholders)
    # NumExpr computes the argument of a reduction, and the Python engine's own
    # reduction reduces it, per entry: NumExpr's reductions would reduce the
    # whole array, and get booleans, int32s and constants wrong. Nothing is
    # computed after the reduction, so it has to be the outermost operation,
    # and every variable is inside it.
    reduction = ast if isinstance(ast, Call) and ast.function in REDUCTIONS else None
    for node in ast.walk():
        if not isinstance(node, Call):
            continue
        node._check_arity()
        if node.function in REDUCTIONS and node is not ast:
            msg = (
                f'The NumExpr engine can only compute "{node.function}" as the '
                f"outermost operation of an expression, since NumExpr reduces "
                f"only as its last step. Use engine='python'."
            )
            raise ValueError(msg)
    if reduction is not None:
        # Rendered whole first, above, so that what cannot be rendered is
        # reported as for any other expression.
        source = reduction.arguments[0]._to_numexpr_with_names(placeholders)
    values = _bind(ast, variables)
    for name in shadowed_names:
        values[name] = _lookup(variables, name)
    _resolve_constants(ast, variables, check_shadowable=False)
    _check_dtypes(values)
    local_dict = {placeholders[name]: value for name, value in values.items()}
    # NumExpr itself only reads arrays NumPy can make rectangular, so awkward
    # input goes through awkward's wrapper around it, which runs NumExpr on the
    # flat contents and broadcasts per entry, as the Python engine does.
    evaluate = ne.evaluate
    for value in values.values():
        if (ak := _awkward(value)) is not None:
            evaluate = ak.numexpr.evaluate
            break
    try:
        # An empty global_dict stops NumExpr from looking for anything in the
        # caller's frame; every name it needs is in local_dict. Casting
        # "same_kind" is NumExpr's own default, which awkward's wrapper
        # replaces with "safe", refusing the uint64 NumExpr reads as int64.
        result = evaluate(
            source, local_dict=local_dict, global_dict={}, casting="same_kind"
        )
    except NotImplementedError as err:
        # NumExpr has no opcode for `^` on floats; see the Python engine's xor.
        if "'xor_" in str(err):
            raise TypeError(_XOR_HINT) from err
        raise
    except SyntaxError as err:
        # NumExpr compiles the source with Python's parser, which limits how
        # deeply parentheses nest, and `to_numexpr` parenthesizes every
        # operation, so a sum of a couple of hundred terms is already "too
        # many nested parentheses". Nothing else in what it renders is invalid.
        msg = (
            f"NumExpr could not compile the expression: {err.msg}. Its output "
            f"is fully parenthesized, so a long chain of operations can exceed "
            f"Python's nesting limit. Use engine='python', which has none."
        )
        raise ValueError(msg) from err
    if evaluate is not ne.evaluate:
        result = _canonical_dtypes(result)
    if reduction is None:
        return result
    _, functions_table, _ = _python_tables()
    with extras.numpy().errstate(divide="ignore", invalid="ignore"):
        return _as_array(functions_table[reduction.function](result))


def _canonical_dtypes(array: Any) -> Any:
    """An awkward array from NumExpr, with NumPy's own int64 for its int64s.

    NumExpr makes its int64 results ``longlong``, the same type as NumPy's
    int64 but a different class wherever that is ``long``, and awkward's
    kernels, which look the class up, then have none for it: ``ak.sum`` raises
    KeyError. Viewing the values as NumPy's own type copies nothing.
    """
    ak = sys.modules["awkward"]
    np = extras.numpy()

    def view(layout: Any, **_kwargs: Any) -> Any:
        if not layout.is_numpy:
            return None
        dtype = np.dtype(layout.dtype.name)
        if layout.dtype.type is dtype.type:
            return None
        return ak.contents.NumpyArray(layout.data.view(dtype))

    return ak.transform(view, array)
