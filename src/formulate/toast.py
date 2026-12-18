# Licensed under a 3-clause BSD style license, see LICENSE.

"""Conversion of a lark parse tree into the backend-neutral AST.

This is where a language's surface syntax stops mattering: namespaces
(``TMath::``), the trailing ``$`` on ROOT's array functions, and the function
and constant aliases are all resolved here, so what comes out is written purely
in the canonical names of :mod:`formulate.identifiers`. A name that resolves to
nothing raises here rather than later.
"""

import functools
import math
from ast import literal_eval
from collections.abc import (
    Callable,
    Container,
    Iterable,
    Mapping,
    Sequence,
)
from collections.abc import (
    Set as AbstractSet,
)
from keyword import iskeyword
from typing import Any

import lark

from . import AST
from ._traversal import fold
from .exceptions import ParseError, UnknownNameError
from .identifiers import (
    BINARY_OPERATORS,
    CONSTANTS,
    CONSTANTS_ALIASES,
    CONSTANTS_FUNCTION_ALIASES,
    FUNCTION_ALIASES,
    FUNCTIONS,
    NAMESPACES,
    PYTHON_BINARY_FUNCTIONS,
    PYTHON_FUNCTIONS,
    PYTHON_UNARY_FUNCTIONS,
    UNARY_OPERATORS,
)


def _get_var_name(node: lark.Tree | lark.Token) -> str:
    while isinstance(node, lark.Tree):
        node = node.children[0]
    return str(node)


def _get_raw_function_name(node: lark.Tree) -> list[str]:
    parts = []
    while True:
        parts.append(str(node.children[0]))
        if len(node.children) == 1:
            break
        node = node.children[1]
    return parts


def _get_function_name(node: lark.Tree) -> str:
    pieces = []
    for part in _get_raw_function_name(node):
        pieces.extend(part.replace(".", "::").split("::"))
    if len(pieces) == 1:
        name = pieces[0]
    elif len(pieces) == 2:
        namespace = pieces[0].lower()
        if namespace not in NAMESPACES:
            msg = f'Unknown namespace "{pieces[0]}"'
            raise UnknownNameError(msg, name=pieces[0])
        # Build a namespace-qualified identifier for functions that have both
        # a namespaced scalar form (TMath::Min) and a bare array form (Min$).
        func_lower = pieces[1].lower().removesuffix("$")
        qualified = f"{namespace}_{func_lower}"
        if qualified in FUNCTIONS:
            return qualified
        name = pieces[1]
    else:
        full_name = "::".join(pieces)
        msg = f'Unknown function or constant "{full_name}"'
        raise UnknownNameError(msg, name=full_name)
    # Now we normalize the name and make sure it is supported
    name = name.lower().removesuffix("$")  # strip $ from ROOT keywords
    name = FUNCTION_ALIASES.get(name, name)
    name = CONSTANTS_FUNCTION_ALIASES.get(name, name)
    name = CONSTANTS_ALIASES.get(name, name)
    if name not in FUNCTIONS and name not in CONSTANTS:
        msg = f'Unknown function or constant "{name}"'
        raise UnknownNameError(msg, name=name)
    return name


# The operators ROOT computes in double, whose operands `_as_float` converts.
_ARITHMETIC = frozenset({"pos", "neg", "add", "sub", "mul", "div", "mod", "pow"})
# The operators whose result is a boolean or an integer, which ROOT reads as a
# number when it is used in arithmetic.
_NOT_FLOAT = frozenset(
    {"lt", "gt", "lte", "gte", "eq", "neq", "and", "or", "inv"}
    | {"bitand", "bitor", "bitnot", "xor"}
)


def _as_float(node: AST.AST) -> AST.AST:
    """`node`, wrapped in `AST.ToFloat` if it could be an integer or a boolean.

    What ROOT reads as a ``double`` but the data may hold as an integer or a
    boolean: a variable, ``true`` and ``false``, an index into one, a
    comparison, a logical or bitwise operation, or ``Length$``. Anything else
    is already a float, being the result of arithmetic or of a function whose
    own operands were converted, or is a literal or a float constant, which
    takes the type of what it is combined with. A function of integer
    literals alone, such as ``abs(-1)``, therefore stays an integer, as
    NumPy computes it.
    """
    match node:
        case AST.Symbol(is_constant=False) | AST.Matrix():
            pass
        case AST.Symbol(name="true" | "false"):
            pass
        case AST.UnaryOperator(operator=op) | AST.BinaryOperator(operator=op) if (
            op in _NOT_FLOAT
        ):
            pass
        case AST.Call(function="length"):
            pass
        case _:
            return node
    return AST.ToFloat(node)


def _root_operator(
    node: type[AST.UnaryOperator] | type[AST.BinaryOperator], operator: str
) -> Callable[..., AST.AST]:
    """Builder for a ROOT operator: arithmetic converts its operands to float."""
    if operator not in _ARITHMETIC:
        return functools.partial(node, operator)
    return lambda *operands: node(operator, *map(_as_float, operands))


def _constant(node: AST.AST) -> Callable[[], AST.AST]:
    """Builder for a parse-tree node that needs no children converted."""
    return lambda: node


# Python syntax lookup tables: case-sensitive, no ROOT/NumExpr constant aliases.
_PYTHON_CONSTANTS = CONSTANTS - {"true", "false"}
_NUMPY_CONSTANTS = {"pi": "pi", "e": "exp1", "inf": "inf", "nan": "nan"}
_FLOAT_SPECIALS = {"inf": "inf", "+inf": "inf", "-inf": "neginf", "nan": "nan"}
_NUMPY_FUNC_NAMES = {
    **{numpy_name: canonical for canonical, numpy_name in PYTHON_FUNCTIONS.items()},
    # Exact NumPy aliases of canonical functions
    "absolute": "abs",
    "conjugate": "conj",
}
_PYTHON_BARE_FUNC_NAMES = {
    **{
        name: name
        for name in PYTHON_FUNCTIONS
        if name not in ("tmath_min", "tmath_max")
    },
    **_NUMPY_FUNC_NAMES,
    **FUNCTION_ALIASES,
    "complex": "complex",
    # Special functions evaluated by the Python engine without SciPy
    "erf": "erf",
    "erfc": "erfc",
    "factorial": "factorial",
    "gamma": "gamma",
    "lngamma": "lngamma",
}
_NUMPY_UNARY_OP_FUNCS = {
    **{func: op for op, func in PYTHON_UNARY_FUNCTIONS.items()},
    "negative": "neg",
}
_PYTHON_UNARY_OP_FUNCS = {**_NUMPY_UNARY_OP_FUNCS, "neg": "neg"}
_PYTHON_BINARY_OP_FUNCS = {func: op for op, func in PYTHON_BINARY_FUNCTIONS.items()}
_STATEMENT_KEYWORDS = frozenset(
    {
        "assert",
        "break",
        "class",
        "continue",
        "def",
        "del",
        "for",
        "from",
        "global",
        "import",
        "nonlocal",
        "pass",
        "raise",
        "return",
        "try",
        "while",
        "with",
        "yield",
    }
)


def _eval_string_literal(raw: str) -> str:
    """Parse a quoted Python string token, wrapping bad escapes as `ParseError`."""
    try:
        return str(literal_eval(raw))
    except SyntaxError as err:
        msg = f"Invalid string literal {raw}: {err.msg}."
        raise ParseError(msg) from err


# Python grammar rules that only pass their single child through, so that
# unwrapping a string literal never steps over an operator such as `neg`.
_PYTHON_PASS_THROUGH_RULES = frozenset(
    {
        "expr",
        "comp_expr",
        "or_expr",
        "xor_expr",
        "and_expr",
        "shift_expr",
        "sum",
        "term",
        "factor",
        "pow",
        "postfix",
        "atom",
    }
)


def _build_attr(target: AST.AST, parts: tuple[str, ...]) -> AST.AST:
    node = target
    for part in parts:
        node = AST.Attribute(node, part)
    return node


def _expand_slice(
    start: lark.Tree | lark.Token | None,
    stop: lark.Tree | lark.Token | None,
    step: lark.Tree | lark.Token | None,
) -> tuple[Sequence[Any], Callable[..., AST.AST]]:
    has_start = start is not None
    has_stop = stop is not None
    has_step = step is not None
    children = tuple(part for part in (start, stop, step) if part is not None)

    def build(*parts: AST.AST) -> AST.Slice:
        it = iter(parts)
        return AST.Slice(
            next(it) if has_start else None,
            next(it) if has_stop else None,
            next(it) if has_step else None,
        )

    return children, build


def _split_python_args(
    raw_args: Sequence[Any],
) -> tuple[tuple[Any, ...], tuple[str, ...], tuple[Any, ...]]:
    pos_nodes: list[Any] = []
    kw_names: list[str] = []
    kw_nodes: list[Any] = []
    seen_kw: set[str] = set()
    for raw_arg in raw_args:
        arg_node = (
            raw_arg.children[0]
            if isinstance(raw_arg, lark.Tree) and raw_arg.data == "arg"
            else raw_arg
        )
        if isinstance(arg_node, lark.Tree) and arg_node.data == "kwarg":
            kw_name = str(arg_node.children[0])
            if "." in kw_name or not kw_name.isidentifier() or iskeyword(kw_name):
                msg = f'Invalid keyword argument name "{kw_name}".'
                raise ParseError(msg)
            if kw_name in seen_kw:
                msg = f'Keyword argument repeated: "{kw_name}".'
                raise ParseError(msg)
            seen_kw.add(kw_name)
            kw_names.append(kw_name)
            kw_nodes.append(arg_node.children[1])
        else:
            if kw_names:
                msg = "Positional argument follows keyword argument."
                raise ParseError(msg)
            pos_nodes.append(arg_node)
    return tuple(pos_nodes), tuple(kw_names), tuple(kw_nodes)


def _unwrap_string_literal(node: lark.Tree | lark.Token) -> str | None:
    """Return the string value if `node` is a (parenthesized) string literal, else None."""
    while isinstance(node, lark.Tree) and len(node.children) == 1:
        if node.data == "literal":
            tok = node.children[0]
            if isinstance(tok, lark.Token) and tok.type == "STRING":
                return _eval_string_literal(str(tok))
            return None
        if node.data not in _PYTHON_PASS_THROUGH_RULES:
            return None
        node = node.children[0]
    return None


def _expand_python_func(
    raw_name: str,
    arguments: tuple[Any, ...],
    *,
    getter: str | None,
) -> tuple[Sequence[Any], Callable[..., AST.AST]]:
    """Resolve a call in Python syntax (case-sensitive, optional ``np.`` prefix)."""
    if raw_name == "not":
        msg = "Logical 'not' is not supported. Use '~' instead of '!' or 'not'."
        raise ParseError(msg)
    if raw_name in _STATEMENT_KEYWORDS:
        msg = (
            f"Statements are not supported: expected a single expression, "
            f"not '{raw_name}'."
        )
        raise ParseError(msg)

    pos_nodes, kw_names, kw_nodes = _split_python_args(arguments)

    if getter is not None and raw_name == getter:
        if kw_names:
            msg = f"{getter}() does not accept keyword arguments."
            raise TypeError(msg)
        if len(pos_nodes) != 1:
            msg = f"{getter}() takes exactly 1 argument, got {len(pos_nodes)}."
            raise TypeError(msg)
        target = _unwrap_string_literal(pos_nodes[0])
        if target is None:
            msg = f"{getter}() argument must be a string literal."
            raise TypeError(msg)
        return (), _constant(AST.Symbol(target, is_constant=False))

    if (
        raw_name == "float"
        and not kw_names
        and len(pos_nodes) == 1
        and (text := _unwrap_string_literal(pos_nodes[0])) is not None
        and (special := _FLOAT_SPECIALS.get(text.strip().lower())) is not None
    ):
        return (), _constant(AST.Symbol(special))

    is_numpy_prefixed = raw_name.startswith(("np.", "numpy."))
    if is_numpy_prefixed:
        _, bare = raw_name.split(".", 1)
        func_table = _NUMPY_FUNC_NAMES
        unary_op_table = _NUMPY_UNARY_OP_FUNCS
    elif "." in raw_name:
        msg = f'Method calls such as "{raw_name}(...)" are not supported.'
        raise ParseError(msg)
    elif iskeyword(raw_name):
        msg = f'The name "{raw_name}" is not a valid function name.'
        raise ParseError(msg)
    else:
        bare = raw_name
        func_table = _PYTHON_BARE_FUNC_NAMES
        unary_op_table = _PYTHON_UNARY_OP_FUNCS

    if (unary_op := unary_op_table.get(bare)) is not None:
        if kw_names:
            msg = f'Function "{bare}" does not accept keyword arguments.'
            raise ValueError(msg)
        if len(pos_nodes) != 1:
            msg = f'Function "{bare}" takes 1 argument, not {len(pos_nodes)}.'
            raise ValueError(msg)
        return pos_nodes, functools.partial(AST.UnaryOperator, unary_op)

    if (binary_op := _PYTHON_BINARY_OP_FUNCS.get(bare)) is not None:
        if kw_names:
            msg = f'Function "{bare}" does not accept keyword arguments.'
            raise ValueError(msg)
        if len(pos_nodes) != 2:
            msg = f'Function "{bare}" takes 2 arguments, not {len(pos_nodes)}.'
            raise ValueError(msg)
        return pos_nodes, functools.partial(AST.BinaryOperator, binary_op)

    canonical = func_table.get(bare)
    user_defined = canonical is None
    if user_defined:
        if is_numpy_prefixed:
            msg = f'Unknown function or constant "{raw_name}"'
            raise UnknownNameError(msg, name=raw_name)
        # Written as is, and marked, since it may happen to be one of
        # formulate's internal names, such as `length`.
        canonical = raw_name
    n_pos = len(pos_nodes)

    def build(*vals: AST.AST) -> AST.Call:
        return AST.Call(
            canonical,
            vals[:n_pos],
            tuple(zip(kw_names, vals[n_pos:], strict=True)),
            user_defined=user_defined,
            replaceable=not user_defined and not is_numpy_prefixed,
        )

    return (*pos_nodes, *kw_nodes), build


def _expand_python_symbol(
    written: str,
    *,
    variables: Container[str] | None,
    recognize_constants: bool,
) -> tuple[Sequence[Any], Callable[..., AST.AST]]:
    """Resolve a symbol in Python syntax (case-sensitive, D5 constants)."""
    if written in ("True", "False"):
        return (), _constant(
            AST.Symbol(written.lower(), bare_name=written, is_constant=True)
        )
    if written in _STATEMENT_KEYWORDS:
        msg = (
            f"Statements are not supported: expected a single expression, "
            f"not '{written}'."
        )
        raise ParseError(msg)
    is_variable = variables is not None and written in variables
    if (
        recognize_constants
        and not is_variable
        and written.startswith(("np.", "numpy."))
    ):
        _, bare = written.split(".", 1)
        if (canonical := _NUMPY_CONSTANTS.get(bare)) is not None:
            return (), _constant(AST.Symbol(canonical, is_constant=True))
    first, *rest = written.split(".")
    if (
        not first.isidentifier()
        or iskeyword(first)
        or any(not f"_{part}".isidentifier() or iskeyword(part) for part in rest)
    ):
        msg = f'The symbol "{written}" is not a valid symbol.'
        raise ParseError(msg)
    is_constant = (
        recognize_constants and not is_variable and written in _PYTHON_CONSTANTS
    )
    bare_name = written if is_constant else None
    return (), _constant(
        AST.Symbol(
            written,
            bare_name=bare_name,
            is_constant=is_constant,
            shadowable=is_constant,
        )
    )


def _expand(
    ptnode: lark.Tree,
    *,
    variables: Container[str] | None = None,
    root_syntax: bool = False,
    python_syntax: bool = False,
    recognize_constants: bool = True,
    getter: str | None = None,
) -> tuple[Sequence[Any], Callable[..., AST.AST]]:
    """Decompose one parse-tree node for `fold`.

    Returns the child parse-tree nodes that still need converting, together
    with a builder that assembles the AST node once they have been converted.
    Anything that does not depend on the children — name resolution and the
    errors it raises — happens here, before they are visited.
    """
    match ptnode:
        case lark.Tree(data=operator, children=(left, right)) if (
            operator in BINARY_OPERATORS
        ):
            if root_syntax:
                return (left, right), _root_operator(AST.BinaryOperator, operator)
            return (left, right), functools.partial(AST.BinaryOperator, operator)

        case lark.Tree(data=operator, children=operand) if operator in UNARY_OPERATORS:
            if root_syntax:
                return (operand[0],), _root_operator(AST.UnaryOperator, operator)
            return (operand[0],), functools.partial(AST.UnaryOperator, operator)

        case lark.Tree(data="matr", children=(array, *indices)):
            children = [array, *(elem.children[0] for elem in indices)]
            return children, lambda mat, *ind: AST.Matrix(mat, ind)

        case lark.Tree(data="attr", children=(target, attr_token)):
            parts = tuple(str(attr_token).split("."))
            for part in parts:
                if not part.isidentifier() or iskeyword(part):
                    msg = f'Invalid attribute name "{part}".'
                    raise ParseError(msg)
            return (target,), functools.partial(_build_attr, parts=parts)

        case lark.Tree(data="subscript", children=(target, subscript_list)):
            return (target, *subscript_list.children), lambda val, *idx: AST.Subscript(
                val, idx
            )

        case lark.Tree(data="slice2", children=(start, stop)):
            return _expand_slice(start, stop, None)

        case lark.Tree(data="slice3", children=(start, stop, step)):
            return _expand_slice(start, stop, step)

        case lark.Tree(data="func", children=(func_name, trailer)):
            arg_list = trailer.children[0]
            arguments = () if arg_list is None else tuple(arg_list.children)
            if python_syntax:
                return _expand_python_func(
                    str(func_name.children[0]), arguments, getter=getter
                )

            func_name = _get_function_name(func_name)

            # In case the function is actually a constant
            if func_name in CONSTANTS:
                if arguments:
                    msg = f'The constant "{func_name}" should not have arguments.'
                    raise ParseError(msg)
                return (), _constant(AST.Symbol(func_name))

            # ROOT's functions take doubles, except Length$, which counts.
            if root_syntax and func_name != "length":
                return arguments, lambda *args: AST.Call(
                    func_name, tuple(map(_as_float, args))
                )
            return arguments, lambda *args: AST.Call(func_name, args)

        case lark.Tree(data="symbol", children=children):
            written = _get_var_name(children[0])
            if python_syntax:
                return _expand_python_symbol(
                    written,
                    variables=variables,
                    recognize_constants=recognize_constants,
                )
            # Bare ROOT $ functions (e.g. Length$, Sum$) used without parens
            if written.endswith("$"):
                func_name = written.removesuffix("$").lower()
                if func_name in FUNCTIONS:
                    return (), _constant(AST.Call(func_name, ()))
            if written in ("True", "False"):
                return (), _constant(
                    AST.Symbol(written.lower(), bare_name=written, is_constant=True)
                )
            is_variable = variables is not None and written in variables
            var_name = (
                written if is_variable else CONSTANTS_ALIASES.get(written, written)
            )
            # Only the first part has to start like an identifier: ROOT reads
            # `header_0.30_cc_asy_PT` as one branch name, as written, and an
            # LHCb tuple tool really does make branches named like that.
            first, *rest = var_name.split(".")
            if (
                not first.isidentifier()
                or iskeyword(first)
                or any(
                    not f"_{part}".isidentifier() or iskeyword(part) for part in rest
                )
            ):
                msg = f'The symbol "{var_name}" is not a valid symbol.'
                raise ParseError(msg)
            is_constant = not is_variable and var_name in CONSTANTS
            # A constant written as a bare name is the one kind that could
            # have been meant as a variable, so evaluation checks that no
            # variable is called the same; see `AST.Symbol.bare_name`.
            bare_name = written if is_constant else None
            return (), _constant(
                AST.Symbol(var_name, bare_name=bare_name, is_constant=is_constant)
            )

        case lark.Tree(data="literal", children=children):
            tok = children[0]
            value = (
                _eval_string_literal(str(tok))
                if isinstance(tok, lark.Token) and tok.type == "STRING"
                else literal_eval(str(tok))
            )
            # A literal too big for a double overflows to infinity, and there
            # is no way to write infinity as a *literal* in any of the three
            # languages -- rendering it would emit a bare `inf`, which is not
            # valid input to any of them. It is exactly the canonical `inf`
            # constant though, which already knows that ROOT spells it
            # `TMath::Infinity()` and that NumExpr cannot spell it at all.
            if isinstance(value, float) and math.isinf(value):
                return (), _constant(AST.Symbol("inf"))
            return (), _constant(AST.Literal(value))

        case lark.Tree(children=(child,)):
            return (child,), lambda child_exp: child_exp

        case _:  # pragma: no cover
            msg = f'Unknown Node Type: "{ptnode!r}".'
            raise TypeError(msg)


def toast(
    ptnode: lark.Tree,
    *,
    variables: Iterable[str] | None = None,
    root_syntax: bool = False,
    python_syntax: bool = False,
    recognize_constants: bool = True,
    getter: str | None = None,
) -> AST.AST:
    """Convert a lark parse tree into the backend-neutral AST."""
    if variables is None:
        return fold(
            ptnode,
            functools.partial(
                _expand,
                root_syntax=root_syntax,
                python_syntax=python_syntax,
                recognize_constants=recognize_constants,
                getter=getter,
            ),
        )
    known: Container[str] = (
        variables
        if isinstance(variables, (AbstractSet, Mapping))
        else frozenset(variables)
    )
    return fold(
        ptnode,
        functools.partial(
            _expand,
            variables=known,
            root_syntax=root_syntax,
            python_syntax=python_syntax,
            recognize_constants=recognize_constants,
            getter=getter,
        ),
    )
