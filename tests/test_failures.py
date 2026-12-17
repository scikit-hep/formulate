"""Error reporting: not just which inputs are rejected, but how helpfully.

Covers the quality of the failure: the exception type, the message, and the
suggestions attached to it.
"""

from __future__ import annotations

import pickle

import lark
import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

import formulate
from formulate.exceptions import ParseError, UnknownNameError, _build_parse_error

# --- Semantic errors raised by the AST builder after a successful parse ---


def test_unknown_name_error_is_exported_and_subclasses_value_error():
    assert formulate.UnknownNameError is UnknownNameError
    assert issubclass(UnknownNameError, ValueError)


def test_unknown_name_error_survives_pickling():
    with pytest.raises(UnknownNameError) as excinfo:
        formulate.from_root("unknownfunc(a)")
    error = excinfo.value
    restored = pickle.loads(pickle.dumps(error))
    assert type(restored) is UnknownNameError
    assert restored.name == "unknownfunc"
    assert str(restored) == str(error)
    assert "unknownfunc" in str(error)
    assert "Unknown function or constant" in str(error)


def test_unknown_namespace_raises():
    # Only "tmath" is a recognized namespace; anything else is an error
    with pytest.raises(UnknownNameError, match="Unknown namespace") as excinfo:
        formulate.from_root("foo::sqrt(a)")
    assert excinfo.value.name == "foo"


def test_too_many_namespace_parts_raises():
    # A::B::C has three namespace segments, which is not supported
    with pytest.raises(
        UnknownNameError, match="Unknown function or constant"
    ) as excinfo:
        formulate.from_root("A::B::C(a)")
    assert excinfo.value.name == "A::B::C"


def test_unknown_function_name_raises():
    # A syntactically valid call to a function formulate does not know
    with pytest.raises(
        UnknownNameError, match="Unknown function or constant"
    ) as excinfo:
        formulate.from_root("unknownfunc(a)")
    assert excinfo.value.name == "unknownfunc"

    with pytest.raises(
        UnknownNameError, match="Unknown function or constant"
    ) as excinfo:
        formulate.from_numexpr("unknownfunc(a)")
    assert excinfo.value.name == "unknownfunc"

    with pytest.raises(
        UnknownNameError, match="Unknown function or constant"
    ) as excinfo:
        formulate.from_root("TMath::NoSuchFunc(a)")
    assert excinfo.value.name == "nosuchfunc"


def test_constant_called_with_arguments_raises():
    # pi is a constant; calling it like a function is an error
    with pytest.raises(ParseError, match="should not have arguments"):
        formulate.from_root("pi(a)")


@pytest.mark.parametrize("keyword", ["class", "lambda", "import", "None", "def"])
def test_python_keyword_as_symbol_raises(keyword):
    # Symbols become Python identifiers downstream, so keywords are rejected
    with pytest.raises(ParseError, match="not a valid symbol"):
        formulate.from_root(keyword)


def test_python_keyword_inside_a_dotted_name_raises():
    with pytest.raises(ParseError, match="not a valid symbol"):
        formulate.from_root("tree.class")


def test_python_keyword_after_a_digit_led_part_raises():
    with pytest.raises(ParseError, match="not a valid symbol"):
        formulate.from_root("cone_0.30.class")


def test_unknown_dollar_suffix_raises():
    # foo$ ends with $ but "foo" is not a known array function
    with pytest.raises(ParseError, match="not a valid symbol"):
        formulate.from_root("foo$")


# --- Parse errors ---


@pytest.mark.parametrize("expr", ["", "   ", "\t\n"])
def test_blank_expressions_are_rejected(expr):
    with pytest.raises(ParseError):
        formulate.from_root(expr)
    with pytest.raises(ParseError):
        formulate.from_numexpr(expr)
    with pytest.raises(ParseError, match="expected a single expression"):
        formulate.from_python(expr)


@pytest.mark.parametrize(
    "expr",
    [
        pytest.param("a ? b : c", id="ternary-operator"),
        pytest.param("a ?? b", id="null-coalescing-operator"),
        pytest.param("a@b", id="matrix-multiplication-operator"),
        pytest.param("a#b", id="comment-character"),
        pytest.param("a`b", id="backtick"),
        pytest.param("a\\b", id="backslash"),
        pytest.param("a;b", id="statement-separator"),
        pytest.param("a$b", id="bare-dollar-sign"),
    ],
)
def test_unsupported_syntax_is_rejected(expr):
    with pytest.raises(ParseError):
        formulate.from_root(expr)
    with pytest.raises(ParseError):
        formulate.from_numexpr(expr)


def test_parse_error_keeps_the_underlying_lark_error():
    with pytest.raises(ParseError) as excinfo:
        formulate.from_root("a +")
    assert isinstance(excinfo.value, SyntaxError)
    assert isinstance(excinfo.value.lark_error, lark.LarkError)
    assert excinfo.value.__cause__ is excinfo.value.lark_error
    assert excinfo.value.msg == str(excinfo.value)
    assert excinfo.value.args == (str(excinfo.value),)


def test_parse_error_points_at_the_offending_location():
    with pytest.raises(ParseError) as excinfo:
        formulate.from_numexpr("a && b")
    message = str(excinfo.value)
    assert "at or near this location" in message
    # get_context() echoes the source with a caret under the bad token
    assert "a && b" in message
    assert "^" in message


def test_parse_error_says_so_when_it_has_no_suggestions():
    with pytest.raises(ParseError, match="No suggestions available"):
        formulate.from_root("a +")


# --- Suggestions ---


@pytest.mark.parametrize(
    ("expr", "suggestion"),
    [
        ("~a", "ROOT has no bitwise '~'. Use '!' if a logical NOT was meant."),
        ("(a:b)+c", "':' separates the expressions of a TTree::Draw"),
        ("a // b", "ROOT does not support floor division '//'."),
        ("a << 1", "ROOT does not support bit-shift operators ('<<', '>>')."),
        ("a >> 1", "ROOT does not support bit-shift operators ('<<', '>>')."),
        ("a if c else b", "ROOT does not support Python 'if'/'else' expressions."),
    ],
)
def test_root_suggestions(expr, suggestion):
    with pytest.raises(ParseError) as excinfo:
        formulate.from_root(expr)
    assert suggestion in str(excinfo.value)


@pytest.mark.parametrize(
    ("expr", "suggestion"),
    [
        ("a && b", "Use '&' instead of '&&' or 'and'."),
        ("a and b", "Use '&' instead of '&&' or 'and'."),
        ("a || b", "Use '|' instead of '||' or 'or'."),
        ("a or b", "Use '|' instead of '||' or 'or'."),
        ("!a", "Use '~' instead of '!'."),
        ("a // b", "NumExpr does not support floor division '//'."),
        ("a << 1", "NumExpr does not support bit-shift operators ('<<', '>>')."),
        ("a >> 1", "NumExpr does not support bit-shift operators ('<<', '>>')."),
        ("a if c else b", "use 'where(c, a, b)' instead."),
        ("a < b < c", "chained comparisons"),
    ],
)
def test_numexpr_suggestions(expr, suggestion):
    with pytest.raises(ParseError) as excinfo:
        formulate.from_numexpr(expr)
    assert suggestion in str(excinfo.value)


@pytest.mark.parametrize(
    "statement",
    [
        "z = x",
        "z += 1",
        "z <<= 1",
        "z >>= 1",
        "x; y",
        "import math",
        "from math import sqrt",
        "def f(): pass",
        "class C: pass",
        "return x",
        "return (x)",
        "pass",
        "del x",
        "del(x)",
        "for",
        "for(x)",
        "while",
        "with",
        "try",
        "raise ValueError",
        "assert x",
        "assert(x)",
    ],
)
def test_python_statements_report_expected_single_expression(statement):
    with pytest.raises(ParseError, match="expected a single expression"):
        formulate.from_python(statement)


@pytest.mark.parametrize(
    ("expr", "suggestion"),
    [
        ("a and b", "Use '&' instead of '&&' or 'and'."),
        ("a && b", "Use '&' instead of '&&' or 'and'."),
        ("a or b", "Use '|' instead of '||' or 'or'."),
        ("a || b", "Use '|' instead of '||' or 'or'."),
        ("not a", "Use '~' instead of '!' or 'not'."),
        ("not (a > 1)", "Use '~' instead of '!' or 'not'."),
        ("not(a)", "Use '~' instead of '!' or 'not'."),
        ("!a", "Use '~' instead of '!' or 'not'."),
        ("a < b < c", "write '(a < b) & (b < c)' instead."),
        ("a if c else b", "use 'where(c, a, b)' instead."),
    ],
)
def test_python_suggestions(expr, suggestion):
    with pytest.raises(ParseError) as excinfo:
        formulate.from_python(expr)
    assert suggestion in str(excinfo.value)


def test_python_string_contents_do_not_trigger_false_hints():
    with pytest.raises(ParseError) as excinfo:
        formulate.from_python('get("a=b") +')
    assert "expected a single expression" not in str(excinfo.value)


def test_python_logical_combiner_does_not_trigger_chained_comparison_hint():
    with pytest.raises(ParseError) as excinfo:
        formulate.from_python("(a < b) and (c < d)")
    message = str(excinfo.value)
    assert "Use '&' instead of '&&' or 'and'." in message
    assert "Chained comparisons" not in message


@pytest.mark.parametrize("bad_literal", [r"'\x'", r"'\u12'"])
def test_python_invalid_string_escape_raises_parse_error(bad_literal):
    with pytest.raises(ParseError, match="Invalid string literal"):
        formulate.from_python(bad_literal)
    with pytest.raises(ParseError, match="Invalid string literal"):
        formulate.from_python(f"get({bad_literal})", getter="get")


def test_evaluate_reraises_parse_error_without_lark_error():
    with pytest.raises(ParseError, match="expected a single expression"):
        formulate.evaluate("pass")


def test_python_invalid_symbol_raises_parse_error():
    with pytest.raises(ParseError, match="not a valid symbol"):
        formulate.from_python("None")
    with pytest.raises(ParseError, match="not a valid symbol"):
        formulate.from_python("a.class")


def test_python_parse_error_with_no_suggestions():
    with pytest.raises(ParseError, match="No suggestions available"):
        formulate.from_python("a +")


def test_evaluate_root_hint_with_numexpr_syntax():
    with pytest.raises(ParseError, match="pass syntax='root'"):
        formulate.evaluate("a && b", {"a": [1], "b": [1]}, syntax="numexpr")
    with pytest.raises(ParseError) as excinfo:
        formulate.evaluate("a +", {"a": [1]}, syntax="numexpr")
    assert "pass syntax='root'" not in str(excinfo.value)
    with pytest.raises(ParseError, match="should not have arguments") as excinfo:
        formulate.evaluate("pi(a)", {"a": [1]}, syntax="numexpr")
    assert excinfo.value.lark_error is None


def test_namespace_colons_do_not_trigger_the_multi_out_suggestion():
    """'TMath::' is two colons, not the ':' separator, so a failure that merely
    mentions a namespace must not be blamed on multi-output syntax."""
    with pytest.raises(ParseError) as excinfo:
        formulate.from_root("TMath::Sqrt(x")
    assert "TTree::Draw" not in str(excinfo.value)


def test_not_equal_does_not_trigger_the_bang_suggestion():
    """'!=' contains a '!' but is perfectly valid, so suggesting '~' would be
    misleading."""
    with pytest.raises(ParseError) as excinfo:
        formulate.from_numexpr("a != ")
    assert "Use '~' instead of '!'." not in str(excinfo.value)


@pytest.mark.parametrize("expr", ["a & b | c", "a&&b&c", "a||b|c"])
def test_bitwise_operators_parse_in_root(expr):
    """ROOT has a bitwise '&' and '|', so they are not mistakes to correct."""
    formulate.from_root(expr)


def test_bitwise_operators_draw_no_suggestion_in_root():
    with pytest.raises(ParseError) as excinfo:
        formulate.from_root("(a & b | c")
    assert "No suggestions available" in str(excinfo.value)


def test_several_suggestions_are_reported_together():
    with pytest.raises(ParseError) as excinfo:
        formulate.from_root("(~a:b)")
    message = str(excinfo.value)
    assert "ROOT has no bitwise '~'." in message
    assert "':' separates the expressions of a TTree::Draw" in message


def test_build_parse_error_without_unexpected_input():
    # When the lark error is not an UnexpectedInput subclass, _build_parse_error
    # should still produce a valid ParseError (just without the location context).
    error = lark.LarkError("some error")
    result = _build_parse_error("a + b", error, ["- Try this fix"])
    assert isinstance(result, ParseError)
    assert "- Try this fix" in str(result)
    assert "at or near" not in str(result)


def test_parse_error_survives_pickling():
    with pytest.raises(ParseError) as excinfo:
        formulate.from_root("a +")
    error = excinfo.value
    assert error.lark_error is not None
    restored = pickle.loads(pickle.dumps(error))
    assert type(restored) is ParseError
    assert isinstance(restored, SyntaxError)
    assert restored.msg == error.msg
    assert str(restored) == str(error)
    assert restored.lark_error is None


# --- Fuzzing ---


@given(st.text(alphabet=st.characters(blacklist_categories=("L", "N")), min_size=1))
@settings(max_examples=1000)
def test_invalid_characters(s):
    """Text made only of punctuation should never parse."""
    # Skip strings that contain only whitespace or valid operators
    assume(not s.isspace())
    # '_' is a valid symbol on its own, and every kind of whitespace is ignored
    # by the grammar rather than rejected, so a string made only of those parses
    # and is not a counterexample.
    assume(not all(c in "+-*/()<>=!&|^~_" or c.isspace() for c in s))

    with pytest.raises(ParseError):
        formulate.from_root(s)

    with pytest.raises(ParseError):
        formulate.from_numexpr(s)


@given(
    st.text(alphabet="(", min_size=1, max_size=10),
    st.text(alphabet=")", min_size=0, max_size=9),
)
@settings(max_examples=1000)
def test_unbalanced_parentheses(open_parens, close_parens):
    """Expressions with more '(' than ')' are always rejected."""
    assume(len(open_parens) > len(close_parens))

    expr = "a" + open_parens + "+b" + close_parens

    with pytest.raises(ParseError):
        formulate.from_root(expr)

    with pytest.raises(ParseError):
        formulate.from_numexpr(expr)
