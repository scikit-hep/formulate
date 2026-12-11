# Licensed under a 3-clause BSD style license, see LICENSE.

"""The engines behind :func:`formulate.evaluate`.

``"numpy"`` walks the AST itself, applying a NumPy function at every node; the
tables it does that with are built here, the first time they are needed, so
that importing formulate never imports NumPy. ``"numexpr"`` renders the
expression as :meth:`~formulate.AST.AST.to_numexpr` does, with each variable
under a generated name, and hands the string to NumExpr, or, for a reduction,
only its argument: the ``"numpy"`` engine's own reduction then reduces what
NumExpr computed.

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
from dataclasses import dataclass
from types import ModuleType
from typing import TYPE_CHECKING, Any, Literal

from . import extras
from ._traversal import fold
from .identifiers import NUMEXPR_CONSTANTS, PYTHON_FUNCTIONS

if TYPE_CHECKING:  # pragma: no cover
    from .AST import AST, Matrix

ENGINES = ("numpy", "numexpr")
"""The values `engine` accepts."""

REDUCTIONS = frozenset({"sum", "prod", "min", "max"})
"""Functions that reduce each entry of an array to one value."""

FLOATING = frozenset(
    {
        "abs",
        "arccos",
        "arccosh",
        "arcsin",
        "arcsinh",
        "arctan",
        "arctan2",
        "arctanh",
        "ceil",
        "cos",
        "cosh",
        "exp",
        "expm1",
        "floor",
        "log",
        "log10",
        "log1p",
        "log2",
        "sin",
        "sinh",
        "sqrt",
        "tan",
        "tanh",
    }
)
"""Functions NumExpr computes only in floating point.

It converts an integer argument to float64 first, so ``abs(n)`` and
``floor(n)`` are float64 too; the NumPy engine does the same, rather than let
NumPy pick float16 for an 8-bit integer and float32 for a 16-bit one. NumExpr
converts a boolean to float32, which the NumPy engine does not copy: there it
is float64 as well.
"""

# NumExpr computes in bool, int32, int64, float32, float64 and complex128
# only, and converts every input to one of them before it starts. The NumPy
# engine converts its inputs the same way, so that both engines compute in
# the same types and agree on the result's dtype: otherwise NumPy keeps a
# uint32 unsigned, so that `nJet - 1` wraps around to 4294967295 for an event
# with no jets, and lets 8-bit integers overflow at 256. uint64 becomes int64,
# as in NumExpr, which wraps around above 2**63 rather than below 0.
_WIDENED = {
    "int8": "int32",
    "int16": "int32",
    "uint8": "int32",
    "uint16": "int32",
    "uint32": "int64",
    "uint64": "int64",
    "float16": "float32",
    "complex64": "complex128",
}

_XOR_HINT = (
    "'^' is XOR in NumExpr syntax, which is only defined for integers and "
    "booleans; use '**' for powers, or pass syntax='root', where '^' is a power."
)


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
    literal: Callable[[int | float], Any]
    index: Callable[..., Any]
    values: Mapping[str, Any]


def evaluate(ast: "AST", variables: Any, engine: Literal["numpy", "numexpr"]) -> Any:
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
        # A pandas Series indexed by name reads a row label, not a field, so
        # one is never looked inside.
        if not (hasattr(value, "iloc") and getattr(value, "ndim", 0) == 1):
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


def _check_constants(ast: "AST", variables: Any) -> None:
    """Refuse a value in `variables` that a constant in `ast` would hide.

    The expression reads a bare name such as ``tau`` as the constant, so an
    array supplied under that name could never be used, and the result would
    silently be computed with the constant instead. Only a constant written as
    a bare name is a candidate: ``TMath::TwoPi()`` is also ``tau``, but could
    never have meant a variable, and data with an unrelated ``tau`` branch is
    common.
    """
    if variables is None:
        return
    # Imported here because the AST module imports this one.
    from .AST import Symbol  # noqa: PLC0415

    for node in ast._walk():
        if not isinstance(node, Symbol) or node.bare_name is None:
            continue
        if _has_key(variables, node.bare_name):
            msg = (
                f"{node.bare_name!r} is read as the constant {node.name!r}, so "
                f"the value given for it in 'variables' cannot be used. Rename "
                f"that variable."
            )
            raise ValueError(msg)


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
    """Refuse NumPy arrays of Python objects.

    That is how uproot's ``library="np"`` returns a jagged branch: one array
    per entry, inside an array of objects. NumPy would treat the inner arrays
    as single values, so ``Sum$`` would add the entries together rather than
    total each one, without any error.
    """
    for name, value in values.items():
        dtype = getattr(value, "dtype", None)
        if getattr(dtype, "kind", None) == "O":
            msg = (
                f"{name!r} is a NumPy array of Python objects, which is how "
                f"uproot returns a jagged branch with library='np'. Its entries "
                f"would not be treated as arrays. Use an awkward array instead: "
                f"read it with library='ak', or convert it with ak.Array."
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
        # values that happen to be in the data. A floating-point exponent
        # already makes the result floating point, and promoting the base
        # would only widen it, as `numeric` avoids for booleans: `b ** f` is
        # float32 for a float32 `f`, as in NumExpr.
        if {_kind(base), _kind(exponent)}.isdisjoint({"f", "c"}):
            base = np.multiply(base, 1.0)
        return np.power(base, exponent)

    def per_entry(array: Any) -> Any:
        # ROOT reduces everything in an entry, so `Sum$` of a vector<vector>
        # or of a fixed-size `x[2][3]` branch totals all of its values. Every
        # axis after the first is flattened into one, and the reduction is
        # along that. A 1-D array is left alone, and reduced as a whole.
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
            array = per_entry(_typed(array))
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
        array = per_entry(array)
        if (ak := _awkward(array)) is not None:
            return ak.num(array, axis=-1)
        shape = np.shape(array)
        if not shape:
            msg = "length() needs an array, not a scalar."
            raise ValueError(msg)
        return np.full(shape[:-1], shape[-1])

    def complex_(real: Any, imag: Any) -> Any:
        # complex128, as in NumExpr, rather than the complex64 a weakly-typed
        # 1j would make of float32 parts.
        return np.add(real, np.multiply(imag, np.complex128(1j)))

    def numeric(operation: Callable[..., Any]) -> Callable[..., Any]:
        # ROOT computes with booleans as the numbers 0 and 1, so the number of
        # cuts passed is `(a > 1) + (b > 1)`. NumPy's arithmetic on booleans is
        # logical instead (True + True is True), or refuses outright, as with
        # `-` and unary `+`, so boolean operands are made integers first:
        # int32, NumExpr's smallest integer, which is what it makes of a
        # boolean in `b * 2`. Next to a float or complex operand NumPy already
        # counts a boolean as 0 or 1, and casting it would only widen the
        # result: `(pt > 20) * pt` stays float32, as in NumExpr.
        def apply(*operands: Any) -> Any:
            kinds = [_kind(operand) for operand in operands]
            if "b" not in kinds or not {"f", "c"}.isdisjoint(kinds):
                return operation(*operands)
            return operation(
                *(
                    _astype(operand, np.int32) if kind == "b" else operand
                    for operand, kind in zip(operands, kinds, strict=True)
                )
            )

        return apply

    def floating(function: Callable[..., Any]) -> Callable[..., Any]:
        # See FLOATING. An integer literal next to an array is left as it is:
        # it takes the type of what it is combined with, so `arctan2(x, 2)`
        # stays float32, as in NumExpr.
        def apply(*operands: Any) -> Any:
            only_literals = all(type(operand) is int for operand in operands)
            return function(
                *(
                    _astype(operand, np.float64)
                    if _kind(operand) in {"b", "i", "u"}
                    and (only_literals or type(operand) is not int)
                    else operand
                    for operand in operands
                )
            )

        return apply

    def sized(operation: Callable[..., Any]) -> Callable[..., Any]:
        # An integer literal that does not fit in an int32 is an int64 in
        # NumExpr. Left a Python int, NumPy would refuse to combine it with an
        # int32 array (`n + 3000000000` raises OverflowError), so it is given
        # that type once it meets one. A smaller one keeps no type, and takes
        # the array's, as NumExpr has no integer type narrower than int32.
        def apply(*operands: Any) -> Any:
            return operation(
                *(
                    np.int64(operand)
                    if type(operand) is int and not -(2**31) <= operand < 2**31
                    else operand
                    for operand in operands
                )
            )

        return apply

    # An operation on integer literals alone is computed exactly, in Python,
    # where it could leave int64's range, as NumExpr folds such constants
    # before typing them: `2147483647 + 1` is then an int64, and
    # `9223372036854775807 + 1` an OverflowError rather than a silent wrap.
    exact = {
        "pos": operator.pos,
        "neg": operator.neg,
        "add": operator.add,
        "sub": operator.sub,
        "mul": operator.mul,
    }

    def untyped_ints(name: str, operation: Callable[..., Any]) -> Callable[..., Any]:
        # An integer literal has no type until it meets an array, as in
        # NumExpr, so an operation on integer literals alone gives a Python
        # int, rather than the int64 NumPy would make of it. It gets
        # NumExpr's type at the end (see _typed): `-3` and `1 + 2` are int32s.
        def apply(*operands: Any) -> Any:
            if not all(type(operand) is int for operand in operands):
                return sized(operation)(*operands)
            if name in exact:
                result = exact[name](*operands)
                if not -(2**63) <= result < 2**63:
                    msg = f"The integer {result} does not fit in an int64."
                    raise OverflowError(msg)
                return result
            result = operation(*operands)
            return int(result) if isinstance(result, np.integer) else result

        return apply

    def where(condition: Any, x: Any, y: Any) -> Any:
        # An integer literal takes the type of the other branch, as it does
        # in arithmetic, unless that is a literal or a boolean too: then there
        # is no type to take, and it gets NumExpr's rather than NumPy's int64,
        # so the usual `where(a > 1, 1, 0)` is an int32 in either engine.
        if all(type(value) is int or _kind(value) == "b" for value in (x, y)):
            x, y = _typed(x), _typed(y)
        return np.where(condition, x, y)

    def xor(left: Any, right: Any) -> Any:
        # Bitwise, like the `&`, `|` and `~` it comes with: it is only ever
        # NumExpr's `^`, which is XOR on integers and on booleans, where it is
        # also logical. NumPy refuses it on floats, and the likeliest reason
        # for a float is that `^` was meant as ROOT's power.
        try:
            return np.bitwise_xor(left, right)
        except TypeError as err:
            raise TypeError(_XOR_HINT) from err

    operators: dict[str, Callable[..., Any]] = {
        "pos": numeric(np.positive),
        "neg": numeric(np.negative),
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
        "bitnot": np.invert,
        "bitand": np.bitwise_and,
        "bitor": np.bitwise_or,
        "add": numeric(np.add),
        "sub": numeric(np.subtract),
        "mul": numeric(np.multiply),
        "div": numeric(np.true_divide),
        "mod": numeric(np.remainder),
        # power() already promotes a boolean base to floating point, and
        # NumPy raises anything to a boolean exponent as to 0 or 1.
        "pow": power,
        "lt": np.less,
        "gt": np.greater,
        "lte": np.less_equal,
        "gte": np.greater_equal,
        "eq": np.equal,
        "neq": np.not_equal,
    }
    operators = {name: untyped_ints(name, op) for name, op in operators.items()}
    functions: dict[str, Callable[..., Any]] = {
        name: getattr(np, numpy_name) for name, numpy_name in PYTHON_FUNCTIONS.items()
    }
    functions |= {
        "pow": power,
        "where": where,
        "complex": complex_,
        "length": length,
        **{name: reduction(name) for name in REDUCTIONS},
    }
    functions |= {name: floating(functions[name]) for name in FLOATING}
    functions = {name: sized(function) for name, function in functions.items()}
    constants: dict[str, Any] = {
        **NUMEXPR_CONSTANTS,
        "inf": math.inf,
        "neginf": -math.inf,
        "nan": math.nan,
    }
    # A constant is a float64, as a literal is; see _literal.
    constants = {
        name: np.float64(value) if isinstance(value, float) else value
        for name, value in constants.items()
    }
    return operators, functions, constants


def _choose(ak: ModuleType, condition: Any, value: Any, otherwise: Any) -> Any:
    """`value` where `condition` holds, else `otherwise`, per entry.

    A reduction of a 1-D awkward array is a single NumPy value rather than an
    array, which ak.where does not accept.
    """
    if isinstance(condition, ak.Array):
        return ak.where(condition, value, otherwise)
    return value if condition else otherwise


def _literal(value: float) -> Any:
    """A number written in the expression, typed as NumExpr types it.

    NumExpr reads a literal with a decimal point as a float64: a Python float
    would instead take the type of the array it is combined with, so `x * 0.5`
    would stay float32. An integer is left a Python int, with no type yet, as
    in NumExpr, where it is folded with other literals before it gets one; see
    `sized` and `_typed` for when it does.
    """
    if isinstance(value, float):
        return extras.numpy().float64(value)
    return value


def _typed(value: Any) -> Any:
    """`value`, but an integer that has no type yet given NumExpr's.

    That is an int32, or an int64 if it does not fit in one: what NumExpr
    makes of an integer literal, where NumPy would make it an int64. Anything
    else, a boolean included, is returned as it is.
    """
    if type(value) is not int:
        return value
    np = extras.numpy()
    return np.int32(value) if -(2**31) <= value < 2**31 else np.int64(value)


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


def _kind(value: Any) -> str:
    """The NumPy dtype kind of `value`, an array of either library or a number.

    ``"b"`` for booleans, ``"i"`` and ``"u"`` for integers, ``"f"`` and ``"c"``
    for floating-point and complex numbers, and ``""`` for anything without a
    single numeric type, such as an awkward array of records, which awkward
    itself refuses to compute with.
    """
    is_awkward = _awkward(value) is not None
    dtype = _awkward_dtype(value) if is_awkward else getattr(value, "dtype", None)
    if dtype is not None:
        return str(dtype.kind)
    # A Python number is a literal or a constant, all of which are NumPy
    # scalars by now but the integers and the booleans.
    if isinstance(value, bool):
        return "b"
    if isinstance(value, int):
        return "i"
    return ""


def _astype(value: Any, dtype: Any) -> Any:
    """`value` converted to `dtype`, keeping an awkward array's structure."""
    if (ak := _awkward(value)) is not None:
        # Including an array of unknown type, which has no values to convert.
        return ak.values_astype(value, dtype, including_unknown=True)
    np = extras.numpy()
    if isinstance(value, np.ndarray):
        return value.astype(dtype)
    return np.dtype(dtype).type(value)


def _widen(values: Mapping[str, Any]) -> dict[str, Any]:
    """Convert every input to a type NumExpr computes in; see `_WIDENED`.

    An awkward array whose type is still unknown, as ``ak.Array([])`` is, has
    no values to convert, but becomes float64, which is what NumExpr reads it
    as.
    """
    widened = {}
    for name, value in values.items():
        if (ak := _awkward(value)) is None:
            target = _WIDENED.get(value.dtype.name)
        elif isinstance(_innermost_form(value), ak.forms.EmptyForm):
            target = "float64"
        else:
            dtype = _awkward_dtype(value)
            target = None if dtype is None else _WIDENED.get(dtype.name)
        widened[name] = value if target is None else _astype(value, target)
    return widened


def _index(node: "Matrix", array: Any, *indices: int) -> Any:
    """Select the same position within every entry, ROOT's ``arr[i]``.

    An entry too short to have that position has no value there, as in ROOT; in
    an awkward array that is a missing value. NumPy has no way to express one,
    but nor can a rectangular array have a short entry, so it simply raises
    IndexError if the position is past the end. `node` is the indexing, for
    the error raised when `array` has no axis left to index.
    """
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
    """`value` as something NumPy's functions will treat as an array.

    NumPy and awkward arrays are passed through untouched. Anything else is
    converted to a NumPy array: a list, since `[1, 2] + [3]` would otherwise
    concatenate, and an array of another library NumPy's functions dispatch
    to, such as a pandas Series, whose own rules (an index to align on, no
    axis -1) would otherwise decide what the expression computes.
    """
    np = extras.numpy()
    if isinstance(value, np.ndarray) or _awkward(value) is not None:
        return value
    return np.asarray(value)


def _evaluate_numpy(ast: "AST", variables: Any) -> Any:
    operators, functions, constants = _numpy_tables()

    def evaluator(values: Mapping[str, Any]) -> _Evaluator:
        return _Evaluator(
            name="the NumPy engine",
            operators=operators,
            functions=functions,
            constants=constants,
            literal=_literal,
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
    _check_constants(ast, variables)
    _check_dtypes(values)
    ready = evaluator(_widen(values))
    # Division by zero and invalid operations give inf and nan without a
    # warning, as they do in NumExpr (ROOT gives 0 for `/ 0`). NumPy computes
    # both branches of `where` eagerly, so otherwise a guarded
    # `where(x > 0, 1 / x, 0)` warns about the very values it guards against.
    # Overflow and underflow keep whatever the caller has set.
    with extras.numpy().errstate(divide="ignore", invalid="ignore"):
        result = fold(ast, lambda node: (node._children(), node._evaluator(ready)))
    if isinstance(result, tuple):
        return tuple(_as_array(_typed(output)) for output in result)
    return _as_array(_typed(result))


# --- The NumExpr engine ---


def _evaluate_numexpr(ast: "AST", variables: Any) -> Any:
    ne = extras.numexpr()
    # Imported here because the AST module imports this one.
    from .AST import Call  # noqa: PLC0415

    # Every variable is written under a generated name rather than its own.
    # Its own would do for most, but a dotted one has to be renamed, and the
    # encoding `to_numexpr` uses could collide with another variable that
    # really is called `branch_2e_leaf`; a name like `where` would be read as
    # NumExpr's function. No NumExpr function starts with an underscore.
    placeholders = {name: f"_{index}" for index, name in enumerate(ast.variables)}
    source = ast._to_numexpr_with_names(placeholders)
    # NumExpr computes the argument of a reduction, and the NumPy engine's own
    # reduction reduces it, per entry: NumExpr's reductions would reduce the
    # whole array, and get booleans, int32s and constants wrong. Nothing is
    # computed after the reduction, so it has to be the outermost operation,
    # and every variable is inside it.
    reduction = ast if isinstance(ast, Call) and ast.function in REDUCTIONS else None
    for node in ast._walk():
        if not isinstance(node, Call):
            continue
        node._check_arity()
        if node.function in REDUCTIONS and node is not ast:
            msg = (
                f'The NumExpr engine can only compute "{node.function}" as the '
                f"outermost operation of an expression, since NumExpr reduces "
                f"only as its last step. Use engine='numpy'."
            )
            raise ValueError(msg)
    if reduction is not None:
        # Rendered whole first, above, so that what cannot be rendered is
        # reported as for any other expression.
        source = reduction.arguments[0]._to_numexpr_with_names(placeholders)
    values = _bind(ast, variables)
    _check_constants(ast, variables)
    _check_dtypes(values)
    local_dict = {placeholders[name]: value for name, value in values.items()}
    # NumExpr itself only reads arrays NumPy can make rectangular, so awkward
    # input goes through awkward's wrapper around it, which runs NumExpr on the
    # flat contents and broadcasts per entry, as the NumPy engine does.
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
        # NumExpr has no opcode for `^` on floats; see the NumPy engine's xor.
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
            f"Python's nesting limit. Use engine='numpy', which has none."
        )
        raise ValueError(msg) from err
    if evaluate is not ne.evaluate:
        result = _canonical_dtypes(result)
    if reduction is None:
        return result
    _, functions, _ = _numpy_tables()
    with extras.numpy().errstate(divide="ignore", invalid="ignore"):
        return _as_array(functions[reduction.function](result))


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
