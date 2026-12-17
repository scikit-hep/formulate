"""Consistency of the identifier tables, and coverage of every entry in them.

``identifiers.py`` is a set of hand-maintained lookup tables.  Nothing in the
parser or serializer validates them, so a typo, a stale alias or a name that is
declared but never mapped to a backend would only show up as a confusing
runtime error for one particular expression.  These tests check the tables
against each other, and drive every single function and constant through the
parser so that a broken entry fails loudly.
"""

from __future__ import annotations

import re

import numpy as np
import pytest

import formulate
from formulate.identifiers import (
    ARITIES,
    BINARY_OPERATORS,
    CONSTANTS,
    CONSTANTS_ALIASES,
    CONSTANTS_FUNCTION_ALIASES,
    FUNCTION_ALIASES,
    FUNCTIONS,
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
    UNARY_OPERATORS,
)

BACKEND_FUNCTIONS = {
    "numexpr": NUMEXPR_FUNCTIONS,
    "root": ROOT_FUNCTIONS,
    "python": PYTHON_FUNCTIONS,
}
BACKEND_CONSTANTS = {
    "numexpr": NUMEXPR_CONSTANTS,
    "root": ROOT_CONSTANTS,
    "python": PYTHON_CONSTANTS,
}
BACKEND_OPERATORS = {
    "numexpr": NUMEXPR_OPERATOR_SYMBOLS,
    "root": ROOT_OPERATOR_SYMBOLS,
    "python": PYTHON_OPERATOR_SYMBOLS,
}

# NumExpr has no way to spell a non-finite value, so it is the one backend
# allowed to omit constants.
CONSTANTS_MISSING_FROM_NUMEXPR = {"inf", "neginf", "nan"}


# --- Cross-table consistency ---


@pytest.mark.parametrize("backend", sorted(BACKEND_FUNCTIONS))
def test_backend_function_tables_only_use_canonical_names(backend):
    assert set(BACKEND_FUNCTIONS[backend]) <= FUNCTIONS


@pytest.mark.parametrize("name", sorted(FUNCTIONS))
def test_every_function_is_available_in_at_least_one_backend(name):
    assert any(name in table for table in BACKEND_FUNCTIONS.values())


@pytest.mark.parametrize("backend", sorted(BACKEND_CONSTANTS))
def test_backend_constant_tables_only_use_canonical_names(backend):
    assert set(BACKEND_CONSTANTS[backend]) <= CONSTANTS


@pytest.mark.parametrize("backend", ["root", "python"])
def test_root_and_python_define_every_constant(backend):
    assert set(BACKEND_CONSTANTS[backend]) == CONSTANTS


def test_numexpr_omits_only_the_non_finite_constants():
    assert CONSTANTS - set(NUMEXPR_CONSTANTS) == CONSTANTS_MISSING_FROM_NUMEXPR


@pytest.mark.parametrize("backend", sorted(BACKEND_OPERATORS))
def test_backend_operator_tables_only_use_known_operators(backend):
    assert set(BACKEND_OPERATORS[backend]) <= UNARY_OPERATORS | BINARY_OPERATORS


def test_unary_and_binary_operator_names_do_not_overlap():
    assert not UNARY_OPERATORS & BINARY_OPERATORS


def test_every_operator_a_backend_lacks_has_a_display_name():
    """An error naming such an operator should not show its internal name,
    such as "multi_out", and only those operators can be named in one."""
    function_operators = set(PYTHON_UNARY_FUNCTIONS) | set(PYTHON_BINARY_FUNCTIONS)
    unsupported = set()
    for backend, symbols in BACKEND_OPERATORS.items():
        spelled = set(symbols) | (function_operators if backend == "python" else set())
        unsupported |= (UNARY_OPERATORS | BINARY_OPERATORS) - spelled
    assert set(OPERATOR_DISPLAY_NAMES) == unsupported


@pytest.mark.parametrize(
    ("convert", "expected"),
    [
        (
            lambda: formulate.from_root("a:b").to_numexpr(),
            'Operator ":" (several outputs) is not supported in NumExpr.',
        ),
        (
            lambda: formulate.from_numexpr("a^b").to_root(),
            'Operator "^" (bitwise XOR) is not supported in ROOT.',
        ),
        (
            lambda: formulate.from_numexpr("~a").to_root(),
            'Operator "~" (bitwise NOT) is not supported in ROOT.',
        ),
        (
            lambda: formulate.from_python("a // b").to_root(),
            'Operator "//" (floor division) is not supported in ROOT.',
        ),
        (
            lambda: formulate.from_python("a // b").to_numexpr(),
            'Operator "//" (floor division) is not supported in NumExpr.',
        ),
        (
            lambda: formulate.from_python("a << b").to_root(),
            'Operator "<<" (left shift) is not supported in ROOT.',
        ),
        (
            lambda: formulate.from_python("a << b").to_numexpr(),
            'Operator "<<" (left shift) is not supported in NumExpr.',
        ),
        (
            lambda: formulate.from_python("a >> b").to_root(),
            'Operator ">>" (right shift) is not supported in ROOT.',
        ),
        (
            lambda: formulate.from_python("a >> b").to_numexpr(),
            'Operator ">>" (right shift) is not supported in NumExpr.',
        ),
        (
            lambda: formulate.evaluate(
                "a:b", {"a": [1], "b": [2]}, syntax="root", engine="numexpr"
            ),
            'Operator ":" (several outputs) is not supported in NumExpr.',
        ),
    ],
)
def test_unsupported_operators_are_named_as_written(convert, expected):
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        convert()


def test_python_function_operators_have_the_right_arity():
    assert set(PYTHON_UNARY_FUNCTIONS) <= UNARY_OPERATORS
    assert set(PYTHON_BINARY_FUNCTIONS) <= BINARY_OPERATORS


def test_python_function_operators_are_absent_from_the_symbol_table():
    """The function tables take precedence, so a symbol for the same operator
    would be dead and misleading."""
    function_operators = set(PYTHON_UNARY_FUNCTIONS) | set(PYTHON_BINARY_FUNCTIONS)
    assert not function_operators & set(PYTHON_OPERATOR_SYMBOLS)


@pytest.mark.parametrize(("alias", "target"), sorted(FUNCTION_ALIASES.items()))
def test_function_aliases_point_at_a_real_function(alias, target):
    assert target in FUNCTIONS
    assert alias not in FUNCTIONS, "an alias must not also be a canonical name"


@pytest.mark.parametrize(("alias", "target"), sorted(CONSTANTS_ALIASES.items()))
def test_constant_aliases_point_at_a_real_constant(alias, target):
    assert target in CONSTANTS
    assert alias not in CONSTANTS, "an alias must not also be a canonical name"


@pytest.mark.parametrize("target", sorted(set(CONSTANTS_FUNCTION_ALIASES.values())))
def test_constant_function_aliases_point_at_a_real_constant(target):
    assert target in CONSTANTS


def test_arity_table_only_uses_canonical_names():
    """Whether it covers what the engines run is checked in test_evaluate.py."""
    assert set(ARITIES) <= FUNCTIONS
    for count in ARITIES.values():
        if isinstance(count, tuple):
            assert count
            assert all(isinstance(n, int) and n > 0 for n in count)
        else:
            assert isinstance(count, int)
            assert count > 0


def test_function_and_constant_names_do_not_collide():
    assert not FUNCTIONS & CONSTANTS


# --- Every table entry actually works end to end ---


@pytest.mark.parametrize(("canonical", "root_name"), sorted(ROOT_FUNCTIONS.items()))
def test_every_root_function_name_parses_and_round_trips(canonical, root_name):
    parsed = formulate.from_root(f"{root_name}(x)")
    assert parsed.function == canonical
    assert parsed.to_root() == f"{root_name}(x)"


@pytest.mark.parametrize("numexpr_name", sorted(set(NUMEXPR_FUNCTIONS.values())))
def test_every_numexpr_function_name_parses_and_round_trips(numexpr_name):
    parsed = formulate.from_numexpr(f"{numexpr_name}(x)")
    assert parsed.to_numexpr() == f"{numexpr_name}(x)"


@pytest.mark.parametrize(("canonical", "python_name"), sorted(PYTHON_FUNCTIONS.items()))
def test_every_python_function_name_parses_and_round_trips(canonical, python_name):
    parsed = formulate.from_python(f"np.{python_name}(x)")
    assert parsed.function == canonical
    assert parsed.to_python() == f"np.{python_name}(x)"


@pytest.mark.parametrize(("op", "python_name"), sorted(PYTHON_UNARY_FUNCTIONS.items()))
def test_every_python_unary_function_operator_round_trips(op, python_name):
    parsed = formulate.from_python(f"np.{python_name}(x)")
    assert parsed.operator == op
    assert parsed.to_python() == f"np.{python_name}(x)"


@pytest.mark.parametrize(("op", "python_name"), sorted(PYTHON_BINARY_FUNCTIONS.items()))
def test_every_python_binary_function_operator_round_trips(op, python_name):
    parsed = formulate.from_python(f"np.{python_name}(x, y)")
    assert parsed.operator == op
    assert parsed.to_python() == f"np.{python_name}(x, y)"


@pytest.mark.parametrize(
    "rendering",
    [pytest.param(value, id=name) for name, value in sorted(PYTHON_CONSTANTS.items())],
)
def test_every_python_constant_rendering_round_trips(rendering):
    source = str(rendering)
    parsed = formulate.from_python(source)
    assert parsed.to_python() == source or (
        isinstance(rendering, float)
        and rendering < 0
        and parsed.to_python() == f"({source})"
    )


@pytest.mark.parametrize(("alias", "target"), sorted(FUNCTION_ALIASES.items()))
def test_every_function_alias_resolves_when_parsed(alias, target):
    assert formulate.from_root(f"{alias}(x)").function == target


@pytest.mark.parametrize("arity", [0, 1, 2, 3, 8])
def test_functions_accept_any_number_of_arguments(arity):
    """formulate translates names, it does not type-check calls.

    ROOT has functions taking anywhere from zero to eight arguments, and the
    tables record no arity, so a wrong argument count is deliberately left for
    the target engine to reject.
    """
    arguments = ", ".join(f"x{i}" for i in range(arity))
    assert formulate.from_root(f"TMath::Sqrt({arguments})").to_root() == (
        f"TMath::Sqrt({arguments})"
    )


@pytest.mark.parametrize(
    "numpy_name",
    sorted(
        {
            *PYTHON_FUNCTIONS.values(),
            *PYTHON_UNARY_FUNCTIONS.values(),
            *PYTHON_BINARY_FUNCTIONS.values(),
        }
    ),
)
def test_python_backend_names_exist_in_numpy(numpy_name):
    """Every name the Python backend emits must be a real NumPy attribute,
    otherwise `to_python` produces code that fails with a NameError."""
    assert hasattr(np, numpy_name), f"np.{numpy_name} does not exist"


def test_log2_converts_to_python():
    """NumExpr has no log2, which the Python table used to be derived from."""
    rendered = formulate.from_root("TMath::Log2(x)").to_python()
    assert rendered == "np.log2(x)"
    x = np.array([1.0, 8.0])
    np.testing.assert_array_equal(eval(rendered, {"np": np, "x": x}), np.log2(x))


def test_contains_is_not_offered_by_the_python_backend():
    # NumExpr's substring test has no single-name NumPy equivalent, so it must
    # be refused rather than rendered as a call to a function that is not there
    assert "contains" not in PYTHON_FUNCTIONS
    with pytest.raises(ValueError, match="not supported in Python"):
        formulate.from_numexpr("contains(s, t)").to_python()


def test_complex_is_not_offered_by_the_python_backend():
    """np.complex128 is a scalar type constructor, not the element-wise
    counterpart of NumExpr's complex(): it raises TypeError on array input, so
    emitting it would produce code that only works for the 0-d case."""
    assert "complex" not in PYTHON_FUNCTIONS
    with pytest.raises(ValueError, match="not supported in Python"):
        formulate.from_numexpr("complex(a, b)").to_python()

    # The premise, so this test fails rather than goes stale if NumPy ever
    # makes np.complex128 element-wise.
    with pytest.raises(TypeError):
        np.complex128(np.array([1.0, 2.0]), np.array([3.0, 4.0]))


def test_complex_still_converts_between_numexpr_and_itself():
    """Only the Python backend loses it; NumExpr keeps its own spelling."""
    assert formulate.from_numexpr("complex(a, b)").to_numexpr() == "complex(a, b)"
    with pytest.raises(ValueError, match="not supported in ROOT"):
        formulate.from_numexpr("complex(a, b)").to_root()


@pytest.mark.parametrize(
    "rendering",
    [pytest.param(value, id=name) for name, value in sorted(PYTHON_CONSTANTS.items())],
)
def test_python_constant_renderings_are_evaluable(rendering):
    value = eval(str(rendering), {"np": np})
    assert isinstance(value, (bool, int, float))


@pytest.mark.parametrize("canonical", sorted(CONSTANTS))
def test_every_canonical_constant_name_parses_as_that_constant(canonical):
    parsed = formulate.from_root(canonical)
    assert parsed.name == canonical
    assert parsed.named_constants == {canonical}
    assert parsed.variables == set()


@pytest.mark.parametrize(("alias", "target"), sorted(CONSTANTS_ALIASES.items()))
def test_every_constant_alias_resolves_when_parsed(alias, target):
    assert formulate.from_root(alias).name == target


@pytest.mark.parametrize(
    ("alias", "target"), sorted(CONSTANTS_FUNCTION_ALIASES.items())
)
def test_every_constant_function_alias_resolves_when_called(alias, target):
    # These spellings only exist in ROOT's function form, e.g. TMath::E()
    assert formulate.from_root(f"TMath::{alias}()").name == target


@pytest.mark.parametrize(("canonical", "root_repr"), sorted(ROOT_CONSTANTS.items()))
def test_every_root_constant_spelling_parses_back_to_its_canonical_name(
    canonical, root_repr
):
    parsed = formulate.from_root(root_repr)
    if root_repr.startswith("("):
        # Compound spellings: hbarc is a product of two other constants, and
        # (-TMath::Qe()) / (-TMath::Infinity()) are a negation of one.  They
        # parse to that expression rather than to an atom of their own, but the
        # parentheses have to survive so the sign cannot escape a surrounding
        # ** -- see test_negative_constants_stay_atomic_under_pow.
        assert parsed.to_root() == root_repr
    else:
        assert parsed.name == canonical
        assert parsed.to_root() == root_repr


@pytest.mark.parametrize("canonical", sorted(NUMEXPR_CONSTANTS))
def test_every_numexpr_constant_is_inlined_as_a_literal(canonical):
    value = NUMEXPR_CONSTANTS[canonical]
    rendered = formulate.from_root(canonical).to_numexpr()
    # Negative values are parenthesized so that ** cannot steal the sign
    expected = f"({value})" if isinstance(value, float) and value < 0 else str(value)
    assert rendered == expected


@pytest.mark.parametrize("canonical", sorted(CONSTANTS_MISSING_FROM_NUMEXPR))
def test_constants_absent_from_numexpr_raise_a_clear_error(canonical):
    with pytest.raises(ValueError, match="not supported in NumExpr"):
        formulate.from_root(canonical).to_numexpr()


# --- A constant whose spelling is not an atom has to stay parenthesized ---
#
# ROOT writes eminus and neginf as a negation, and NumExpr/Python inline eminus
# as a negative number.  '**' binds tighter than unary minus in all three
# languages, so an unparenthesized spelling would let the sign escape the
# exponent: `eminus ** 2` would mean `-(eplus ** 2)` and come out negative.


@pytest.mark.parametrize(
    ("canonical", "expected"),
    [("eminus", "pow(neg(eplus), 2)"), ("neginf", "pow(neg(inf), 2)")],
)
def test_negative_constants_stay_atomic_under_pow(canonical, expected):
    squared = formulate.from_root(f"{canonical} ** 2")
    assert str(squared) == f"pow({canonical}, 2)"
    # ROOT has no single name for either of these, so a round trip opens the
    # spelling up into a negation -- of the base, not of the whole power.
    assert str(formulate.from_root(squared.to_root())) == expected


@pytest.mark.parametrize("source", ["from_root", "from_numexpr"])
@pytest.mark.parametrize("backend", ["to_numexpr", "to_python"])
def test_inlined_negative_constant_keeps_its_sign_inside_an_exponent(source, backend):
    rendered = getattr(getattr(formulate, source)("eminus ** 2"), backend)()
    assert eval(rendered) == pytest.approx(NUMEXPR_CONSTANTS["eminus"] ** 2)


# --- Function names are case insensitive ---


@pytest.mark.parametrize("spelling", ["sqrt", "Sqrt", "SQRT", "sQrT", "TMath::sqrt"])
def test_function_names_are_case_insensitive(spelling):
    assert formulate.from_root(f"{spelling}(x)").to_root() == "TMath::Sqrt(x)"


@pytest.mark.parametrize("spelling", ["Sum$", "sum$", "SUM$", "sum"])
def test_array_function_names_are_case_insensitive(spelling):
    assert formulate.from_root(f"{spelling}(x)").to_root() == "Sum$(x)"
