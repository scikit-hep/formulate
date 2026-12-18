# Licensed under a 3-clause BSD style license, see LICENSE.

"""Conversions between ROOT, NumExpr and Python expression syntax.

Parse an expression with :func:`from_python`, :func:`from_numexpr` or
:func:`from_root`, then render it with :meth:`~formulate.AST.AST.to_python`,
:meth:`~formulate.AST.AST.to_numexpr` or :meth:`~formulate.AST.AST.to_root`:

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
:attr:`~formulate.AST.AST.named_constants`,
:attr:`~formulate.AST.AST.unnamed_constants` and
:attr:`~formulate.AST.AST.functions`.
"""

import functools
import importlib.resources
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Literal

import lark

from . import AST, exceptions, toast
from ._version import __version__
from .exceptions import ParseError, UnknownNameError

# Ordered by prominence rather than alphabetically: the parsing functions
# are the entry points, and everything else is reached through what they return.
__all__ = [  # noqa: RUF022
    "from_python",
    "from_numexpr",
    "from_root",
    "evaluate",
    "ParseError",
    "UnknownNameError",
    "__version__",
]


_SYNTAXES = ("python", "numexpr", "root")
"""The values `syntax` accepts in :func:`evaluate`."""

_COMPARISONS = frozenset({"lt", "gt", "lte", "gte", "eq", "neq"})
"""Canonical names of the comparison operators."""


@functools.cache
def _get_parser(parser_type: Literal["python", "root", "numexpr"]) -> lark.Lark:
    grammar = (
        importlib.resources.files(__name__)
        / "resources"
        / f"{parser_type}_grammar.lark"
    ).read_text()
    return lark.Lark(grammar, parser="lalr")


def _parse_root_uncached(exp: str, variables: Iterable[str] | None = None) -> AST.AST:
    try:
        ptree = _get_parser("root").parse(exp)
    except lark.LarkError as e:
        new_e = exceptions.debug_root(exp, e)
        raise new_e from e
    return toast.toast(ptree, variables=variables, root_syntax=True)


@functools.lru_cache(maxsize=256)
def _parse_root(exp: str) -> AST.AST:
    return _parse_root_uncached(exp)


def _parse_numexpr_uncached(
    exp: str, variables: Iterable[str] | None = None
) -> AST.AST:
    try:
        ptree = _get_parser("numexpr").parse(exp)
    except lark.LarkError as e:
        new_e = exceptions.debug_numexpr(exp, e)
        raise new_e from e
    return toast.toast(ptree, variables=variables)


@functools.lru_cache(maxsize=256)
def _parse_numexpr(exp: str) -> AST.AST:
    return _parse_numexpr_uncached(exp)


def from_root(exp: str, *, variables: Iterable[str] | None = None) -> AST.AST:
    """Parse a ROOT ``TTreeFormula`` expression.

    The expression is parsed with C++ precedence, so ``&&`` and ``||`` bind
    looser than a comparison, ``^`` is exponentiation rather than XOR, and
    ``!`` is logical NOT.

    When `variables` is omitted, parsed expressions are cached so repeated
    calls with the same string return the same immutable :class:`~formulate.AST.AST`.

    :param exp: the expression to parse.
    :param variables: optional collection of known variable names. Any bare
        name in `exp` that appears in `variables` is parsed as a variable
        rather than a named constant (for example, a branch named ``pi`` or
        ``tau``). Explicit constant calls such as ``TMath::Pi()`` are still
        parsed as constants.
    :returns: the parsed expression, ready to be rendered to any backend.
    :raises ParseError: if `exp` is not valid ROOT syntax, names something
        that cannot be a symbol, or passes arguments to a constant. For syntax
        errors, the message points at the offending location and suggests fixes
        for the mistakes people make most often, such as writing ``&`` where
        ROOT wants ``&&``.
    :raises UnknownNameError: if `exp` uses an unknown function, constant, or
        namespace.

    .. code-block:: pycon

        >>> import formulate
        >>> formulate.from_root("TMath::Abs(x) < 2.5").to_numexpr()
        '(abs(x) < 2.5)'
    """
    if variables is None:
        return _parse_root(exp)
    return _parse_root_uncached(exp, variables)


def from_numexpr(exp: str, *, variables: Iterable[str] | None = None) -> AST.AST:
    """Parse a NumExpr expression.

    The expression is parsed with Python precedence, so ``&`` and ``|`` bind
    *tighter* than a comparison, ``^`` is XOR, and ``~`` is NOT. Chained
    comparisons such as ``a < b < c`` are rejected, as NumExpr does not
    support them.

    When `variables` is omitted, parsed expressions are cached so repeated
    calls with the same string return the same immutable :class:`~formulate.AST.AST`.

    :param exp: the expression to parse.
    :param variables: optional collection of known variable names. Any bare
        name in `exp` that appears in `variables` is parsed as a variable
        rather than a named constant (for example, a variable named ``pi`` or
        ``tau``).
    :returns: the parsed expression, ready to be rendered to any backend.
    :raises ParseError: if `exp` is not valid NumExpr syntax, names something
        that cannot be a symbol, or passes arguments to a constant. For syntax
        errors, the message points at the offending location and suggests fixes
        for the mistakes people make most often, such as writing ``&&`` where
        NumExpr wants ``&``.
    :raises UnknownNameError: if `exp` uses an unknown function or constant.

    .. code-block:: pycon

        >>> import formulate
        >>> formulate.from_numexpr("abs(x) < 2.5").to_root()
        '(TMath::Abs(x) < 2.5)'
    """
    if variables is None:
        return _parse_numexpr(exp)
    return _parse_numexpr_uncached(exp, variables)


def _parse_python_uncached(
    exp: str,
    variables: Iterable[str] | None = None,
    *,
    recognize_constants: bool = True,
    getter: str | None = None,
) -> AST.AST:
    try:
        ptree = _get_parser("python").parse(exp)
    except lark.LarkError as e:
        new_e = exceptions.debug_python(exp, e)
        raise new_e from e
    return toast.toast(
        ptree,
        variables=variables,
        python_syntax=True,
        recognize_constants=recognize_constants,
        getter=getter,
    )


@functools.lru_cache(maxsize=256)
def _parse_python(
    exp: str,
    recognize_constants: bool = True,
    getter: str | None = None,
) -> AST.AST:
    return _parse_python_uncached(
        exp, recognize_constants=recognize_constants, getter=getter
    )


def from_python(
    exp: str,
    *,
    variables: Iterable[str] | None = None,
    recognize_constants: bool = True,
    getter: str | None = None,
) -> AST.AST:
    """Parse a Python expression.

    The expression is parsed with Python operator precedence, so ``&``, ``|``,
    ``^`` and ``~`` are bitwise (and bind tighter than comparisons), ``//``,
    ``<<`` and ``>>`` are supported, and names are case-sensitive. Python's
    logical keywords (``and``, ``or``, ``not``), chained comparisons
    (``a < b < c``) and conditional expressions (``a if c else b``) are
    rejected with hints pointing to ``&``/``|``/``~`` and ``where(c, a, b)``.

    Known NumPy functions and constants may be prefixed with ``np.`` or
    ``numpy.``, so the output of :meth:`~formulate.AST.AST.to_python` parses
    back cleanly.

    When `variables` is omitted, parsed expressions are cached by
    ``(exp, recognize_constants, getter)`` so repeated calls return the same
    immutable :class:`~formulate.AST.AST`.

    :param exp: the expression to parse.
    :param variables: optional collection of known variable names. Any bare
        name in `exp` that appears in `variables` is parsed as a variable
        rather than a named constant.
    :param recognize_constants: whether to recognize canonical constants such
        as ``pi``, ``tau``, ``inf``, ``nan`` and ``np.pi``/``np.e``. When
        ``False``, only ``True`` and ``False`` are parsed as constants.
    :param getter: optional function name (for example ``"get"``) whose single
        string-literal argument is folded directly into a variable
        :class:`~formulate.AST.Symbol`, allowing arbitrary branch names such as
        ``get('evt/P3/P3.Py')``. Calling `getter` with a non-literal argument
        or the wrong number of arguments raises ``TypeError``.
    :returns: the parsed expression, ready to be evaluated or rendered.
    :raises ParseError: if `exp` is not a valid single Python expression, or
        names something that cannot be a symbol, such as a reserved word like
        ``lambda`` or ``None``.
    :raises TypeError: if `getter` is called with the wrong number of arguments
        or a non-string-literal argument.
    :raises ValueError: if ``neg``/``negative`` or
        ``logical_and``/``logical_or``/``logical_not`` are called with the
        wrong number of arguments or with keyword arguments.
    :raises UnknownNameError: if `exp` calls an unknown ``np.``/``numpy.``
        function. Bare unknown call targets such as ``foo(x)`` are parsed as
        user function calls and resolved at evaluation time.

    .. code-block:: pycon

        >>> import formulate
        >>> formulate.from_python("abs(x) < 2.5").to_root()
        '(TMath::Abs(x) < 2.5)'
    """
    if variables is None:
        return _parse_python(exp, recognize_constants, getter)
    return _parse_python_uncached(
        exp,
        variables,
        recognize_constants=recognize_constants,
        getter=getter,
    )


def _parse_python_or_hint_root(exp: str) -> AST.AST:
    """:func:`from_python`, but suggesting ``syntax='root'`` where that parses.

    `evaluate` reads a string as Python unless told otherwise, so a ROOT cut
    such as ``a && b`` fails there, with suggestions for rewriting it in
    Python. Trying ROOT costs nothing unless Python has already failed.
    """
    try:
        return _parse_python(exp)
    except ParseError as e:
        if e.lark_error is None:
            raise
        hint = "pass syntax='root'" if _is_unambiguous_root(exp) else None
        raise exceptions.debug_python(
            exp, e.lark_error, root_hint=hint
        ) from e.lark_error


def _parse_numexpr_or_hint_root(exp: str) -> AST.AST:
    """:func:`from_numexpr`, but suggesting ``syntax='root'`` where that parses.

    When `evaluate` is called with ``syntax="numexpr"``, a ROOT cut such as
    ``a && b`` fails there, with suggestions for rewriting it in NumExpr.
    Trying ROOT costs nothing unless NumExpr has already failed.
    """
    try:
        return _parse_numexpr(exp)
    except ParseError as e:
        if e.lark_error is None:
            raise
        hint = "pass syntax='root'" if _is_unambiguous_root(exp) else None
        raise exceptions.debug_numexpr(
            exp, e.lark_error, root_hint=hint
        ) from e.lark_error


def _is_unambiguous_root(exp: str) -> bool:
    """Whether `exp` is valid ROOT, and suggesting ROOT could not mislead.

    It could wherever ROOT and Python/NumExpr read the same text differently,
    since someone who wrote for Python or NumExpr would get a different
    expression without being told:

    * ``^`` is a power in ROOT and XOR in Python and NumExpr.
    * ``&`` and ``|`` bind looser than a comparison in ROOT, as in C++, and
      tighter in Python and NumExpr, so ROOT reads ``a & b == 0`` as
      ``a & (b == 0)``.
    * Python and NumExpr refuse a chained comparison such as ``a < x < b``,
      and ROOT reads it as ``(a < x) < b``, which is not what it means in
      Python.

    The last two show up in the parsed expression as an operation one of
    whose operands is a comparison, so they are held back whether or not the
    comparison was parenthesized; the hint is only a convenience.
    """
    if "^" in exp:
        return False
    try:
        ast = from_root(exp)
    except (SyntaxError, ValueError):
        return False
    return not any(
        isinstance(node, AST.BinaryOperator)
        and node.operator in _COMPARISONS | {"bitand", "bitor"}
        and any(
            getattr(child, "operator", None) in _COMPARISONS
            for child in (node.left, node.right)
        )
        for node in ast.walk()
    )


def evaluate(
    expression: str | AST.AST,
    variables: Any = None,  # noqa: ANN401
    *,
    syntax: Literal["python", "numexpr", "root"] = "python",
    engine: Literal["python", "numexpr"] = "python",
    functions: Mapping[str, Callable[..., Any]] | None = None,
) -> Any:  # noqa: ANN401
    """Compute an expression on arrays.

    The first axis of every array is the entries: ``Sum$``, ``Min$`` and the
    other reductions give one value per entry, as in ROOT, and ROOT syntax's
    ``arr[i]`` picks a position within every entry. The default ``"python"`` engine
    dispatches through Python's :mod:`operator` module and NumPy ufuncs with
    native Python/NumPy typing, preserving containers such as pandas
    ``Series`` and NumPy object arrays. In ROOT syntax, integers become
    ``float64`` and booleans become ``float32`` in arithmetic and function
    arguments (except ``Length$``), via :class:`~formulate.AST.ToFloat`, so
    ``(a > 1) + (b > 1)`` counts passed cuts, ``u - 1`` of an unsigned ``0``
    is ``-1``, and ``n ** -1`` is a fraction. The ``"numexpr"`` engine uses
    NumExpr's own typing and rules.
    :doc:`/guide/evaluation` describes all of this, and :ref:`issues-engines`
    where the engines differ.

    :param expression: the expression, either as a string, which is parsed
        according to `syntax`, or as already returned by :func:`from_python`,
        :func:`from_numexpr` or :func:`from_root`.
    :param variables: what each variable in the expression is bound to:
        anything that can be indexed by name, such as a ``dict`` of arrays, an
        awkward record array, a NumPy structured array, or a lazy
        :class:`~collections.abc.Mapping`. Formulate only calls
        ``__contains__`` and ``__getitem__`` on `variables`, and only for the
        variable names (and bare constant names) the expression actually
        needs — it never iterates over `variables` or calls ``len()`` on it.
        A dotted name such as ``jet.pt`` is looked up as one key, or failing
        that as ``pt`` within ``jet``; see :ref:`evaluation-variables`.
        Nothing is read from the calling scope, so it may be omitted only when
        the expression has no variables.
    :param syntax: the language a string `expression` is written in:
        ``"python"`` (the default), ``"numexpr"`` or ``"root"``. It matters:
        ``a^b`` is XOR in Python and NumExpr and a power in ROOT, ``x[0]`` is
        the first entry in Python and the first element of every entry in ROOT
        (see :ref:`issues-python-vs-root-indexing`), and ROOT syntax computes
        arithmetic and function arguments (except ``Length$``) in floating
        point. Ignored when `expression` is already parsed.
    :param engine: what computes the result. ``"python"`` (the default)
        dispatches through Python operators and NumPy ufuncs with native
        Python/NumPy types and containers, and supports the most. ``"numexpr"``
        passes the expression to NumExpr, which is faster on large flat arrays,
        uses NumExpr's types, and accepts only what :meth:`AST.to_numexpr` can
        render, with a reduction only as the outermost operation. Both work on
        NumPy and awkward arrays, jagged ones included.
    :param functions: optional mapping of user-defined functions for
        ``engine="python"``. In Python syntax, bare call targets are resolved
        in `functions` first (accepting any Python spelling such as ``atan2``
        or ``minimum``, replacing built-ins and skipping built-in arity and
        keyword checks so arbitrary positional and keyword arguments are
        accepted), then in formulate's built-ins, otherwise raising
        :class:`UnknownNameError`. Calls in ROOT or NumExpr syntax, and calls
        written with an explicit ``np.``/``numpy.`` prefix, are never
        replaced. Bare names resolve in `variables`, then `functions`, then
        (only when passed directly as an argument to a user function, e.g.
        ``apply(sqrt, x)``) built-in functions, then constants.
    :returns: the computed value (an array, scalar, ``Series``, or a tuple for
        ROOT's ``a:b``). A bare variable is returned untouched by the
        ``"python"`` engine; the ``"numexpr"`` engine returns a
        zero-dimensional NumPy array for scalar results.
    :raises ParseError: if a string `expression` is not valid `syntax`. If
        it is not valid Python (or NumExpr) but is valid ROOT, such as
        ``a && b``, the message suggests ``syntax='root'``.
    :raises NameError: if a variable is missing from `variables`. Every
        missing name is listed.
    :raises UnknownNameError: if a call target is not found in `functions` or
        formulate's built-ins.
    :raises AttributeError: if attribute access targets a private (``_``),
        unsafe, callable, or missing attribute.
    :raises ValueError: if the engine cannot compute the expression, a
        function gets the wrong number of arguments, a bare constant name in
        ROOT/NumExpr syntax is also in `variables`, or `syntax` or `engine`
        is unknown.
    :raises IndexError: if ``arr[i]`` reaches past the end of a NumPy array,
        or ``arr`` has no axis to index besides the entries, as a 1-D array
        does. Past the end of an awkward entry, the value is missing instead.
    :raises TypeError: if an operation is not defined for the types it is
        given, or if a value is a NumPy array of Python objects (which is how
        uproot's ``library="np"`` gives a jagged branch) in the ``"numexpr"``
        engine, or in reductions, ``Length$``, or indexing in the ``"python"``
        engine.
    :raises NotImplementedError: with the ``"numexpr"`` engine, if NumExpr
        has no implementation of an operation for the types it is given.
    :raises ModuleNotFoundError: if the engine's library is not installed;
        ``pip install formulate[numpy]`` or ``formulate[numexpr]`` adds it.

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
        if syntax == "python":
            expression = _parse_python_or_hint_root(expression)
        elif syntax == "numexpr":
            expression = _parse_numexpr_or_hint_root(expression)
        else:
            expression = from_root(expression)
    elif not isinstance(expression, AST.AST):
        msg = (
            f"The expression must be a string or a parsed expression, not "
            f"{type(expression).__name__}."
        )
        raise TypeError(msg)
    return expression.evaluate(variables, engine=engine, functions=functions)
