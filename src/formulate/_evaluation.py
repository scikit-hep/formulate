# Licensed under a 3-clause BSD style license, see LICENSE.

"""The engines behind :func:`formulate.evaluate`.

``"numpy"`` walks the AST itself, applying a NumPy function at every node; the
tables it does that with are built here, the first time they are needed, so
that importing formulate never imports NumPy. ``"numexpr"`` renders the
expression with :meth:`~formulate.AST.AST.to_numexpr` and hands the string to
NumExpr.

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
from typing import TYPE_CHECKING, Any, Literal

from . import extras
from ._traversal import fold
from .identifiers import (
    CONSTANTS_ALIASES,
    NUMEXPR_CONSTANTS,
    PYTHON_FUNCTIONS,
    _encode_name,
)

if TYPE_CHECKING:  # pragma: no cover
    from .AST import AST

ENGINES = ("numpy", "numexpr")
"""The values `engine` accepts."""

REDUCTIONS = frozenset({"sum", "prod", "min", "max"})
"""Functions that reduce an array along its last axis."""

ARITIES = {
    **dict.fromkeys(
        (
            "abs",
            "arccos",
            "arccosh",
            "arcsin",
            "arcsinh",
            "arctan",
            "arctanh",
            "ceil",
            "conj",
            "cos",
            "cosh",
            "exp",
            "expm1",
            "floor",
            "imag",
            "length",
            "log",
            "log10",
            "log1p",
            "log2",
            "real",
            "sin",
            "sinh",
            "sqrt",
            "tan",
            "tanh",
            *REDUCTIONS,
        ),
        1,
    ),
    **dict.fromkeys(
        ("arctan2", "complex", "contains", "pow", "tmath_max", "tmath_min"), 2
    ),
    "where": 3,
}
"""How many arguments each function either engine can run takes.

Checked before anything is computed. A NumPy ufunc would otherwise take an
extra argument as the array to write its result into, so ``sqrt(x, y)`` would
overwrite ``y``, and NumExpr's own errors for a wrong count name its opcodes
rather than the function. NumExpr's reductions take an optional axis, which is
not accepted here: the axis is always the last one, as in ROOT.
"""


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


def _bind(ast: "AST", variables: Any) -> dict[str, Any]:
    """Look up every variable `ast` reads, reporting all missing ones at once."""
    values: dict[str, Any] = {}
    missing: list[str] = []
    for name in ast.variables:
        if variables is None:
            missing.append(name)
            continue
        try:
            values[name] = variables[name]
        # KeyError from a dict or a DataFrame, and the IndexError subclass an
        # awkward record array raises. Anything else, such as the TypeError
        # from passing a list, is a mistake to report as it is.
        except LookupError:
            missing.append(name)
    if missing:
        msg = f"Values were not given for: {', '.join(missing)}."
        raise NameError(msg)
    return values


def _check_constants(ast: "AST", variables: Any) -> None:
    """Refuse a value in `variables` that a constant in `ast` would hide.

    The expression reads a name such as ``tau`` as the constant, so an array
    supplied under that name could never be used, and the result would
    silently be computed with the constant instead.
    """
    if variables is None:
        return
    for constant in ast.named_constants:
        spellings = [constant]
        spellings += [
            alias for alias, name in CONSTANTS_ALIASES.items() if name == constant
        ]
        for spelling in spellings:
            # Looked up as `_bind` does, by indexing, so that every container
            # it accepts is accepted here. A miss is KeyError from a dict, the
            # IndexError subclass an awkward record array raises, or the
            # ValueError of a NumPy structured array; a container that cannot
            # be indexed by name has nothing to hide.
            try:
                variables[spelling]
            except (LookupError, ValueError, TypeError):
                continue
            msg = (
                f"{spelling!r} is read as the constant {constant!r}, so the "
                f"value given for it in 'variables' cannot be used. Rename that "
                f"variable."
            )
            raise ValueError(msg)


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
        # values that happen to be in the data.
        dtype = getattr(base, "dtype", None)
        if dtype is None or dtype.kind not in "fc":
            base = np.multiply(base, 1.0)
        return np.power(base, exponent)

    def reduction(name: str) -> Callable[[Any], Any]:
        reduce = getattr(np, name)
        # What ROOT's Min$ and Max$ give for an entry with no elements, rather
        # than None or an error. Sum$ and the product have an identity of
        # their own, and NumPy and awkward both already give it.
        fills_empty = name in {"min", "max"}

        def apply(array: Any) -> Any:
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
                result = getattr(ak, name)(array, axis=-1, mask_identity=False)
                dtype = _awkward_dtype(array)
                zero = (np.float64 if dtype is None else dtype.type)(0)
                empty = ak.count(array, axis=-1) == 0
                # A 1-D array reduces to a NumPy scalar, which ak.where does
                # not accept.
                if isinstance(result, ak.Array):
                    return ak.where(empty, zero, result)
                return zero if empty else result
            shape = np.shape(array)
            if fills_empty and shape and shape[-1] == 0:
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

    def numeric(operation: Callable[..., Any]) -> Callable[..., Any]:
        # ROOT computes with booleans as the numbers 0 and 1, so the number of
        # cuts passed is `(a > 1) + (b > 1)`. NumPy's arithmetic on booleans is
        # logical instead (True + True is True), or refuses outright, as with
        # `-` and unary `+`, so boolean operands are made integers first.
        # Multiplying by the weakly-typed Python 1 gives NumPy's default
        # integer, for NumPy and awkward arrays alike, so that nothing
        # overflows.
        def apply(*operands: Any) -> Any:
            return operation(
                *(
                    np.multiply(operand, 1) if _is_boolean(operand) else operand
                    for operand in operands
                )
            )

        return apply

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


def _awkward_dtype(array: Any) -> Any:
    """The NumPy dtype of the numbers in an awkward array, or None.

    Read from the array's form, the innermost of its nested list and option
    types, so no data is touched. None means there is no single dtype: the
    array holds records, or only missing values.
    """
    form = array.layout.form
    while hasattr(form, "content"):
        form = form.content
    primitive = getattr(form, "primitive", None)
    return None if primitive is None else extras.numpy().dtype(primitive)


def _is_boolean(value: Any) -> bool:
    """Whether `value` is a boolean array or scalar, of either library."""
    is_awkward = _awkward(value) is not None
    dtype = _awkward_dtype(value) if is_awkward else getattr(value, "dtype", None)
    if dtype is None:
        return isinstance(value, bool)
    return bool(dtype.kind == "b")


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
    _check_constants(ast, variables)
    _check_dtypes(values)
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
    # Imported here because the AST module imports this one.
    from .AST import Call  # noqa: PLC0415

    source = ast.to_numexpr()
    # NumExpr can only reduce as the final step, so the one reduction it
    # allows is the root of the expression, and every variable is inside it.
    reduction = (
        ast.function if isinstance(ast, Call) and ast.function in REDUCTIONS else None
    )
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
    values = _bind(ast, variables)
    _check_constants(ast, variables)
    _check_dtypes(values)
    if reduction is not None:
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
    # The names `to_numexpr` wrote: a ROOT `branch.leaf` is hex-encoded, since
    # NumExpr cannot read a name with a dot in it.
    local_dict = {
        _encode_name(name) if "." in name else name: value
        for name, value in values.items()
    }
    # NumExpr itself only reads arrays NumPy can make rectangular, so awkward
    # input goes through awkward's wrapper around it, which runs NumExpr on the
    # flat contents and broadcasts per entry, as the NumPy engine does. That
    # wrapper cannot reduce, but nor does it need to: a reduction is only
    # allowed above when every input is one-dimensional, and then plain NumExpr
    # reads the awkward arrays as NumPy ones.
    evaluate = ne.evaluate
    if reduction is None:
        for value in values.values():
            if (ak := _awkward(value)) is not None:
                evaluate = ak.numexpr.evaluate
                break
    try:
        # An empty global_dict stops NumExpr from looking for anything in the
        # caller's frame; every name it needs is in local_dict.
        result = evaluate(source, local_dict=local_dict, global_dict={})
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
    # NumExpr reduces an empty array to an empty array, rather than to the
    # value the NumPy engine gives, which is ROOT's for an empty entry.
    if reduction is not None and result.shape == (0,):
        return np.asarray(1 if reduction == "prod" else 0, dtype=result.dtype)
    return result
