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
from .exceptions import UnknownNameError
from .identifiers import (
    BINARY_OPERATORS,
    CONSTANTS,
    CONSTANTS_ALIASES,
    CONSTANTS_FUNCTION_ALIASES,
    FUNCTION_ALIASES,
    FUNCTIONS,
    NAMESPACES,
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


# Functions that can return an integer: Length$ always does, and these others
# do when given integer literals (whose type is left alone).
_NOT_FLOAT_CALLS = frozenset(
    {
        "abs",
        "ceil",
        "conj",
        "floor",
        "length",
        "max",
        "min",
        "prod",
        "sum",
        "tmath_max",
        "tmath_min",
        "where",
    }
)


def _as_float(node: AST.AST) -> AST.AST:
    """`node`, wrapped in `AST.ToFloat` if it could be an integer or a boolean.

    What ROOT reads as a ``double`` but the data may hold as an integer or a
    boolean: a variable, ``true`` and ``false``, an index into one, a
    comparison, a logical or bitwise operation, ``Length$``, or a function
    that can return an integer when given integer literals. Anything else is
    already a float, being the result of arithmetic or of a floating-point
    function, or is a literal or a float constant, which takes the type of
    what it is combined with.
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
        case AST.Call(function=fn) if fn in _NOT_FLOAT_CALLS:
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


def _expand(
    ptnode: lark.Tree,
    *,
    variables: Container[str] | None = None,
    root_syntax: bool = False,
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

        case lark.Tree(data="func", children=(func_name, trailer)):
            func_name = _get_function_name(func_name)

            # In case the function is actually a constant
            if func_name in CONSTANTS:
                if (
                    trailer.children[0] is not None
                    and len(trailer.children[0].children) != 0
                ):
                    msg = f'The constant "{func_name}" should not have arguments.'
                    raise SyntaxError(msg)
                return (), _constant(AST.Symbol(func_name))

            arg_list = trailer.children[0]
            arguments = () if arg_list is None else tuple(arg_list.children)
            # ROOT's functions take doubles, except Length$, which counts.
            if root_syntax and func_name != "length":
                return arguments, lambda *args: AST.Call(
                    func_name, tuple(map(_as_float, args))
                )
            return arguments, lambda *args: AST.Call(func_name, args)

        case lark.Tree(data="symbol", children=children):
            written = _get_var_name(children[0])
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
                raise SyntaxError(msg)
            is_constant = not is_variable and var_name in CONSTANTS
            # A constant written as a bare name is the one kind that could
            # have been meant as a variable, so evaluation checks that no
            # variable is called the same; see `AST.Symbol.bare_name`.
            bare_name = written if is_constant else None
            return (), _constant(
                AST.Symbol(var_name, bare_name=bare_name, is_constant=is_constant)
            )

        case lark.Tree(data="literal", children=children):
            value = literal_eval(str(children[0]))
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
) -> AST.AST:
    """Convert a lark parse tree into the backend-neutral AST."""
    if variables is None:
        return fold(ptnode, functools.partial(_expand, root_syntax=root_syntax))
    known: Container[str] = (
        variables
        if isinstance(variables, (AbstractSet, Mapping))
        else frozenset(variables)
    )
    return fold(
        ptnode, functools.partial(_expand, variables=known, root_syntax=root_syntax)
    )
