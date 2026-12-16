# Licensed under a 3-clause BSD style license, see LICENSE.
"""Numerical agreement with the real ROOT and NumExpr engines.

This is the only file that evaluates expressions with the systems formulate
translates between, so it is what proves the tables hold the right *values*
rather than merely the right spellings. It is also where
:func:`formulate.evaluate` is held to what ROOT computes, jagged branches
included.  It is skipped unless ROOT is
importable (CI installs it on Linux only).

The cases are driven off the identifier tables rather than hand-listed, so a
constant or function added to ``identifiers.py`` is checked against ROOT
automatically instead of silently going untested.
"""

from __future__ import annotations

import array
import math

import awkward as ak
import numexpr
import numpy as np
import pytest

import formulate
from formulate.identifiers import (
    NUMEXPR_CONSTANTS,
    ROOT_CONSTANTS,
    ROOT_FUNCTIONS,
)

ROOT = pytest.importorskip("ROOT")

# TFormula's Eval() takes up to four positional variables, named x, y, z and t.
VARIABLE_VALUES = {"x": 2.0, "y": 3.0, "z": 4.0, "t": 5.0}

# Evaluate the Python backend's output with NumPy scalars, which is what the
# generated code is meant to be used with.
NUMPY_VARIABLE_VALUES = {
    name: np.float64(value) for name, value in VARIABLE_VALUES.items()
}


def root_eval(expression: str) -> float:
    formula = ROOT.TFormula("", expression)
    assert formula.Compile() == 0, f"ROOT failed to compile {expression!r}"
    return formula.Eval(*VARIABLE_VALUES.values())


def numexpr_eval(expression: str) -> float:
    return float(numexpr.evaluate(expression, local_dict=VARIABLE_VALUES))


def numexpr_eval_with(expression: str, **values: float) -> float:
    return float(
        numexpr.evaluate(
            expression,
            local_dict={name: np.float64(v) for name, v in values.items()},
        )
    )


# Compared *relatively*, with no absolute floor.  np.isclose's default atol of
# 1e-8 is larger than several of the constants checked here -- hbar is 1e-34 --
# so under it any two of them compare equal, and equal to zero, which makes
# this file's central claim vacuous for exactly the values hardest to eyeball.
#
# 1e-8 is a bound on how far the two engines are actually observed to disagree,
# not a round number: every comparison below is bit-exact except hbar and hbarc
# at 6e-10, where ROOT hardcodes CODATA's rounded 1.054571817e-34 and hepunits
# divides the exact h by 2*pi.  Tightening past that is what fails.
RELATIVE_TOLERANCE = 1e-8


def assert_same_value(left: float, right: float, context: str) -> None:
    if np.isnan(left):
        assert np.isnan(right), f"{context}: {left} != {right}"
    else:
        assert np.isclose(left, right, rtol=RELATIVE_TOLERANCE, atol=0.0), (
            f"{context}: {left} != {right}"
        )


# --- Constants ---


@pytest.mark.parametrize(("canonical", "root_repr"), sorted(ROOT_CONSTANTS.items()))
def test_root_constant_survives_reserialization(canonical, root_repr):
    """Parsing ROOT's spelling and writing it back must not change its value."""
    assert_same_value(
        root_eval(root_repr),
        root_eval(formulate.from_root(root_repr).to_root()),
        f"ROOT round trip of {canonical}",
    )


@pytest.mark.parametrize(
    ("canonical", "root_repr"),
    sorted(item for item in ROOT_CONSTANTS.items() if item[0] in NUMEXPR_CONSTANTS),
)
def test_root_and_numexpr_constants_hold_the_same_value(canonical, root_repr):
    """The number formulate inlines for NumExpr must be what ROOT computes."""
    assert_same_value(
        root_eval(root_repr),
        numexpr_eval(formulate.from_root(root_repr).to_numexpr()),
        f"ROOT vs NumExpr for {canonical}",
    )


@pytest.mark.parametrize(("canonical", "root_repr"), sorted(ROOT_CONSTANTS.items()))
def test_evaluated_constant_matches_root(canonical, root_repr):
    """Including inf and nan, which only the Python engine can produce."""
    assert_same_value(
        root_eval(root_repr),
        float(formulate.evaluate(root_repr, syntax="root")),
        f"ROOT vs evaluate for {canonical}",
    )


@pytest.mark.parametrize(
    ("canonical", "root_repr"),
    sorted(item for item in ROOT_CONSTANTS.items() if item[1].startswith("(")),
)
def test_compound_root_constant_spelling_is_atomic_under_pow(canonical, root_repr):
    """A spelling that is an expression rather than a name must stay wrapped.

    ``**`` binds tighter than unary minus, so an unparenthesized
    ``-TMath::Qe()`` under an exponent would be read by ROOT as
    ``-(TMath::Qe() ** 2)``.
    """
    assert_same_value(
        root_eval(f"({root_repr}) ** 2"),
        root_eval(formulate.from_root(f"{canonical} ** 2").to_root()),
        f"ROOT pow of {canonical}",
    )


@pytest.mark.parametrize(
    "canonical", sorted(set(ROOT_CONSTANTS) - set(NUMEXPR_CONSTANTS))
)
def test_constants_root_has_but_numexpr_lacks(canonical):
    """inf/neginf/nan evaluate in ROOT but cannot be written in NumExpr."""
    root_repr = ROOT_CONSTANTS[canonical]
    assert not np.isfinite(root_eval(root_repr))
    with pytest.raises(ValueError, match="not supported in NumExpr"):
        formulate.from_root(root_repr).to_numexpr()


@pytest.mark.parametrize(
    ("source", "language"),
    [
        ("True", "numexpr"),
        ("False", "numexpr"),
        ("pi", "numexpr"),
        ("exp1", "numexpr"),
        ("ln10", "numexpr"),
        ("true", "root"),
        ("false", "root"),
        ("sqrt2", "root"),
        ("e_number", "root"),
        ("twopi", "root"),
    ],
)
def test_alternative_constant_spellings_reach_the_same_value(source, language):
    """Bare and aliased names take a different path through the parser than the
    ``TMath::Xxx()`` call form, so they are checked separately."""
    parse = {"root": formulate.from_root, "numexpr": formulate.from_numexpr}[language]
    expression = parse(source)
    assert_same_value(
        root_eval(expression.to_root()),
        numexpr_eval(expression.to_numexpr()),
        f"ROOT vs NumExpr for {source!r}",
    )


# --- Functions ---


@pytest.mark.parametrize(
    "root_name",
    sorted(name for name in ROOT_FUNCTIONS.values() if name.startswith("TMath::")),
)
def test_every_tmath_name_exists_in_root(root_name):
    """A typo in ROOT_FUNCTIONS would otherwise only surface as a ROOT
    compilation failure for whoever happened to use that function."""
    assert hasattr(ROOT.TMath, root_name.removeprefix("TMath::"))


# --- Whole expressions ---

# '%' is excluded here because TFormula compiles to C++, where '%' is
# integer-only and so will not compile on doubles.  TTreeFormula does accept it,
# with semantics that differ from NumExpr's -- see the modulo tests at the end
# of this file.
SHARED_EXPRESSIONS = [
    # Arithmetic and precedence
    "x+y*z",
    "(x+y)*z",
    "x/y/z",
    "x-y-z",
    "x**2",
    "x^2",
    "x**y**2",
    "-x+y",
    "x - -y",
    "pow(x, 2)",
    "TMath::Power(x, y)",
    # Functions
    "TMath::Sqrt(x*x + y*y)",
    "TMath::Abs(x-y)",
    "TMath::Exp(-x)",
    "TMath::Log(x+1)",
    "TMath::Log10(z)",
    "TMath::Sin(x)+TMath::Cos(y)",
    "TMath::ATan2(x, y)",
    "TMath::Tanh(x)",
    "TMath::Ceil(x/y)",
    "TMath::Floor(x/y)",
    "TMath::Sqrt(TMath::Abs(-x))",
    # Comparisons and logic
    "x>y",
    "x<y",
    "x>=y",
    "x<=y",
    "x==y",
    "x!=y",
    "(x>1)&&(y<2)",
    "(x>1)||(y<2)",
    "!(x>1)",
    # Constants mixed with variables
    "TMath::Pi()*x",
    "x/TMath::Sqrt2()",
    "TMath::Exp(-0.5*((x-y)/z)**2)",
]


@pytest.mark.parametrize("expr", SHARED_EXPRESSIONS, ids=lambda x: x)
def test_translated_expression_evaluates_the_same_in_root_and_numexpr(expr):
    """The real test of a translator: both engines must agree on the answer."""
    expression = formulate.from_root(expr)
    assert_same_value(
        root_eval(expression.to_root()),
        numexpr_eval(expression.to_numexpr()),
        f"ROOT vs NumExpr for {expr!r}",
    )


@pytest.mark.parametrize("expr", SHARED_EXPRESSIONS, ids=lambda x: x)
def test_translated_expression_evaluates_the_same_in_root_and_python(expr):
    expression = formulate.from_root(expr)
    rendered = expression.to_python()
    assert_same_value(
        root_eval(expression.to_root()),
        float(eval(rendered, {"np": np, **NUMPY_VARIABLE_VALUES})),
        f"ROOT vs Python for {expr!r}",
    )


@pytest.mark.parametrize("engine", ["python", "numexpr"])
@pytest.mark.parametrize("expr", SHARED_EXPRESSIONS, ids=lambda x: x)
def test_evaluated_expression_matches_root(expr, engine):
    assert_same_value(
        root_eval(formulate.from_root(expr).to_root()),
        float(
            formulate.evaluate(
                expr, NUMPY_VARIABLE_VALUES, syntax="root", engine=engine
            )
        ),
        f"ROOT vs evaluate(engine={engine!r}) for {expr!r}",
    )


# '!' becomes NumExpr's bitwise '~', which ROOT has no spelling for, so it
# cannot come back.  '&&' and '||' come back as ROOT's bitwise '&' and '|',
# which still agree on the booleans these expressions combine.
@pytest.mark.parametrize(
    "expr",
    [e for e in SHARED_EXPRESSIONS if "!" not in e.replace("!=", "")],
    ids=lambda x: x,
)
def test_root_expression_keeps_its_value_through_a_round_trip(expr):
    """ROOT -> NumExpr -> ROOT must not change what ROOT computes."""
    canonical = formulate.from_root(expr).to_root()
    round_tripped = formulate.from_numexpr(
        formulate.from_root(expr).to_numexpr()
    ).to_root()
    assert_same_value(
        root_eval(canonical), root_eval(round_tripped), f"round trip of {expr!r}"
    )


def test_element_wise_min_max_are_not_translated_to_numexpr():
    """NumExpr's min/max reduce an array, so they cannot express TMath::Min.

    Emitting ``min(a, b)`` would produce NumExpr that fails at evaluation time,
    which is why the mapping is absent; ROOT and Python both keep working.
    """
    # Establish the premise: NumExpr really does reject the two-argument form.
    # Which exception it picks is incidental -- the message it comes with is
    # about boolean operators, of all things -- so only the failure matters.
    with pytest.raises(TypeError):
        numexpr.evaluate("min(x, y)", local_dict=VARIABLE_VALUES)

    for expr in ("TMath::Min(x, y)", "TMath::Max(x, y)"):
        with pytest.raises(ValueError, match="not supported in NumExpr"):
            formulate.from_root(expr).to_numexpr()

    assert root_eval("TMath::Min(x, y)") == min(
        VARIABLE_VALUES["x"], VARIABLE_VALUES["y"]
    )
    assert eval(
        formulate.from_root("TMath::Min(x, y)").to_python(),
        {"np": np, **NUMPY_VARIABLE_VALUES},
    ) == min(VARIABLE_VALUES["x"], VARIABLE_VALUES["y"])


# --- The '%' operator means different things in the two languages ---
#
# formulate maps `mod` to '%' for every backend, so `a % b` converts in both
# directions with no error.  The two engines do not agree on what it computes:
#
#   TTreeFormula   truncates both operands to integers and applies C's '%',
#                  whose result takes the sign of the dividend
#   NumExpr/NumPy  floating-point modulo, whose result takes the sign of the
#                  divisor
#
# They coincide only when both operands are non-negative whole numbers.  The
# tests below pin both sides so the divergence stays visible and any change to
# either engine, or to formulate's mapping, shows up as a failure.
#
# TFormula cannot be used here: it compiles to C++ and rejects '%' on doubles.
# TTreeFormula is the evaluator formulate's ROOT grammar actually targets, and
# reaching it requires a TTree.

# (a, b, TTreeFormula result, NumExpr result)
MODULO_CASES = [
    (7.0, 3.0, 1.0, 1.0),  # the only shape in which the two agree
    (7.5, 3.0, 1.0, 1.5),  # ROOT truncates the dividend, NumExpr does not
    (-7.0, 3.0, -1.0, 2.0),  # sign follows the dividend vs the divisor
    (-7.5, 3.0, -1.0, 1.5),
    (7.0, -3.0, 1.0, -2.0),
    (0.5, 3.0, 0.0, 0.5),  # ROOT truncates to 0 % 3
]


@pytest.fixture(scope="module")
def modulo_tree():
    """An in-memory TTree; TTreeFormula cannot be built without one."""
    tree = ROOT.TTree("modulo", "modulo")
    left = array.array("d", [0.0])
    right = array.array("d", [0.0])
    tree.Branch("a", left, "a/D")
    tree.Branch("b", right, "b/D")
    for a, b, _, _ in MODULO_CASES:
        left[0], right[0] = a, b
        tree.Fill()
    # Keep the buffers alive for as long as the tree is
    tree._formulate_buffers = (left, right)
    return tree


def test_tformula_cannot_compile_modulo_on_doubles():
    assert ROOT.TFormula("", "x%y").Compile() != 0


@pytest.mark.parametrize(
    ("index", "a", "b", "expected_root", "expected_numexpr"),
    [(index, *case) for index, case in enumerate(MODULO_CASES)],
    ids=[f"{a}%{b}" for a, b, _, _ in MODULO_CASES],
)
def test_modulo_disagrees_between_root_and_numexpr(
    index, a, b, expected_root, expected_numexpr, modulo_tree
):
    # formulate converts it happily in both directions ...
    assert formulate.from_root("a%b").to_numexpr() == "(a % b)"
    assert formulate.from_numexpr("a%b").to_root() == "(a % b)"

    # ... but the two engines compute different things
    formula = ROOT.TTreeFormula("m", formulate.from_root("a%b").to_root(), modulo_tree)
    assert formula.GetNdim() != 0
    modulo_tree.GetEntry(index)
    assert formula.EvalInstance() == expected_root

    assert numexpr_eval_with(
        formulate.from_root("a%b").to_numexpr(), a=a, b=b
    ) == pytest.approx(expected_numexpr)

    # ... and evaluate, with either engine, computes NumExpr's
    for engine in ("python", "numexpr"):
        assert formulate.evaluate(
            "a%b", {"a": a, "b": b}, syntax="root", engine=engine
        ) == pytest.approx(expected_numexpr)

    if (a, b) != (7.0, 3.0):
        assert expected_root != expected_numexpr


@pytest.mark.parametrize(
    "case", MODULO_CASES, ids=[f"{a}%{b}" for a, b, _, _ in MODULO_CASES]
)
def test_root_modulo_is_c_modulo_on_truncated_operands(case):
    """The rule behind the numbers above, stated once."""
    a, b, expected_root, _ = case
    assert math.fmod(int(a), int(b)) == expected_root


# --- evaluate() on jagged branches, against TTreeFormula ---
#
# ROOT's array functions and indexing are defined per entry, and an entry can
# hold any number of values, including none. A tree with a variable-length
# branch is the only way to see what TTreeFormula really does with that, and
# what formulate.evaluate is meant to reproduce on the equivalent awkward array.

JAGGED_ENTRIES = [[1.0, 2.0, 3.0], [], [4.0, 5.0]]
SCALAR_VALUE = 7.0

JAGGED_EXPRESSIONS = [
    # Reductions, one value per entry, and 0 for the empty one
    "Sum$(v)",
    "Min$(v)",
    "Max$(v)",
    "Length$(v)",
    "Max$(v) - Min$(v)",
    "Sum$(v > 2)",
    # Indexing: no value at all for an entry too short to have the position
    "v[0]",
    "v[1]",
    "v[2]",
    # Element-wise, with a per-entry scalar broadcast against the jagged branch
    "s + v",
    "v * s",
    "Sum$(v) + v",
    "TMath::Sqrt(v)",
    "v > 2 && v < 5",
    "!(v > 2)",
    # Integer branch: logical operators are logical, and / is true division
    "!n",
    "n && 2",
    "n ** 2",
    "n / 2",
    # Booleans count as 0 and 1 in arithmetic
    "(v > 2) + (v > 1)",
    "(v > 2) - (v > 4)",
    "-(v > 2)",
    "(v > 1) * v",
    "Sum$((v > 1) + (v > 3))",
    "(s > 1) + (s > 8) == 1",
]


@pytest.fixture(scope="module")
def jagged_tree():
    tree = ROOT.TTree("jagged", "jagged")
    size = array.array("i", [0])
    values = array.array("d", [0.0] * max(map(len, JAGGED_ENTRIES)))
    scalar = array.array("d", [SCALAR_VALUE])
    tree.Branch("n", size, "n/I")
    tree.Branch("v", values, "v[n]/D")
    tree.Branch("s", scalar, "s/D")
    for entry in JAGGED_ENTRIES:
        size[0] = len(entry)
        values[: len(entry)] = array.array("d", entry)
        tree.Fill()
    tree._formulate_buffers = (size, values, scalar)
    return tree


def ttree_instances(tree, expression: str) -> list[list[float]]:
    """Every value TTreeFormula produces, entry by entry."""
    formula = ROOT.TTreeFormula("f", expression, tree)
    assert formula.GetNdim() != 0, f"ROOT failed to compile {expression!r}"
    instances = []
    for entry in range(tree.GetEntries()):
        tree.GetEntry(entry)
        instances.append([formula.EvalInstance(i) for i in range(formula.GetNdata())])
    return instances


def as_instances(result) -> list[list[float]]:
    """formulate's result in the same shape: a missing value is no instance."""
    instances = []
    for row in ak.to_list(result):
        if row is None:
            instances.append([])
        elif isinstance(row, list):
            instances.append([float(value) for value in row])
        else:
            instances.append([float(row)])
    return instances


# The expressions above that the NumExpr engine can also run: it has no
# indexing or Length$, can reduce only as the outermost operation, and its
# operators are NumExpr's own, which are bitwise on integers, refuse negative
# integer powers and add booleans as a logical OR.
NUMEXPR_JAGGED_EXPRESSIONS = [
    "Sum$(v)",
    "Min$(v)",
    "Max$(v)",
    "Sum$(v > 2)",
    "s + v",
    "v * s",
    "TMath::Sqrt(v)",
    "v > 2 && v < 5",
    "!(v > 2)",
]


@pytest.mark.parametrize(
    ("expr", "engine"),
    [(expr, "python") for expr in JAGGED_EXPRESSIONS]
    + [(expr, "numexpr") for expr in NUMEXPR_JAGGED_EXPRESSIONS],
)
def test_evaluate_matches_ttreeformula_on_jagged_branches(expr, engine, jagged_tree):
    data = {
        "v": ak.Array(JAGGED_ENTRIES),
        "n": np.array([len(entry) for entry in JAGGED_ENTRIES], dtype=np.int32),
        "s": np.full(len(JAGGED_ENTRIES), SCALAR_VALUE),
    }
    expected = ttree_instances(jagged_tree, expr)
    got = as_instances(formulate.evaluate(expr, data, syntax="root", engine=engine))
    assert len(got) == len(expected)
    for entry, (left, right) in enumerate(zip(expected, got, strict=True)):
        assert len(left) == len(right), f"{expr!r}, entry {entry}: {left} != {right}"
        for a, b in zip(left, right, strict=True):
            assert_same_value(a, b, f"{expr!r}, entry {entry}")


@pytest.mark.parametrize("expr", ["Sum$(s)", "Length$(s)"])
def test_scalar_branch_reductions_differ_from_root(expr, jagged_tree):
    """The documented exception: ROOT reduces a scalar branch entry by entry,
    leaving it unchanged, while a 1-D array is reduced as a whole."""
    data = {"s": np.full(len(JAGGED_ENTRIES), SCALAR_VALUE)}
    per_entry = ttree_instances(jagged_tree, expr)
    assert len({value for (value,) in per_entry}) == 1
    assert formulate.evaluate(expr, data, syntax="root").shape == ()


def test_division_by_zero_differs_from_root(jagged_tree):
    """TTreeFormula special-cases a zero divisor and gives 0; NumExpr, NumPy and
    evaluate() give inf. (ROOT's own ** does not: n ** -1 is inf there too.)"""
    expected_root = [[1 / 3], [0.0], [0.5]]
    assert ttree_instances(jagged_tree, "1 / n") == expected_root
    data = {"n": np.array([len(entry) for entry in JAGGED_ENTRIES], dtype=np.int32)}
    with pytest.warns(RuntimeWarning, match="divide by zero"):
        result = formulate.evaluate("1 / n", data, syntax="root", engine="python")
    assert result.tolist() == [1 / 3, math.inf, 0.5]
    result = formulate.evaluate("1 / n", data, syntax="root", engine="numexpr")
    assert result.tolist() == [1 / 3, math.inf, 0.5]


def test_negative_integer_power_matches_root(jagged_tree):
    """ROOT computes `n ** -1` in double (giving inf for n == 0), and the
    Python engine matches it via ToFloat while preserving NumPy's warning."""
    expected = ttree_instances(jagged_tree, "n ** -1")
    data = {"n": np.array([len(entry) for entry in JAGGED_ENTRIES], dtype=np.int32)}
    with pytest.warns(RuntimeWarning, match="divide by zero"):
        got = as_instances(
            formulate.evaluate("n ** -1", data, syntax="root", engine="python")
        )
    assert len(got) == len(expected)
    for entry, ((a,), (b,)) in enumerate(zip(expected, got, strict=True)):
        assert_same_value(a, b, f"'n ** -1', entry {entry}")


# --- evaluate() on doubly nested and multi-dimensional branches ---
#
# ROOT's reductions take in everything in an entry, however deeply nested:
# Sum$ of a vector<vector<double>> totals every inner vector, and Length$
# counts all of their values. The same goes for a fixed-size `f[2][3]/D`.

NESTED_ENTRIES = [[[1.0, 2.0], [3.0]], [], [[], [4.0]], [[5.0, 6.0, 7.0], [8.0], [9.0]]]
FIXED_SHAPE = (2, 3)


@pytest.fixture(scope="module")
def nested_tree():
    tree = ROOT.TTree("nested", "nested")
    nested = ROOT.std.vector(ROOT.std.vector("double"))()
    fixed = array.array("d", [0.0] * math.prod(FIXED_SHAPE))
    tree.Branch("w", nested)
    tree.Branch("f", fixed, "f[2][3]/D")
    for entry_number, entry in enumerate(NESTED_ENTRIES):
        nested.clear()
        for values in entry:
            inner = ROOT.std.vector("double")()
            for value in values:
                inner.push_back(value)
            nested.push_back(inner)
        for position in range(len(fixed)):
            fixed[position] = 10.0 * entry_number + position
        tree.Fill()
    tree._formulate_buffers = (nested, fixed)
    return tree


NESTED_EXPRESSIONS = [
    "Sum$(w)",
    "Min$(w)",
    "Max$(w)",
    "Length$(w)",
    "Sum$(w > 2)",
    "w[1]",
    "Sum$(f)",
    "Min$(f)",
    "Max$(f)",
    "Length$(f)",
    "f[1]",
    "f[0][2]",
]


# Those the NumExpr engine can also run; see NUMEXPR_JAGGED_EXPRESSIONS.
NUMEXPR_NESTED_EXPRESSIONS = [
    "Sum$(w)",
    "Min$(w)",
    "Max$(w)",
    "Sum$(w > 2)",
    "Sum$(f)",
    "Min$(f)",
    "Max$(f)",
]


@pytest.mark.parametrize(
    ("expr", "engine"),
    [(expr, "python") for expr in NESTED_EXPRESSIONS]
    + [(expr, "numexpr") for expr in NUMEXPR_NESTED_EXPRESSIONS],
)
def test_evaluate_matches_ttreeformula_on_nested_branches(expr, engine, nested_tree):
    # Filled as the tree is: position p of entry e holds 10 * e + p.
    positions = np.arange(math.prod(FIXED_SHAPE), dtype=np.float64)
    tens = 10.0 * np.arange(len(NESTED_ENTRIES))[:, np.newaxis]
    data = {
        "w": ak.Array(NESTED_ENTRIES),
        "f": (tens + positions).reshape(len(NESTED_ENTRIES), *FIXED_SHAPE),
    }
    expected = ttree_instances(nested_tree, expr)
    got = as_instances(formulate.evaluate(expr, data, syntax="root", engine=engine))
    assert got == expected


def test_indexing_an_empty_nested_entry_differs_from_root(nested_tree):
    """`w[0]` has no value in an entry with no inner vectors, so its Sum$ is
    missing in formulate, and 0 in ROOT, which reduces nothing."""
    assert ttree_instances(nested_tree, "Sum$(w[0])")[1] == [0.0]
    result = formulate.evaluate(
        "Sum$(w[0])", {"w": ak.Array(NESTED_ENTRIES)}, syntax="root"
    )
    assert result.to_list()[1] is None


# --- evaluate() on unsigned branches ---
#
# TTreeFormula computes in floating point, so an unsigned branch goes below
# zero like any other. NumPy alone would keep it unsigned, and wrap around.

UNSIGNED_VALUES = [0, 1, 3, 2**32 - 1]


@pytest.fixture(scope="module")
def unsigned_tree():
    tree = ROOT.TTree("unsigned", "unsigned")
    value = array.array("I", [0])
    tree.Branch("u", value, "u/i")
    for entry in UNSIGNED_VALUES:
        value[0] = entry
        tree.Fill()
    tree._formulate_buffers = (value,)
    return tree


@pytest.mark.parametrize("engine", ["python", "numexpr"])
@pytest.mark.parametrize("expr", ["u - 1", "u - 5", "-u", "u * 2", "u / 2"])
def test_evaluated_unsigned_branch_matches_root(expr, engine, unsigned_tree):
    """ROOT computes in double, so an unsigned branch can go negative. The
    Python engine reads it as float64 in ROOT syntax, and the NumExpr engine
    widens uint32 to int64."""
    data = {"u": np.array(UNSIGNED_VALUES, dtype=np.uint32)}
    expected = [value for (value,) in ttree_instances(unsigned_tree, expr)]
    got = formulate.evaluate(expr, data, syntax="root", engine=engine)
    assert got.tolist() == expected


# --- Bitwise and logical operators on integers ---
#
# NumExpr's '&', '|' and '~' are bitwise on integers, and logical only on
# booleans.  ROOT's '&&', '||' and '!' are logical on any number, and
# TTreeFormula also has a bitwise '&' and '|' (but no '~').  formulate keeps the
# two families apart, so a bit mask converts to a bit mask.
#
# TFormula cannot be used here either: like '%', '&' and '|' do not compile on
# the doubles it evaluates.  TTreeFormula truncates the operands to integers,
# which is exact for the integer branches these tests use.

FLAG_VALUES = [0, 1, 2, 4, 5, 6, 12, 255, 2**40 + 4]


@pytest.fixture(scope="module")
def flags_tree():
    tree = ROOT.TTree("flags", "flags")
    flags = array.array("q", [0])
    tree.Branch("flags", flags, "flags/L")
    for value in FLAG_VALUES:
        flags[0] = value
        tree.Fill()
    tree._formulate_buffers = (flags,)
    return tree


def tree_eval(expression: str, tree) -> list[float]:
    formula = ROOT.TTreeFormula("f", expression, tree)
    assert formula.GetNdim() != 0, f"ROOT failed to compile {expression!r}"
    values = []
    for index in range(tree.GetEntries()):
        tree.GetEntry(index)
        values.append(formula.EvalInstance())
    return values


def numexpr_eval_flags(expression: str) -> list[float]:
    flags = np.array(FLAG_VALUES, dtype=np.int64)
    return [float(v) for v in numexpr.evaluate(expression, local_dict={"flags": flags})]


BIT_MASKS_NUMEXPR = [
    "flags & 4",
    "(flags & 4) != 0",
    # '&' binds tighter than '!=' in NumExpr; ROOT needs the parentheses
    "flags & 4 != 0",
    "flags | 2",
    "(flags & 3) == 1",
    "flags & 6 | 1",
    "(flags & 4) + (flags | 1)",
]


@pytest.mark.parametrize("expr", BIT_MASKS_NUMEXPR, ids=lambda x: x)
def test_numexpr_bit_mask_evaluates_the_same_in_root(expr, flags_tree):
    assert tree_eval(
        formulate.from_numexpr(expr).to_root(), flags_tree
    ) == numexpr_eval_flags(expr)


BIT_MASKS_ROOT = [
    "flags & 4",
    "(flags & 4) != 0",
    # '&' binds looser than '==' in ROOT, as in C++: this is flags & 1
    "flags & 4 == 4",
    "flags | 2",
    "flags & 6 | 1",
    "(flags & 4) != 0 && flags > 1",
]


@pytest.mark.parametrize("expr", BIT_MASKS_ROOT, ids=lambda x: x)
def test_root_bit_mask_evaluates_the_same_in_numexpr(expr, flags_tree):
    assert tree_eval(expr, flags_tree) == numexpr_eval_flags(
        formulate.from_root(expr).to_numexpr()
    )


def test_bit_mask_is_not_a_logical_and(flags_tree):
    """What formulate used to emit for ``(flags & 4) != 0``: ROOT's '&&' is
    logical, so the mask is lost and every nonzero value passes."""
    bitwise = numexpr_eval_flags("(flags & 4) != 0")
    assert tree_eval("(flags & 4) != 0", flags_tree) == bitwise
    assert tree_eval("(flags && 4) != 0", flags_tree) != bitwise


def test_ttreeformula_has_no_bitwise_not(flags_tree):
    """The premise for refusing to convert NumExpr's '~' to ROOT."""
    assert ROOT.TTreeFormula("f", "~flags", flags_tree).GetNdim() == 0
    with pytest.raises(ValueError, match="not supported in ROOT"):
        formulate.from_numexpr("~flags").to_root()


@pytest.mark.parametrize("engine", ["python", "numexpr"])
@pytest.mark.parametrize(
    ("expr", "syntax"),
    [(expr, "numexpr") for expr in BIT_MASKS_NUMEXPR]
    + [(expr, "root") for expr in BIT_MASKS_ROOT],
    ids=lambda x: x,
)
def test_evaluated_bit_mask_matches_root(expr, syntax, engine, flags_tree):
    parsed = getattr(formulate, f"from_{syntax}")(expr)
    flags = np.array(FLAG_VALUES, dtype=np.int64)
    result = formulate.evaluate(parsed, {"flags": flags}, engine=engine)
    assert tree_eval(parsed.to_root(), flags_tree) == [float(v) for v in result]


@pytest.mark.parametrize("expr", ["flags && 4", "flags || 0", "!flags"])
def test_evaluated_logical_operators_on_integers(expr, flags_tree):
    """The Python engine computes ROOT's logical operators as ROOT does; the
    NumExpr engine runs NumExpr's bitwise ones, as documented."""
    data = {"flags": np.array(FLAG_VALUES, dtype=np.int64)}
    expected = tree_eval(expr, flags_tree)
    got = formulate.evaluate(expr, data, syntax="root")
    assert [float(v) for v in got] == expected
    got = formulate.evaluate(expr, data, syntax="root", engine="numexpr")
    assert [float(v) for v in got] != expected


LOGICAL_ON_BOOLEANS = [
    "(flags > 1) && (flags < 10)",
    "(flags < 1) || (flags > 10)",
    "!(flags > 4)",
]


@pytest.mark.parametrize("expr", LOGICAL_ON_BOOLEANS, ids=lambda x: x)
def test_logical_operators_on_booleans_agree(expr, flags_tree):
    """NumExpr has no logical operators, so ROOT's become its bitwise ones,
    which agree with them on booleans: the common case of combining cuts."""
    assert tree_eval(expr, flags_tree) == numexpr_eval_flags(
        formulate.from_root(expr).to_numexpr()
    )


@pytest.mark.parametrize("expr", ["flags && 4", "flags || 0", "!flags"])
def test_logical_operators_on_integers_disagree(expr, flags_tree):
    """... and disagree on integers.  This is the documented caveat; the test
    pins it so it stays visible."""
    assert tree_eval(expr, flags_tree) != numexpr_eval_flags(
        formulate.from_root(expr).to_numexpr()
    )


# --- Dotted branch names, against TTreeFormula ---
#
# What TTreeFormula makes of `a.b` depends on how the tree was written, and
# formulate never sees the tree, only what was read from it. These are checked
# against the arrays uproot's tree.arrays() gives for the same tree: a split
# object's sub-branch is a flat field named as the sub-branch is ("jet.pt"), a
# leaf-list branch is a record of its leaves (b.x and b.y), and a branch with a
# single leaf is a plain array under the branch's name, whatever the leaf is
# called.

DOTTED_ENTRIES = 3


@pytest.fixture(scope="module")
def dotted_tree():
    if not hasattr(ROOT, "FormulateJet"):
        ROOT.gInterpreter.Declare("struct FormulateJet { float pt; float eta; };")
    tree = ROOT.TTree("dotted", "dotted")
    jet = ROOT.FormulateJet()
    leaves = array.array("d", [0.0, 0.0])
    header = array.array("d", [0.0])
    branch_cx = array.array("d", [0.0])
    leaf_cx = array.array("d", [0.0])
    tree.Branch("jet.", jet)  # a split object: sub-branches jet.pt and jet.eta
    tree.Branch("b", leaves, "x/D:y/D")
    tree.Branch("header_0.30_cc_asy_PT", header, "header_0.30_cc_asy_PT/D")
    tree.Branch("c.x", branch_cx, "c.x/D")
    tree.Branch("c", leaf_cx, "x/D")
    for i in range(DOTTED_ENTRIES):
        jet.pt, jet.eta = 10.0 + i, 0.5 * i
        leaves[0], leaves[1] = 100.0 + i, 200.0 + i
        header[0] = 0.25 + i
        branch_cx[0], leaf_cx[0] = 7.0 + i, 70.0 + i
        tree.Fill()
    tree._formulate_buffers = (jet, leaves, header, branch_cx, leaf_cx)
    return tree


def dotted_arrays():
    """What uproot's tree.arrays() gives for `dotted_tree`."""
    entries = range(DOTTED_ENTRIES)
    return ak.Array(
        {
            "jet.pt": [10.0 + i for i in entries],
            "jet.eta": [0.5 * i for i in entries],
            "b": {"x": [100.0 + i for i in entries], "y": [200.0 + i for i in entries]},
            "header_0.30_cc_asy_PT": [0.25 + i for i in entries],
            "c.x": [7.0 + i for i in entries],
            "c": [70.0 + i for i in entries],
        }
    )


@pytest.mark.parametrize(
    "expr",
    [
        "jet.pt * 2",
        "jet.pt * jet.eta",
        "b.x + b.y",
        "jet.pt + b.x",
        "header_0.30_cc_asy_PT * 2",
        "header_0.30_cc_asy_PT + jet.pt",
    ],
)
@pytest.mark.parametrize("engine", ["python", "numexpr"])
def test_dotted_names_match_ttreeformula(expr, engine, dotted_tree):
    expected = ttree_instances(dotted_tree, expr)
    got = as_instances(
        formulate.evaluate(expr, dotted_arrays(), syntax="root", engine=engine)
    )
    assert got == expected


def test_a_branch_named_like_a_leaf_differs_from_root(dotted_tree):
    """With both a branch `c.x` and a branch `c` whose leaf is `x`, ROOT reads
    `c.x` as the leaf, whichever branch came first. The arrays have only the
    branch: a single-leaf branch is read under the branch's name. That is
    what uproot's own expressions read too."""
    assert ttree_instances(dotted_tree, "c.x") == [[70.0], [71.0], [72.0]]
    result = formulate.evaluate("c.x", dotted_arrays(), syntax="root")
    assert result.to_list() == [7.0, 8.0, 9.0]
