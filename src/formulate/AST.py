# Licensed under a 3-clause BSD style license, see LICENSE.

"""The backend-neutral expression tree and the serializers that render it.

:func:`formulate.from_python`, :func:`formulate.from_numexpr` and
:func:`formulate.from_root` all return an :class:`AST`. Its node types
(:class:`Literal`, :class:`Symbol`,
:class:`UnaryOperator`, :class:`BinaryOperator`, :class:`Matrix`,
:class:`Attribute`, :class:`Subscript`, :class:`Slice`,
:class:`Call` and :class:`ToFloat`) are frozen dataclasses that hold *canonical* names rather than
any one language's spelling: ``TMath::ATan2`` and ``arctan2`` both parse to
``Call(function="arctan2", ...)``. Where two languages spell *different*
operations alike, the tree keeps them apart: ROOT's logical ``&&`` parses to
``BinaryOperator(operator="and", ...)`` and NumExpr's bitwise ``&`` to
``BinaryOperator(operator="bitand", ...)``.

Rendering that tree back out is the job of :meth:`AST.to_root`,
:meth:`AST.to_numexpr` and :meth:`AST.to_python`. Each looks its node up in the
tables in :mod:`formulate.identifiers`; a name that is missing from a table is
how "this construct has no faithful equivalent here" is expressed, and raises
``ValueError`` rather than emitting something subtly different.
"""

import functools
import typing
from abc import ABCMeta, abstractmethod
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from keyword import iskeyword
from typing import Any

from ordered_set import OrderedSet

from ._evaluation import _Evaluator
from ._evaluation import evaluate as _evaluate
from ._traversal import fold
from .exceptions import UnknownNameError
from .identifiers import (
    ARITIES,
    CONSTANTS,
    FUNCTION_DISPLAY_NAMES,
    FUNCTIONS,
    KEYWORD_ARGUMENTS,
    NUMEXPR_CONSTANTS,
    NUMEXPR_FUNCTIONS,
    NUMEXPR_OPERATOR_SYMBOLS,
    OPERATOR_DISPLAY_NAMES,
    PYTHON_BINARY_FUNCTIONS,
    PYTHON_CONSTANTS,
    PYTHON_FUNCTIONS,
    PYTHON_OPERATOR_SYMBOLS,
    PYTHON_UNARY_FUNCTIONS,
    ROOT_CONSTANTS,
    ROOT_FUNCTIONS,
    ROOT_OPERATOR_SYMBOLS,
    _encode_name,
)


@dataclass(frozen=True, slots=True)
class _Backend:
    name: str
    operator_symbols: dict[str, str]
    functions: dict[str, Any]
    constants: dict[str, Any]
    function_prefix: str = ""
    pow_as_operator: bool = False
    single_arg_round: bool = False
    unparenthesized_ops: frozenset[str] = frozenset()
    # Operators written as a function call instead of a symbol, mapped to the
    # function name. Take precedence over operator_symbols.
    unary_functions: dict[str, str] = field(default_factory=dict)
    binary_functions: dict[str, str] = field(default_factory=dict)
    # None = forbidden, "root" = x[i][j], "python" = x[:, i, j]: ROOT's
    # indices select within every entry, so Python keeps the entry axis whole.
    index_format: str | None = "python"
    # Whether a name this backend cannot spell is hex-encoded rather than
    # emitted as written. See `_encode_name`.
    encode_invalid_names: bool = False
    # Whether a dotted name is emitted as attribute access, which needs every
    # part of it to be an identifier: `header_0.30_cc_asy_PT` cannot be.
    attribute_names: bool = False
    # Whether string literals can be rendered by this backend.
    string_literals: bool = False
    # Whether Python subscript/slice indexing can be rendered by this backend.
    subscripts: bool = False
    # Whether keyword arguments can be rendered by this backend.
    keyword_arguments: bool = False
    # Whether unknown user functions can be rendered verbatim by this backend.
    user_functions: bool = False
    # What to write for each variable instead of its name, if anything. The
    # NumExpr engine passes every variable under a generated name, so that
    # nothing it writes can collide with another variable or with a NumExpr
    # function, whatever the variables are called.
    names: Mapping[str, str] | None = None


_NUMEXPR = _Backend(
    name="NumExpr",
    operator_symbols=NUMEXPR_OPERATOR_SYMBOLS,
    functions=NUMEXPR_FUNCTIONS,
    constants=NUMEXPR_CONSTANTS,
    pow_as_operator=True,
    single_arg_round=True,
    index_format=None,
    encode_invalid_names=True,
)

_ROOT = _Backend(
    name="ROOT",
    operator_symbols=ROOT_OPERATOR_SYMBOLS,
    functions=ROOT_FUNCTIONS,
    constants=ROOT_CONSTANTS,
    unparenthesized_ops=frozenset({":"}),
    index_format="root",
)

_PYTHON = _Backend(
    name="Python",
    operator_symbols=PYTHON_OPERATOR_SYMBOLS,
    functions=PYTHON_FUNCTIONS,
    constants=PYTHON_CONSTANTS,
    function_prefix="np.",
    unparenthesized_ops=frozenset({","}),
    unary_functions=PYTHON_UNARY_FUNCTIONS,
    binary_functions=PYTHON_BINARY_FUNCTIONS,
    attribute_names=True,
    string_literals=True,
    subscripts=True,
    keyword_arguments=True,
    user_functions=True,
)


def _is_valid_symbol_name(name: str) -> bool:
    """Whether `name` can be written as a bare (possibly dotted) symbol.

    Only the first part has to start like an identifier: ROOT reads
    ``header_0.30_cc_asy_PT`` as one branch name, as written.
    """
    first, *rest = name.split(".")
    return (
        first.isidentifier()
        and not iskeyword(first)
        and all(
            bool(part) and f"_{part}".isidentifier() and not iskeyword(part)
            for part in rest
        )
    )


def _unsupported_operator(operator: str, backend: _Backend) -> str:
    """The message for an operator `backend` cannot spell."""
    display = OPERATOR_DISPLAY_NAMES.get(operator, f'"{operator}"')
    return f"Operator {display} is not supported in {backend.name}."


class AST(metaclass=ABCMeta):
    """Base class of every expression node.

    Instances are produced by :func:`formulate.from_python`,
    :func:`formulate.from_numexpr` and :func:`formulate.from_root`, not
    constructed directly, and are
    immutable: converting an expression never modifies it, so one parsed
    expression can be rendered to as many backends as needed.

    ``str(node)`` gives a language-independent view of the tree in canonical
    names (``add(x, pow(y, 2))``), which is useful when debugging a conversion;
    use the ``to_*`` methods to get something an engine will accept.

    Nodes are deliberately neither comparable nor hashable. ``==`` and
    ``hash()`` both raise ``TypeError``; see :meth:`__eq__`.
    """

    # The node types are all slotted dataclasses, but a slotted class inheriting
    # from an unslotted one still gets a __dict__, which would undo that for
    # every node in the tree.
    __slots__ = ()

    @abstractmethod
    def _children(self) -> Sequence["AST"]: ...  # pragma: no cover

    @abstractmethod
    def _format(self, *parts: str) -> str: ...  # pragma: no cover

    @abstractmethod
    def _serializer(
        self, backend: _Backend
    ) -> Callable[..., str]: ...  # pragma: no cover

    @abstractmethod
    def _evaluator(
        self, evaluator: _Evaluator
    ) -> Callable[..., Any]: ...  # pragma: no cover

    def __eq__(self, other: object) -> bool:
        """Always raise: expression equality is not something this package answers.

        Structural equality is easy to provide and wrong often enough to
        mislead. It would report ``a + b`` and ``b + a`` as different
        expressions, along with ``x * 1`` and ``x``, ``(a + b) + c`` and
        ``a + (b + c)``, and any spelling of a constant that is not the one
        that happened to be parsed. Deciding those properly is computer
        algebra, which is a long way outside what a syntax translator can
        promise.

        Comparing the serializations is well defined and is what the tests in
        this package do: ``str(node)`` for the canonical form, or one of the
        ``to_*`` renderings for a particular language. Those are deterministic
        and fully parenthesized, so equal strings mean identically shaped
        trees -- the honest version of what a structural ``==`` would have
        said.
        """
        msg = (
            "AST nodes cannot be compared. Equality would have to choose "
            "between a structural answer, which calls 'a + b' and 'b + a' "
            "different, and a semantic one, which is out of scope for this "
            "package. Compare str(node), or node.to_root() / .to_numexpr() / "
            ".to_python(), all of which are canonical."
        )
        raise TypeError(msg)

    # Unhashable for the same reason: a hash has to agree with an equality that
    # does not exist. `None` rather than a raising method so that the object is
    # honestly not Hashable, as `isinstance(node, Hashable)` reports.
    __hash__ = None

    def walk(self) -> Iterator["AST"]:
        """Yield every node in the tree, parents first and left to right.

        The traversal is iterative, so it handles arbitrarily deep trees
        without hitting Python's recursion limit. Leaves come out in the
        order they appear in the expression, which is the order
        :attr:`variables`, :attr:`named_constants`, :attr:`unnamed_constants`
        and :attr:`functions` report them in.
        """
        stack: list[AST] = [self]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(node._children()))

    def __str__(self) -> str:
        return fold(self, lambda node: (node._children(), node._format))

    def _to_backend(self, backend: _Backend) -> str:
        return fold(self, lambda node: (node._children(), node._serializer(backend)))

    def to_numexpr(self) -> str:
        """Render the expression as NumExpr source.

        Named constants have no NumExpr spelling and are substituted by their
        numeric value, so ``pi`` comes back as ``3.141592653589793``.

        NumExpr cannot read a name with a dot in it, so a dotted name such as
        ROOT's ``branch.leaf`` is hex-encoded, to ``branch_2e_leaf``; see
        :ref:`issues-dotted-names`.

        :raises ValueError: if the expression uses a construct NumExpr has no
            equivalent for, such as array indexing, ``inf``, or the
            element-wise ``TMath::Min``/``TMath::Max``, or if it uses both a
            dotted name and a name spelled like its encoding, such as
            ``branch.leaf`` and ``branch_2e_leaf``, which NumExpr could not
            tell apart.

        .. code-block:: pycon

            >>> import formulate
            >>> formulate.from_root("TMath::Sqrt(x**2 + y**2)").to_numexpr()
            'sqrt(((x ** 2) + (y ** 2)))'
        """
        source = self._to_backend(_NUMEXPR)
        names = self.variables
        for name in names:
            if "." in name and (encoded := _encode_name(name)) in names:
                msg = (
                    f'The names "{name}" and "{encoded}" would both be written '
                    f'as "{encoded}" in NumExpr. Rename one of them, or use '
                    f"formulate.evaluate, which keeps them apart."
                )
                raise ValueError(msg)
        return source

    def _to_numexpr_with_names(self, names: Mapping[str, str]) -> str:
        """NumExpr source in which each variable is written as `names` says."""
        return self._to_backend(replace(_NUMEXPR, names=names))

    def to_root(self) -> str:
        """Render the expression as a ROOT ``TTreeFormula`` string.

        :raises ValueError: if the expression uses a construct ROOT has no
            equivalent for, such as ``^`` used as XOR, the bitwise ``~``, or
            NumExpr's ``where``.

        .. code-block:: pycon

            >>> import formulate
            >>> formulate.from_numexpr("sqrt(x**2 + y**2)").to_root()
            'TMath::Sqrt(((x ** 2) + (y ** 2)))'
        """
        return self._to_backend(_ROOT)

    def to_python(self) -> str:
        """Render the expression as plain Python, using NumPy for functions.

        Function names are emitted with an ``np.`` prefix, so the result is
        meant to be evaluated somewhere NumPy is imported as ``np``. The output
        can also be parsed back with :func:`formulate.from_python`.

        :raises ValueError: if the expression uses a construct with no NumPy
            equivalent that can be written as a single name, such as NumExpr's
            ``contains``, or a variable name that is not a valid Python
            identifier or attribute access, such as ``header_0.30_cc_asy_PT``
            or a non-identifier name from ``getter=``.

        .. code-block:: pycon

            >>> import formulate
            >>> formulate.from_root("TMath::Sqrt(x**2 + y**2)").to_python()
            'np.sqrt(((x ** 2) + (y ** 2)))'
        """
        return self._to_backend(_PYTHON)

    # Any: variables is duck-typed (dict, awkward or structured array), and
    # the result is whatever array type those inputs produce.
    def evaluate(
        self,
        variables: Any = None,  # noqa: ANN401
        *,
        engine: typing.Literal["python", "numexpr"] = "python",
        functions: Mapping[str, Callable[..., Any]] | None = None,
    ) -> Any:  # noqa: ANN401
        """Compute the expression on arrays.

        This is :func:`formulate.evaluate` for an expression that has already
        been parsed, which is worth doing when the same expression is computed
        on many batches of data; see there for the parameters (including the
        mapping contract on `variables` and user-supplied `functions`), the
        result and the errors.

        .. code-block:: pycon

            >>> import formulate
            >>> import numpy as np
            >>> expression = formulate.from_root("TMath::Sqrt(x**2 + y**2)")
            >>> expression.evaluate({"x": np.array([3.0]), "y": np.array([4.0])})
            array([5.])
        """
        return _evaluate(self, variables, engine, functions=functions)

    @property
    def variables(self) -> OrderedSet[str]:
        """The names the expression reads, in order of first appearance.

        Named constants are excluded; see :attr:`named_constants`. For a
        ``TTree`` expression this is the set of branches that have to be read.

        .. code-block:: pycon

            >>> import formulate
            >>> list(formulate.from_root("x + TMath::Pi() * y").variables)
            ['x', 'y']
        """
        return OrderedSet(
            node.name
            for node in self.walk()
            if isinstance(node, Symbol) and not node.is_constant
        )

    @property
    def named_constants(self) -> OrderedSet[str]:
        """The constants the expression names, in order of first appearance.

        Names are canonical rather than as written, so both ``TMath::E()`` and
        ``e_num`` report as ``exp1``.

        .. code-block:: pycon

            >>> import formulate
            >>> list(formulate.from_root("x + TMath::Pi() * y").named_constants)
            ['pi']
        """
        return OrderedSet(
            node.name
            for node in self.walk()
            if isinstance(node, Symbol) and node.is_constant
        )

    @property
    def unnamed_constants(self) -> OrderedSet[int | float | str]:
        """The numeric and string literals in the expression, in order of first appearance.

        .. code-block:: pycon

            >>> import formulate
            >>> list(formulate.from_root("2 * x + 1.5").unnamed_constants)
            [2, 1.5]
        """
        return OrderedSet(
            node.value for node in self.walk() if isinstance(node, Literal)
        )

    @property
    def functions(self) -> OrderedSet[str]:
        """The functions the expression calls, in order of first appearance.

        Names are canonical rather than as written, so ``TMath::ATan2`` and
        ``atan2`` both report as ``arctan2``. A function with both a scalar
        ``TMath::`` form and a per-entry ``$`` form reports the scalar one
        under an internal name nobody writes, such as ``tmath_min`` for
        ``TMath::Min`` (``Min$`` is ``min``);
        :data:`formulate.identifiers.FUNCTION_DISPLAY_NAMES` maps these to
        how they are written.

        .. code-block:: pycon

            >>> import formulate
            >>> list(formulate.from_root("TMath::Sqrt(x**2 + TMath::Abs(y))").functions)
            ['sqrt', 'abs']
        """
        return OrderedSet(
            node.function for node in self.walk() if isinstance(node, Call)
        )


@dataclass(frozen=True, slots=True, eq=False)
class Literal(AST):
    """A literal written out in the expression text, such as ``2``, ``1.5``, or ``'abc'``."""

    value: int | float | str

    def _children(self) -> Sequence[AST]:
        return ()

    def _format(self, *_parts: str) -> str:
        return repr(self.value) if isinstance(self.value, str) else str(self.value)

    def _serializer(self, backend: _Backend) -> Callable[..., str]:
        if isinstance(self.value, str) and not backend.string_literals:
            msg = f"String literals are not supported in {backend.name}."
            raise ValueError(msg)
        text = repr(self.value)
        return lambda: text

    def _evaluator(self, evaluator: _Evaluator) -> Callable[..., Any]:
        del evaluator
        value = self.value
        return lambda: value


@dataclass(frozen=True, slots=True, eq=False)
class Symbol(AST):
    """A value referred to by name: a variable, or a named constant.

    Constants are held under their canonical name (``pi``, ``exp1``) with
    ``is_constant=True``; every other symbol is a variable with
    ``is_constant=False``. A variable may share a name with a constant in
    :data:`formulate.identifiers.CONSTANTS` when that name was listed in
    ``variables`` when parsing.

    ``bare_name`` is the identifier a constant was written as, if it was
    written as a bare name (``tau`` or ``twopi`` for ``tau``), and None if it
    was written as a call such as ``TMath::TwoPi()``, or is a variable. It
    records only whether the constant could have been meant as a variable of
    that name, which :func:`formulate.evaluate` refuses to guess; nothing
    else reads it, and every rendering uses the canonical name.
    """

    name: str
    bare_name: str | None = field(default=None, repr=False, kw_only=True)
    is_constant: bool = field(default=False, repr=False, kw_only=True)
    shadowable: bool = field(default=False, repr=False, kw_only=True)

    def __init__(
        self,
        name: str,
        *,
        bare_name: str | None = None,
        is_constant: bool | None = None,
        shadowable: bool = False,
    ) -> None:
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "bare_name", bare_name)
        object.__setattr__(
            self,
            "is_constant",
            name in CONSTANTS if is_constant is None else is_constant,
        )
        object.__setattr__(self, "shadowable", shadowable)

    def __repr__(self) -> str:
        # A variable that shares a constant's name prints and renders like
        # the constant, so the repr is the one place to tell them apart.
        if not self.is_constant and self.name in CONSTANTS:
            return f"Symbol(name={self.name!r}, is_constant=False)"
        return f"Symbol(name={self.name!r})"

    def _children(self) -> Sequence[AST]:
        return ()

    def _format(self, *_parts: str) -> str:
        return self.name

    def _serializer(self, backend: _Backend) -> Callable[..., str]:
        text = self.name
        if self.is_constant:
            if (
                self.shadowable
                and self.bare_name is not None
                and backend.names is not None
                and self.bare_name in backend.names
            ):
                text = backend.names[self.bare_name]
                return lambda: text
            const = backend.constants.get(self.name)
            if const is None:
                msg = f'Constant "{self.name}" is not supported in {backend.name}.'
                raise ValueError(msg)
            text = str(const)
            if isinstance(const, (bool, int, float)) and const < 0:
                # A bare negative number is not an atom: ** binds tighter than
                # unary minus, so the sign would escape the exponent and
                # ``eminus ** 2`` would come out negative.
                text = f"({text})"
        elif backend.names is not None:
            text = backend.names[self.name]
        elif not _is_valid_symbol_name(self.name):
            msg = f'The name "{self.name}" cannot be written in {backend.name}.'
            raise ValueError(msg)
        elif "." in self.name:
            if backend.encode_invalid_names:
                text = _encode_name(self.name)
            elif backend.attribute_names and not all(
                part.isidentifier() for part in self.name.split(".")
            ):
                msg = (
                    f'The name "{self.name}" cannot be written in '
                    f"{backend.name}, where a dot is attribute access."
                )
                raise ValueError(msg)
        return lambda: text

    def _evaluator(self, evaluator: _Evaluator) -> Callable[..., Any]:
        # Every constant has a value in every engine, and every variable was
        # bound before evaluation started, so neither lookup can miss.
        if self.is_constant:
            if (
                self.shadowable
                and self.bare_name is not None
                and self.bare_name in evaluator.values
            ):
                value = evaluator.values[self.bare_name]
            else:
                value = evaluator.constants[self.name]
        else:
            value = evaluator.values[self.name]
        return lambda: value


@dataclass(frozen=True, slots=True, eq=False)
class UnaryOperator(AST):
    """An operation with a single operand.

    ``operator`` is one of the canonical names in
    :data:`formulate.identifiers.UNARY_OPERATORS`: ``"pos"``, ``"neg"``,
    ``"inv"`` for ROOT's logical NOT ``!``, or ``"bitnot"`` for Python and
    NumExpr's bitwise inversion ``~``.
    """

    operator: str
    operand: AST

    def _children(self) -> Sequence[AST]:
        return (self.operand,)

    def _format(self, *parts: str) -> str:
        return f"{self.operator}({parts[0]})"

    def _serializer(self, backend: _Backend) -> Callable[..., str]:
        if (function := backend.unary_functions.get(self.operator)) is not None:
            name = f"{backend.function_prefix}{function}"
            return lambda operand: f"{name}({operand})"
        symbol = backend.operator_symbols.get(self.operator)
        if symbol is None:
            raise ValueError(_unsupported_operator(self.operator, backend))
        return lambda operand: f"({symbol}{operand})"

    def _evaluator(self, evaluator: _Evaluator) -> Callable[..., Any]:
        # Every engine implements every operator.
        return evaluator.operators[self.operator]


@dataclass(frozen=True, slots=True, eq=False)
class BinaryOperator(AST):
    """An operation with two operands.

    ``operator`` is one of the canonical names in
    :data:`formulate.identifiers.BINARY_OPERATORS` — ``"add"``, ``"lt"``,
    ``"and"``, ``"bitand"`` and so on — never a backend's spelling of it.
    """

    operator: str
    left: AST
    right: AST

    def _children(self) -> Sequence[AST]:
        return (self.left, self.right)

    def _format(self, *parts: str) -> str:
        return f"{self.operator}({parts[0]}, {parts[1]})"

    def _serializer(self, backend: _Backend) -> Callable[..., str]:
        if (function := backend.binary_functions.get(self.operator)) is not None:
            name = f"{backend.function_prefix}{function}"
            return lambda left, right: f"{name}({left}, {right})"
        symbol = backend.operator_symbols.get(self.operator)
        if symbol is None:
            raise ValueError(_unsupported_operator(self.operator, backend))
        # A comma is punctuation rather than an operator: it hugs the operand on
        # its left, so it renders as ``x, y`` and not as ``x , y``.
        separator = f"{symbol} " if symbol == "," else f" {symbol} "
        if symbol in backend.unparenthesized_ops:
            return lambda left, right: f"{left}{separator}{right}"
        return lambda left, right: f"({left}{separator}{right})"

    def _evaluator(self, evaluator: _Evaluator) -> Callable[..., Any]:
        if self.operator == "multi_out":
            # ROOT's `a:b:c` is several results rather than an operation, and
            # the grammar nests it to the left, so a chain becomes one flat
            # tuple instead of pairs inside pairs.
            if getattr(self.left, "operator", None) == "multi_out":
                return lambda outputs, right: (*outputs, right)
            return lambda left, right: (left, right)
        # Every engine implements every operator.
        return evaluator.operators[self.operator]


@dataclass(frozen=True, slots=True, eq=False)
class ToFloat(AST):
    """A number read as a floating-point one, as ROOT reads every number.

    ``TTreeFormula`` computes in ``double``, so in ROOT ``(a > 1) + (b > 1)``
    counts, ``u - 1`` of an unsigned ``0`` is ``-1`` and ``n^-1`` of an integer
    is a fraction. :func:`formulate.from_root` wraps each operand of an
    arithmetic operator, and each argument of a function, that could be an
    integer or a boolean -- a variable, ``true`` or ``false``, an index, a
    comparison, a logical or bitwise operation, or ``Length$`` -- in this
    node, and evaluation turns integers into ``float64`` and booleans into
    ``float32``. Floats keep their own type, so a ``float32`` branch stays
    ``float32``, and integer literals are left alone: they take the type of
    what they are combined with, so an expression of literals alone, such as
    ``abs(-1)^-1``, follows NumPy's integer rules.

    It is shown in ``str()`` as ``tofloat(...)``, so a tree parsed from ROOT
    and one parsed from NumExpr that would evaluate differently also look
    different. Every language this renders to already reads the operand as
    it should, so the ``to_*`` methods render the operand alone.
    """

    operand: AST

    def _children(self) -> Sequence[AST]:
        return (self.operand,)

    def _format(self, *parts: str) -> str:
        return f"tofloat({parts[0]})"

    def _serializer(self, backend: _Backend) -> Callable[..., str]:
        del backend
        return lambda operand: operand

    def _evaluator(self, evaluator: _Evaluator) -> Callable[..., Any]:
        return evaluator.to_float


def _is_integer_literal(node: AST) -> typing.TypeGuard[Literal]:
    """Whether `node` is a literal integer, as an index must be."""
    return isinstance(node, Literal) and isinstance(node.value, int)


@dataclass(frozen=True, slots=True, eq=False)
class Matrix(AST):
    """An indexed access, ``var[i]`` or ``var[i][j]``.

    ROOT writes one bracket pair per index and Python writes a single
    comma-separated one, so the same node renders as ``arr[1][2]`` for ROOT and
    ``arr[:, 1, 2]`` for Python: ROOT's indices select within every entry, so
    the Python spelling keeps the entry axis whole with a leading ``:``. (Read
    back with :func:`~formulate.from_python`, that is a
    :class:`Subscript`.) NumExpr has no indexing at all and rejects it.
    """

    var: AST
    indices: tuple[AST, ...]

    def _children(self) -> Sequence[AST]:
        return (self.var, *self.indices)

    def _format(self, *parts: str) -> str:
        var_str, *indices = parts
        return f"{var_str}[{', '.join(indices)}]"

    def _serializer(self, backend: _Backend) -> Callable[..., str]:
        if backend.index_format is None:
            msg = f"Matrix operations are forbidden in {backend.name}."
            raise ValueError(msg)
        root_style = backend.index_format == "root"
        if not root_style:
            # `x[:, n]` with an array `n` is NumPy's outer indexing, every
            # entry by every index, not one element per entry as in ROOT.
            self._check_fixed_indices(backend.name)

        def build(var_str: str, *indices: str) -> str:
            if root_style:
                return var_str + "".join(f"[{elem}]" for elem in indices)
            return var_str + "[:, " + ", ".join(indices) + "]"

        return build

    def _check_fixed_indices(self, where: str) -> None:
        """Raise unless every index is a non-negative integer literal."""
        # An index that varies from entry to entry, such as ROOT's
        # `arr[n - 1]`, selects a different element in every row, which plain
        # indexing cannot express; only fixed positions are supported.
        for index in self.indices:
            if (
                isinstance(index, Literal)
                and isinstance(index.value, int)
                and index.value >= 0
            ):
                continue
            # Only ROOT can index, so its spelling is the one written, without
            # the parentheses ROOT renders every operator in. Anything else,
            # such as `(x + 1)[0]`, can start with one that does not enclose
            # all of it.
            written = index.to_root()
            if isinstance(index, (UnaryOperator, BinaryOperator)):
                written = written[1:-1]
            # The parser reads `-1` as a negation of `1`, but a literal built
            # directly can be negative too.
            if _is_integer_literal(index) or (
                isinstance(index, UnaryOperator)
                and index.operator == "neg"
                and _is_integer_literal(index.operand)
            ):
                written = f"{written}; negative indices are not supported"
            msg = (
                f"Only non-negative integer literals can be used as indices in "
                f"{where}, not {written}."
            )
            raise ValueError(msg)

    def _evaluator(self, evaluator: _Evaluator) -> Callable[..., Any]:
        self._check_fixed_indices(evaluator.name)
        # The node itself, for the error to name what was being indexed.
        return functools.partial(evaluator.index, self)


@dataclass(frozen=True, slots=True, eq=False)
class Attribute(AST):
    """An attribute access on a computed expression, such as ``(x + y).real``.

    Dotted variable names such as ``jet.pt`` stay a single :class:`Symbol`;
    ``Attribute`` is produced only for postfix ``.attr`` on a non-bare
    expression (including parenthesized ``(x).real``). An ``Attribute`` can
    never be a call target, and evaluation reads it through a guarded lookup
    that refuses private/unsafe names and callable attributes.
    """

    value: AST
    attr: str

    def _children(self) -> Sequence[AST]:
        return (self.value,)

    def _format(self, *parts: str) -> str:
        return f"{parts[0]}.{self.attr}"

    def _serializer(self, backend: _Backend) -> Callable[..., str]:
        if not backend.attribute_names:
            msg = f"Attribute access is not supported in {backend.name}."
            raise ValueError(msg)
        attr = self.attr
        if isinstance(self.value, (Symbol, Literal)):
            return lambda value: f"({value}).{attr}"
        return lambda value: f"{value}.{attr}"

    def _evaluator(self, evaluator: _Evaluator) -> Callable[..., Any]:
        return functools.partial(evaluator.getattr, self.attr)


@dataclass(frozen=True, slots=True, eq=False)
class Slice(AST):
    """A slice inside a Python subscript, such as ``1:5`` or ``::-1``."""

    start: AST | None = None
    stop: AST | None = None
    step: AST | None = None

    def _children(self) -> Sequence[AST]:
        return tuple(
            part for part in (self.start, self.stop, self.step) if part is not None
        )

    def _format(self, *parts: str) -> str:
        it = iter(parts)
        start = "" if self.start is None else next(it)
        stop = "" if self.stop is None else next(it)
        if self.step is None:
            return f"{start}:{stop}"
        return f"{start}:{stop}:{next(it)}"

    def _serializer(self, backend: _Backend) -> Callable[..., str]:
        if not backend.subscripts:
            msg = f"Slicing is not supported in {backend.name}."
            raise ValueError(msg)
        return self._format

    def _evaluator(self, evaluator: _Evaluator) -> Callable[..., Any]:
        del evaluator
        has_start = self.start is not None
        has_stop = self.stop is not None
        has_step = self.step is not None

        def build(*parts: object) -> slice:
            it = iter(parts)
            start = next(it) if has_start else None
            stop = next(it) if has_stop else None
            step = next(it) if has_step else None
            return slice(start, stop, step)

        return build


@dataclass(frozen=True, slots=True, eq=False)
class Subscript(AST):
    """A Python subscript operation, such as ``x[0]``, ``x[1:5]``, or ``x[:, 0]``.

    Unlike :class:`Matrix` (which represents ROOT's per-entry indexing),
    ``Subscript`` evaluates directly via Python's :func:`operator.getitem`.
    """

    value: AST
    indices: tuple[AST, ...]

    def _children(self) -> Sequence[AST]:
        return (self.value, *self.indices)

    def _format(self, *parts: str) -> str:
        value_str, *indices = parts
        return f"{value_str}[{', '.join(indices)}]"

    def _serializer(self, backend: _Backend) -> Callable[..., str]:
        if not backend.subscripts:
            msg = f"Subscript indexing is not supported in {backend.name}."
            raise ValueError(msg)
        return self._format

    def _evaluator(self, evaluator: _Evaluator) -> Callable[..., Any]:
        return evaluator.subscript


@dataclass(frozen=True, slots=True, eq=False)
class Call(AST):
    """A function applied to zero or more positional and keyword arguments.

    ``function`` is a canonical name from
    :data:`formulate.identifiers.FUNCTIONS` (or a user-defined function name
    in Python syntax), which is what makes ``TMath::ATan2``, ``atan2`` and
    ``arctan2`` the same node.

    ``user_defined`` marks a Python-syntax call to a name formulate does not
    know as a built-in, which only ``functions=`` can supply when evaluating.
    It is what keeps a user's ``length(x)`` from becoming ROOT's ``Length$``
    just because ``length`` is also one of formulate's internal names. A
    function name outside ``FUNCTIONS`` is user-defined either way.

    ``replaceable`` marks a built-in that ``functions=`` can replace when
    evaluating: only a Python-syntax call written as a bare name, such as
    ``sqrt(x)``. One written ``np.sqrt(x)``, or ``TMath::Sqrt(x)`` in ROOT
    syntax, always means formulate's built-in.
    """

    function: str
    arguments: tuple[AST, ...]
    keywords: tuple[tuple[str, AST], ...] = ()
    user_defined: bool = field(default=False, repr=False, kw_only=True)
    replaceable: bool = field(default=False, repr=False, kw_only=True)

    @property
    def _is_user_defined(self) -> bool:
        return self.user_defined or self.function not in FUNCTIONS

    def _user_function(
        self, user_functions: Mapping[str, Callable[..., Any]]
    ) -> Callable[..., Any] | None:
        """The function from ``functions=`` this call runs, or None for a built-in."""
        if self._is_user_defined or self.replaceable:
            return user_functions.get(self.function)
        return None

    def _check_keywords(self) -> None:
        """Raise unless the built-in accepts every keyword argument given."""
        allowed = KEYWORD_ARGUMENTS.get(self.function, frozenset())
        for name, _ in self.keywords:
            if name not in allowed:
                display = FUNCTION_DISPLAY_NAMES.get(self.function, self.function)
                only = (
                    f" (only {', '.join(repr(n) for n in sorted(allowed))})"
                    if allowed
                    else ""
                )
                msg = (
                    f'Function "{display}" does not accept the keyword argument '
                    f'"{name}"{only}.'
                )
                raise ValueError(msg)

    def _children(self) -> Sequence[AST]:
        if not self.keywords:
            return self.arguments
        return (*self.arguments, *(value for _, value in self.keywords))

    def _format(self, *parts: str) -> str:
        if not self.keywords:
            return f"{self.function}({', '.join(parts)})"
        n_pos = len(self.arguments)
        pos_parts = parts[:n_pos]
        kw_parts = [
            f"{name}={val}"
            for (name, _), val in zip(self.keywords, parts[n_pos:], strict=True)
        ]
        return f"{self.function}({', '.join((*pos_parts, *kw_parts))})"

    def _serializer(self, backend: _Backend) -> Callable[..., str]:
        if self.keywords and not backend.keyword_arguments:
            msg = f"Keyword arguments are not supported in {backend.name}."
            raise ValueError(msg)
        if backend.pow_as_operator and self.function == "pow":
            # The backend has no pow() to fall back on: it is spelled as the
            # binary ** operator, so any other arity has nothing to render to.
            if len(self.arguments) != 2:
                msg = (
                    f'Function "pow" is written as the ** operator in '
                    f"{backend.name}, so it takes exactly two arguments, not "
                    f"{len(self.arguments)}."
                )
                raise ValueError(msg)
            return lambda base, exponent: f"({base} ** {exponent})"
        if (
            backend.single_arg_round
            and self.function == "round"
            and len(self.arguments) != 1
        ):
            msg = (
                f'Function "round" in {backend.name} takes 1 argument, not '
                f"{len(self.arguments)}."
            )
            raise ValueError(msg)
        if not self._is_user_defined:
            self._check_keywords()
        if not self._is_user_defined and self.function in ("min", "max"):
            # Python's two-argument max(a, b) is a different function from
            # the per-entry reduction, and converting it would change what it
            # computes in every backend; only evaluation can tell whether
            # `functions=` replaces it.
            self._check_arity()
        function_str = (
            None if self._is_user_defined else backend.functions.get(self.function)
        )
        if function_str is None:
            if backend.user_functions and self._is_user_defined:
                name = self.function
            else:
                display = (
                    self.function
                    if self._is_user_defined
                    else FUNCTION_DISPLAY_NAMES.get(self.function, self.function)
                )
                msg = f'Function "{display}" is not supported in {backend.name}.'
                raise ValueError(msg)
        else:
            name = f"{backend.function_prefix}{function_str}"
        if not self.keywords:
            return lambda *args: f"{name}({', '.join(args)})"
        n_pos = len(self.arguments)
        kw_names = tuple(k for k, _ in self.keywords)

        def build(*args: str) -> str:
            pos = args[:n_pos]
            kws = [f"{k}={v}" for k, v in zip(kw_names, args[n_pos:], strict=True)]
            return f"{name}({', '.join((*pos, *kws))})"

        return build

    def _check_arity(self) -> None:
        """Raise unless the call has as many arguments as its function takes.

        Every engine checks this before computing anything; see
        :data:`~formulate.identifiers.ARITIES` for why.
        """
        expected = ARITIES[self.function]
        got = len(self.arguments) + len(self.keywords)
        if isinstance(expected, tuple):
            if got not in expected:
                display = FUNCTION_DISPLAY_NAMES.get(self.function, self.function)
                allowed = " or ".join(str(count) for count in expected)
                msg = f'Function "{display}" takes {allowed} arguments, not {got}.'
                raise ValueError(msg)
        elif got != expected:
            display = FUNCTION_DISPLAY_NAMES.get(self.function, self.function)
            plural = "" if expected == 1 else "s"
            msg = f'Function "{display}" takes {expected} argument{plural}, not {got}.'
            if self.function in ("min", "max"):
                pairwise = "np.minimum" if self.function == "min" else "np.maximum"
                msg = (
                    f'Function "{display}" takes 1 argument (it reduces each '
                    f"entry), not {got}. For the element-wise {self.function} "
                    f"of two arrays, use {pairwise}(a, b)."
                )
            raise ValueError(msg)

    def _evaluator(self, evaluator: _Evaluator) -> Callable[..., Any]:
        user_function = self._user_function(evaluator.user_functions)
        is_user = user_function is not None
        if is_user:
            function = user_function
        elif self._is_user_defined:
            function = None
        else:
            function = evaluator.functions.get(self.function)
        if function is None:
            if not self._is_user_defined:
                display = FUNCTION_DISPLAY_NAMES.get(self.function, self.function)
                msg = f'Function "{display}" is not supported in {evaluator.name}.'
                raise ValueError(msg)
            msg = f'Unknown function "{self.function}".'
            raise UnknownNameError(msg, name=self.function)
        if not is_user:
            self._check_keywords()
            self._check_arity()
        if not self.keywords:
            return function
        n_pos = len(self.arguments)
        kw_names = tuple(k for k, _ in self.keywords)

        def invoke(*args: object) -> Any:  # noqa: ANN401
            return function(
                *args[:n_pos], **dict(zip(kw_names, args[n_pos:], strict=True))
            )

        return invoke
