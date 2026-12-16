"""The AST node classes themselves.

These tests build nodes directly rather than going through a parser, so they
can reach shapes the grammar cannot produce (a Matrix with no indices, a
BinaryOperator with an operator no backend supports) and pin the behaviour of
``__str__`` and of the ``variables`` / ``named_constants`` /
``unnamed_constants`` properties on every node type.
"""

from __future__ import annotations

from collections.abc import Hashable, Mapping

import pytest
from ordered_set import OrderedSet

import formulate
from formulate.AST import BinaryOperator, Call, Literal, Matrix, Symbol, UnaryOperator

# --- __str__ is a debugging representation, not backend syntax ---


@pytest.mark.parametrize(
    ("node", "expected"),
    [
        (Literal(3.14), "3.14"),
        (Literal(3), "3"),
        (Symbol("x"), "x"),
        (UnaryOperator("neg", Symbol("x")), "neg(x)"),
        (BinaryOperator("add", Symbol("a"), Symbol("b")), "add(a, b)"),
        (Matrix(Symbol("a"), (Literal(0),)), "a[0]"),
        (Matrix(Symbol("a"), (Literal(0), Symbol("i"))), "a[0, i]"),
        (Matrix(Symbol("a"), ()), "a[]"),
        (Call("sqrt", (Symbol("a"),)), "sqrt(a)"),
        (Call("length", ()), "length()"),
        (Call("arctan2", (Symbol("a"), Literal(1))), "arctan2(a, 1)"),
        (
            BinaryOperator("mul", UnaryOperator("neg", Symbol("a")), Literal(2)),
            "mul(neg(a), 2)",
        ),
    ],
)
def test_str_representation(node, expected):
    assert str(node) == expected


# --- Nodes are frozen, and neither comparable nor hashable ---


@pytest.mark.parametrize(
    ("left", "right", "same"),
    [
        (Literal(1.0), Literal(1.0), True),
        (Literal(1.0), Literal(2.0), False),
        (Symbol("a"), Symbol("a"), True),
        (Symbol("a"), Symbol("b"), False),
        (Symbol("a"), Literal(1.0), False),
        (UnaryOperator("neg", Symbol("a")), UnaryOperator("neg", Symbol("a")), True),
        (UnaryOperator("neg", Symbol("a")), UnaryOperator("pos", Symbol("a")), False),
        (
            BinaryOperator("add", Symbol("a"), Symbol("b")),
            BinaryOperator("add", Symbol("a"), Symbol("b")),
            True,
        ),
        (
            BinaryOperator("add", Symbol("a"), Symbol("b")),
            BinaryOperator("add", Symbol("b"), Symbol("a")),
            False,
        ),
        (Call("sqrt", (Symbol("a"),)), Call("sqrt", (Symbol("a"),)), True),
        (Call("sqrt", (Symbol("a"),)), Call("abs", (Symbol("a"),)), False),
        (Matrix(Symbol("a"), (Literal(0),)), Matrix(Symbol("a"), (Literal(0),)), True),
        (
            Matrix(Symbol("a"), (Literal(0),)),
            Matrix(Symbol("a"), (Literal(0), Literal(1))),
            False,
        ),
    ],
)
def test_the_canonical_string_distinguishes_nodes(left, right, same):
    """With `==` gone, the serialization is what tells two trees apart. It is
    deterministic and fully parenthesized, so identically shaped trees give the
    identical string and differently shaped ones do not -- which is the part of
    equality this package can actually promise."""
    assert (str(left) == str(right)) is same


def test_nodes_cannot_be_compared():
    """Equality would have to choose between a structural answer, which calls
    `a + b` and `b + a` different expressions, and a semantic one, which is
    computer algebra rather than translation. It raises instead of quietly
    giving the misleading one."""
    left = formulate.from_root("a+b")
    right = formulate.from_root("a + b")
    for operation in (
        lambda: left == right,
        lambda: left != right,
        lambda: left == "a+b",  # including against a non-node
        # The single-item container is the point of the case, not an
        # accident: it is the shortest thing that makes a container reach for
        # `==` on our behalf.
        lambda: left in [right],  # noqa: FURB171
    ):
        with pytest.raises(TypeError, match="cannot be compared"):
            operation()


def test_nodes_cannot_be_hashed():
    """`__hash__` is None rather than a method that raises, so a node is
    honestly not Hashable rather than merely failing when hashed."""
    parsed = formulate.from_root("a+b")
    with pytest.raises(TypeError, match="unhashable type"):
        hash(parsed)
    with pytest.raises(TypeError, match="unhashable type"):
        {parsed}  # noqa: B018
    assert not isinstance(parsed, Hashable)


def test_nodes_are_immutable():
    with pytest.raises(AttributeError):
        Symbol("a").name = "b"


def test_a_parsed_tree_can_hold_every_node_type():
    parsed = formulate.from_root("TMath::Max(a[0][1], -b) + !c > pi")
    assert {type(node).__name__ for node in parsed.walk()} == {
        "Literal",
        "Symbol",
        "UnaryOperator",
        "BinaryOperator",
        "Matrix",
        "Call",
        "ToFloat",
    }


def test_walk_yields_parents_first_and_left_to_right():
    parsed = formulate.from_numexpr("sqrt(a + b) * 2")
    assert [str(node) for node in parsed.walk()] == [
        "mul(sqrt(add(a, b)), 2)",
        "sqrt(add(a, b))",
        "add(a, b)",
        "a",
        "b",
        "2",
    ]


def test_functions_property():
    parsed = formulate.from_root("TMath::Sqrt(TMath::Abs(x) + sin(y) + abs(z))")
    assert parsed.functions == OrderedSet(["sqrt", "abs", "sin"])
    assert formulate.from_root("a + b * TMath::Pi()").functions == OrderedSet()
    assert formulate.from_root("Length$ + Sum$(x)").functions == OrderedSet(
        ["length", "sum"]
    )
    assert Call("length", ()).functions == OrderedSet(["length"])
    # The scalar TMath:: form of a function that also has a $ form reports
    # under its internal name, as the docstring says.
    assert formulate.from_root("TMath::Min(a, b) + Min$(c)").functions == OrderedSet(
        ["tmath_min", "min"]
    )


def test_the_two_parsers_build_the_same_tree_for_shared_syntax():
    """Up to ROOT's conversion of its operands to floats, which renders as
    nothing in any language."""
    assert str(formulate.from_numexpr("a>b")) == str(formulate.from_root("a>b"))
    assert str(formulate.from_numexpr("a>b")) != str(formulate.from_root("b>a"))
    assert str(formulate.from_root("a+b")) == "add(tofloat(a), tofloat(b))"
    assert (
        formulate.from_root("a+b").to_numexpr()
        == formulate.from_numexpr("a+b").to_numexpr()
    )


# --- Symbol classification ---


def test_symbol_is_a_variable_unless_it_names_a_constant():
    assert Symbol("x").is_constant is False
    assert Symbol("x").variables == OrderedSet(["x"])
    assert Symbol("x").named_constants == OrderedSet()
    assert Symbol("pi").is_constant is True
    assert Symbol("pi").variables == OrderedSet()
    assert Symbol("pi").named_constants == OrderedSet(["pi"])
    assert Symbol("pi").unnamed_constants == OrderedSet()


def test_repr_tells_a_variable_from_the_constant_it_shares_a_name_with():
    assert repr(Symbol("x")) == "Symbol(name='x')"
    assert repr(Symbol("pi")) == "Symbol(name='pi')"
    variable = formulate.from_numexpr("pi", variables=["pi"])
    assert repr(variable) == "Symbol(name='pi', is_constant=False)"
    assert str(variable) == str(Symbol("pi"))


def test_symbol_is_constant_can_be_overridden():
    var_pi = Symbol("pi", is_constant=False)
    assert var_pi.is_constant is False
    assert var_pi.variables == OrderedSet(["pi"])
    assert var_pi.named_constants == OrderedSet()
    assert var_pi.to_root() == "pi"
    assert var_pi.to_numexpr() == "pi"
    assert var_pi.to_python() == "pi"


def test_literal_is_an_unnamed_constant():
    assert Literal(5.0).unnamed_constants == OrderedSet([5.0])
    assert Literal(5.0).variables == OrderedSet()
    assert Literal(5.0).named_constants == OrderedSet()


# --- Properties recurse through every child ---


def test_unary_operator_delegates_to_its_operand():
    assert UnaryOperator("neg", Symbol("x")).variables == OrderedSet(["x"])
    assert UnaryOperator("inv", Symbol("pi")).named_constants == OrderedSet(["pi"])
    assert UnaryOperator("pos", Literal(5.0)).unnamed_constants == OrderedSet([5.0])


def test_binary_operator_unions_both_sides():
    node = BinaryOperator(
        "add", Symbol("a"), BinaryOperator("mul", Symbol("b"), Literal(2))
    )
    assert node.variables == OrderedSet(["a", "b"])
    assert node.unnamed_constants == OrderedSet([2])


def test_matrix_covers_the_base_and_every_index():
    node = Matrix(Symbol("a"), (Symbol("i"), Literal(3), Symbol("pi")))
    assert node.variables == OrderedSet(["a", "i"])
    assert node.named_constants == OrderedSet(["pi"])
    assert node.unnamed_constants == OrderedSet([3])


def test_matrix_with_no_indices():
    node = Matrix(Symbol("a"), ())
    assert node.variables == OrderedSet(["a"])
    assert node.named_constants == OrderedSet()
    assert node.unnamed_constants == OrderedSet()


def test_matrix_base_can_itself_hold_constants():
    assert Matrix(Literal(3.14), (Symbol("i"),)).unnamed_constants == OrderedSet([3.14])
    assert formulate.from_root("pi[0]").named_constants == OrderedSet(["pi"])


def test_call_covers_every_argument():
    node = Call(
        "arctan2", (Symbol("a"), BinaryOperator("add", Symbol("b"), Literal(1)))
    )
    assert node.variables == OrderedSet(["a", "b"])
    assert node.unnamed_constants == OrderedSet([1])


def test_call_with_no_arguments_has_no_symbols():
    node = Call("length", ())
    assert node.variables == OrderedSet()
    assert node.named_constants == OrderedSet()
    assert node.unnamed_constants == OrderedSet()


# --- True/False are lowercased to canonical constant names ---


def test_true_symbol_from_root():
    expr = formulate.from_root("True")
    assert isinstance(expr, Symbol)
    assert expr.name == "true"


def test_false_symbol_from_numexpr():
    expr = formulate.from_numexpr("False")
    assert isinstance(expr, Symbol)
    assert expr.name == "false"


# --- Backends reject what they cannot express ---


def test_symbol_unsupported_constant_raises():
    # inf/neginf/nan are in CONSTANTS but not supported by NumExpr
    with pytest.raises(ValueError, match="not supported in NumExpr"):
        Symbol("inf").to_numexpr()


def test_unary_operator_unsupported_raises():
    # xor has no unary form in ROOT
    with pytest.raises(ValueError, match="not supported in ROOT"):
        UnaryOperator("xor", Symbol("a")).to_root()


def test_binary_operator_unsupported_raises():
    # xor is not in ROOT operator symbols
    with pytest.raises(ValueError, match="not supported in ROOT"):
        BinaryOperator("xor", Symbol("a"), Symbol("b")).to_root()


def test_matrix_forbidden_in_numexpr():
    # NumExpr forbids array indexing
    with pytest.raises(ValueError, match="forbidden in NumExpr"):
        Matrix(Symbol("a"), (Literal(0),)).to_numexpr()


def test_call_unsupported_function_raises():
    # length (ROOT array function) is not available in NumExpr
    with pytest.raises(ValueError, match="not supported in NumExpr"):
        Call("length", ()).to_numexpr()


# --- Literal formatting ---


@pytest.mark.parametrize(
    ("value", "expected"), [(3, "3"), (3.0, "3.0"), (3.14, "3.14"), (1e-6, "1e-06")]
)
def test_literals_keep_their_python_repr(value, expected):
    node = Literal(value)
    assert node.to_root() == expected
    assert node.to_numexpr() == expected
    assert node.to_python() == expected


# --- variables= parameter ---


@pytest.mark.parametrize("parse", [formulate.from_root, formulate.from_numexpr])
@pytest.mark.parametrize("name", ["pi", "tau", "inf", "true", "e", "twopi", "e_num"])
def test_variables_parameter_treats_known_names_as_variables(parse, name):
    expr = parse(f"{name} + x", variables={name})
    assert expr.variables == OrderedSet([name, "x"])
    assert expr.named_constants == OrderedSet()
    symbols = [node for node in expr.walk() if isinstance(node, Symbol)]
    assert all(not sym.is_constant for sym in symbols)
    assert all(sym.bare_name is None for sym in symbols)
    assert expr.to_root() == f"({name} + x)"
    assert expr.to_numexpr() == f"({name} + x)"
    assert expr.to_python() == f"({name} + x)"


def test_variables_parameter_preserves_other_constants_and_explicit_calls():
    expr = formulate.from_root("TMath::Pi() + pi + tau", variables={"pi"})
    assert expr.variables == OrderedSet(["pi"])
    assert expr.named_constants == OrderedSet(["pi", "tau"])
    assert expr.to_root() == "((TMath::Pi() + pi) + TMath::TwoPi())"
    assert expr.to_numexpr() == "((3.141592653589793 + pi) + 6.283185307179586)"


def test_variables_parameter_accepts_various_iterables():
    for container in (
        {"pi", "tau"},
        frozenset({"pi", "tau"}),
        {"pi": [1], "tau": [2]},
        {"pi": [1], "tau": [2]}.keys(),
        OrderedSet(["pi", "tau"]),
        ["pi", "tau"],
        (name for name in ("pi", "tau")),
    ):
        expr = formulate.from_numexpr("pi + tau", variables=container)
        assert expr.variables == OrderedSet(["pi", "tau"])
        assert expr.named_constants == OrderedSet()


def test_variables_parameter_ignores_true_false_and_dollar_functions():
    # True/False are Python keywords and Length$ is a bare ROOT array function,
    # so having them in `variables` must not turn them into invalid symbols.
    expr_root = formulate.from_root(
        "True && !False && Length$ > 0",
        variables={"True", "False", "Length$"},
    )
    assert expr_root.variables == OrderedSet()
    assert expr_root.named_constants == OrderedSet(["true", "false"])
    assert expr_root.functions == OrderedSet(["length"])

    expr_numexpr = formulate.from_numexpr(
        "True & ~False",
        variables={"True", "False"},
    )
    assert expr_numexpr.variables == OrderedSet()
    assert expr_numexpr.named_constants == OrderedSet(["true", "false"])


def test_variables_parameter_empty_keeps_constants_and_skips_cache():
    cached = formulate.from_numexpr("pi + x")
    empty = formulate.from_numexpr("pi + x", variables=[])
    assert empty is not cached
    assert empty.variables == OrderedSet(["x"])
    assert empty.named_constants == OrderedSet(["pi"])


def test_variables_parameter_mapping_only_checks_membership():
    class ContainsOnlyMapping(Mapping):
        def __init__(self, keys: set[str]) -> None:
            self._keys = keys
            self.checked: list[str] = []

        def __contains__(self, key: object) -> bool:
            assert isinstance(key, str)
            self.checked.append(key)
            return key in self._keys

        def __getitem__(self, key: str) -> object:
            raise AssertionError

        def __iter__(self):
            raise AssertionError

        def __len__(self) -> int:
            raise AssertionError

    mapping = ContainsOnlyMapping({"pi"})
    expr = formulate.from_numexpr("pi + x", variables=mapping)
    assert expr.variables == OrderedSet(["pi", "x"])
    assert expr.named_constants == OrderedSet()
    assert mapping.checked == ["pi", "x"]


# --- Parse caching ---


@pytest.mark.parametrize("parse", [formulate.from_root, formulate.from_numexpr])
def test_parsing_is_cached_when_variables_is_omitted(parse):
    first = parse("sqrt(x**2 + y**2)")
    second = parse("sqrt(x**2 + y**2)")
    assert first is second


@pytest.mark.parametrize("parse", [formulate.from_root, formulate.from_numexpr])
def test_parsing_skips_cache_when_variables_is_provided(parse):
    cached = parse("pi + x")
    with_vars = parse("pi + x", variables=["pi"])
    with_vars_again = parse("pi + x", variables=["pi"])
    assert with_vars is not cached
    assert with_vars is not with_vars_again
    assert cached.named_constants == OrderedSet(["pi"])
    assert with_vars.variables == OrderedSet(["pi", "x"])
