# Licensed under a 3-clause BSD style license, see LICENSE.

"""Conversions between ROOT, NumExpr and Python expression syntax.

Parse an expression with :func:`from_root` or :func:`from_numexpr`, then render
it with :meth:`~formulate.AST.AST.to_root`,
:meth:`~formulate.AST.AST.to_numexpr` or :meth:`~formulate.AST.AST.to_python`:

.. code-block:: pycon

    >>> import formulate
    >>> formulate.from_root("TMath::Sqrt(x**2 + y**2) > 10").to_numexpr()
    '(sqrt(((x ** 2) + (y ** 2))) > 10)'

It can also be computed on arrays directly, with :func:`evaluate`:

.. code-block:: pycon

    >>> import numpy as np
    >>> formulate.evaluate("sqrt(x**2 + y**2)", {"x": np.array([3.0]), "y": np.array([4.0])})
    array([5.])

The parsed expression also reports what it refers to, through
:attr:`~formulate.AST.AST.variables`,
:attr:`~formulate.AST.AST.named_constants` and
:attr:`~formulate.AST.AST.unnamed_constants`.
"""

import functools
import importlib.resources
from typing import Any, Literal

import lark

from . import AST, exceptions, toast
from ._version import __version__
from .exceptions import ParseError

# Ordered by prominence rather than alphabetically: the two parsing functions
# are the entry points, and everything else is reached through what they return.
__all__ = ["from_numexpr", "from_root", "evaluate", "ParseError", "__version__"]  # noqa: RUF022


_SYNTAXES = ("numexpr", "root")
"""The values `syntax` accepts in :func:`evaluate`."""


@functools.cache
def _get_parser(parser_type: Literal["root", "numexpr"]) -> lark.Lark:
    grammar = (
        importlib.resources.files(__name__)
        / "resources"
        / f"{parser_type}_grammar.lark"
    ).read_text()
    return lark.Lark(grammar, parser="lalr")


def from_root(exp: str) -> AST.AST:
    """Parse a ROOT ``TTreeFormula`` expression.

    The expression is parsed with C++ precedence, so ``&&`` and ``||`` bind
    looser than a comparison, ``^`` is exponentiation rather than XOR, and
    ``!`` is logical NOT.

    :param exp: the expression to parse.
    :returns: the parsed expression, ready to be rendered to any backend.
    :raises ParseError: if `exp` is not valid ROOT syntax. The message points
        at the offending location and suggests fixes for the mistakes people
        make most often, such as writing ``&`` where ROOT wants ``&&``.
    :raises SyntaxError: if `exp` parses but names something that cannot be a
        symbol, or passes arguments to a constant.
    :raises ValueError: if `exp` uses an unknown function, constant, or
        namespace.

    .. code-block:: pycon

        >>> import formulate
        >>> formulate.from_root("TMath::Abs(x) < 2.5").to_numexpr()
        '(abs(x) < 2.5)'
    """
    try:
        ptree = _get_parser("root").parse(exp)
    except lark.LarkError as e:
        new_e = exceptions.debug_root(exp, e)
        raise new_e from e
    return toast.toast(ptree)


def from_numexpr(exp: str) -> AST.AST:
    """Parse a NumExpr expression.

    The expression is parsed with Python precedence, so ``&`` and ``|`` bind
    *tighter* than a comparison, ``^`` is XOR, and ``~`` is NOT. Chained
    comparisons such as ``a < b < c`` are rejected, as NumExpr does not
    support them.

    :param exp: the expression to parse.
    :returns: the parsed expression, ready to be rendered to any backend.
    :raises ParseError: if `exp` is not valid NumExpr syntax. The message
        points at the offending location and suggests fixes for the mistakes
        people make most often, such as writing ``&&`` where NumExpr wants
        ``&``.
    :raises SyntaxError: if `exp` parses but names something that cannot be a
        symbol, or passes arguments to a constant.
    :raises ValueError: if `exp` uses an unknown function or constant.

    .. code-block:: pycon

        >>> import formulate
        >>> formulate.from_numexpr("abs(x) < 2.5").to_root()
        '(TMath::Abs(x) < 2.5)'
    """
    try:
        ptree = _get_parser("numexpr").parse(exp)
    except lark.LarkError as e:
        new_e = exceptions.debug_numexpr(exp, e)
        raise new_e from e
    return toast.toast(ptree)


def evaluate(
    expression: str | AST.AST,
    variables: Any = None,  # noqa: ANN401
    *,
    syntax: Literal["numexpr", "root"] = "numexpr",
    engine: Literal["numpy", "numexpr"] = "numpy",
) -> Any:  # noqa: ANN401
    """Compute an expression on arrays.

    :param expression: the expression, either as a string, which is parsed
        according to `syntax`, or as already returned by :func:`from_root` or
        :func:`from_numexpr`.
    :param variables: what each variable in the expression is bound to:
        anything that can be indexed by name, such as a ``dict`` of arrays, an
        awkward record array or a NumPy structured array. Lists are converted
        to NumPy arrays. It may be omitted when the expression has no
        variables.
    :param syntax: the language a string `expression` is written in,
        ``"numexpr"`` or ``"root"``. It matters: ``a^b`` is XOR in one and a
        power in the other. Ignored when `expression` is already parsed.
    :param engine: what computes the result. ``"numpy"`` applies NumPy
        functions node by node, and works on NumPy and awkward arrays, jagged
        ones included. ``"numexpr"`` passes the expression to NumExpr, which
        is faster and uses less memory on large flat arrays, but supports
        fewer expressions: those :meth:`AST.to_numexpr` can render, with a
        reduction only as the outermost operation and only of
        one-dimensional arrays. Awkward arrays, jagged ones included, go
        through awkward's ``ak.numexpr.evaluate``.
    :returns: an array, or a tuple of arrays for ROOT's ``a:b``. A result
        that would be a scalar is returned as a zero-dimensional NumPy array,
        as NumExpr does.
    :raises ParseError: if a string `expression` is not valid `syntax`.
    :raises NameError: if a variable is missing from `variables`. Every
        missing name is listed.
    :raises ValueError: if the expression uses something the engine has no
        equivalent for, calls a function with the wrong number of arguments,
        or names a constant by a bare name that `variables` also has a value
        for, or if `syntax` or `engine` is not a known value.
    :raises TypeError: if `expression` is neither a string nor a parsed
        expression, a value is a NumPy array of Python objects (as uproot's
        ``library="np"`` gives for a jagged branch), ``^`` (XOR) is applied to
        floating-point numbers, or an operation is not defined for the types
        it is given.
    :raises IndexError: if ``arr[i]`` is past the end of a NumPy array.
    :raises NotImplementedError: with the ``"numexpr"`` engine, if NumExpr
        has no implementation of an operation for the types it is given, such
        as ``~`` on floating-point numbers.
    :raises ModuleNotFoundError: if the engine's library is not installed.
        Neither is installed with formulate; ``pip install formulate[numpy]``
        or ``formulate[numexpr]`` adds one.

    With the ``"numpy"`` engine, operators and functions mean the same thing
    whichever language the expression was written in. The ``"numexpr"``
    engine runs NumExpr's own operators, which differ in places: see
    :ref:`issues-engines`.

    * The first axis of an array is the entries. ``sum``, ``prod``, ``min``,
      ``max`` and ``length`` reduce every other axis, so on a 2-D, jagged or
      more deeply nested array they give one value per entry, as ROOT's
      ``Sum$`` and friends do, and on a 1-D array they reduce the whole
      array, as NumExpr's do. ``min`` and ``max`` of an empty entry are 0, as
      in ROOT.
    * ``arr[i]`` picks position ``i`` within every entry. An awkward array
      entry too short to have it gives a missing value, as ROOT gives no
      value there.
    * ``&&``, ``||`` and ``!`` (ROOT) are logical operations; ``&``, ``|``,
      ``^`` and ``~`` (NumExpr) are bitwise, so ``(flags & 4) != 0`` tests a
      bit. The two agree on booleans.
    * Booleans in arithmetic count as 0 and 1, as in ROOT, so
      ``(a > 1) + (b > 1)`` counts the conditions that hold.
    * ``**`` is computed in floating point: integer operands are promoted,
      so ``n ** -1`` is a fraction, as in ROOT.
    * Inputs are converted to the types NumExpr computes in, so an unsigned
      or 8-bit integer becomes an ``int32`` or ``int64`` and does not wrap
      around; see :ref:`evaluation-types`.
    * ``%`` is floating-point modulo, as in NumExpr and NumPy; see
      :ref:`issues-modulo` for how ROOT differs.
    * Division by zero and invalid operations give ``inf`` and ``nan``
      silently, as in NumExpr (see :ref:`issues-division-by-zero` for ROOT),
      even though NumPy would warn: both branches of ``where`` are computed,
      so a guarded ``where(x > 0, 1 / x, 0)`` would otherwise warn about the
      values it guards against. This overrides any ``np.errstate`` setting for
      ``divide`` and ``invalid`` during the call; overflow and underflow are
      left as they are.

    .. code-block:: pycon

        >>> import formulate
        >>> import numpy as np
        >>> x = np.array([1.0, 2.0, 3.0])
        >>> formulate.evaluate("where(x > 1.5, x, 0)", {"x": x})
        array([0., 2., 3.])
        >>> formulate.evaluate("x > 1.5 && x < 2.5", {"x": x}, syntax="root")
        array([False,  True, False])
    """
    if syntax not in _SYNTAXES:
        expected = ", ".join(repr(name) for name in _SYNTAXES)
        msg = f"Unknown syntax {syntax!r}; expected one of {expected}."
        raise ValueError(msg)
    if isinstance(expression, str):
        parse = from_numexpr if syntax == "numexpr" else from_root
        expression = parse(expression)
    elif not isinstance(expression, AST.AST):
        msg = (
            f"The expression must be a string or a parsed expression, not "
            f"{type(expression).__name__}."
        )
        raise TypeError(msg)
    return expression.evaluate(variables, engine=engine)
