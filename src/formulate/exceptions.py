# Licensed under a 3-clause BSD style license, see LICENSE.

"""Parse failures, and the hints attached to them.

The parsers report a syntax error as a :class:`ParseError` whose message shows
where parsing stopped and, where a common mistake is recognisable, how to fix
it. The hints are heuristics over the source text, so they can suggest
something that is not the actual problem; the underlying lark error is always
included as well, and kept on the exception as
:attr:`ParseError.lark_error`.
"""

import re

import lark


class ParseError(SyntaxError):
    """Raised when an expression cannot be parsed.

    That includes an expression the grammar accepts but that names something
    that cannot be a symbol (a reserved word such as ``lambda`` or ``None``)
    or passes arguments to a constant.

    :param message: the human-readable report: where parsing stopped, any
        suggestions, and the underlying lark message.
    :param lark_error: the error raised by lark, kept for programmatic access
        to details such as the line and column, or ``None`` if the exception
        was unpickled (lark's errors are not picklable) or was not raised by
        lark.
    """

    def __init__(self, message: str, lark_error: lark.LarkError | None = None) -> None:
        super().__init__(message)
        self.lark_error = lark_error

    def __reduce__(self) -> tuple[type["ParseError"], tuple[str, None]]:
        # lark's error objects hold unpicklable parser internals, so drop
        # lark_error on pickle; the formatted lark message is already in msg.
        return (type(self), (self.msg, None))


class UnknownNameError(ValueError):
    """Raised when an expression names an unknown function, constant, or namespace.

    :param message: the human-readable error message.
    :param name: the unknown function, constant, or namespace name.
    """

    def __init__(self, message: str, name: str) -> None:
        # Both go into args so the error survives pickling, as it must to
        # cross from a multiprocessing or dask worker: unpickling calls
        # cls(*args).
        super().__init__(message, name)
        self.name = name

    def __str__(self) -> str:
        return str(self.args[0])


def _build_parse_error(
    exp: str, error: lark.LarkError, suggestions: list[str]
) -> ParseError:
    msg = ""
    if isinstance(error, lark.UnexpectedInput):
        msg += "There was an error parsing the expression at or near this location\n"
        msg += error.get_context(exp)
    if suggestions:
        msg += "\nHere are some suggestions for how to fix the error:\n"
        msg += "\n".join(suggestions)
        msg += "\n"
    else:
        msg += "\nNo suggestions available.\n"
    msg += "\nHere is the Lark error message:\n"
    msg += str(error)
    return ParseError(msg, error)


_STRING_RE = re.compile(r'"(?:[^"\\\n\r]|\\.)*"|\'(?:[^\'\\\n\r]|\\.)*\'')
_CONDITIONAL_RE = re.compile(r"\bif\b.*\belse\b", re.DOTALL)
_STATEMENT_RE = re.compile(
    r";|(?<![=!<>])=(?!=)|<<=|>>=|\b(?:import|from|def|class|return|pass|del|raise|assert|for|while|with|try|global|nonlocal|yield)\b"
)
_COMPARISON_RE = re.compile(r"<=|>=|==|!=|(?<!<)<(?![<=])|(?<!>)>(?![>=])")
_COMBINER_RE = re.compile(r"\band\b|\bor\b|&&|\|\||[&|,;]")


def debug_root(exp: str, error: lark.LarkError) -> ParseError:
    """Turn a lark failure on a ROOT expression into a :class:`ParseError`.

    Suggests ``!`` when the expression contains NumExpr's ``~``, which ROOT
    does not have. ``&`` and ``|`` are not flagged: ROOT reads them as the
    bitwise operators they are in NumExpr, so they parse.

    :param exp: the expression that failed to parse.
    :param error: the error lark raised for it.
    """
    suggestions = []
    if "~" in exp:
        suggestions.append(
            "- ROOT has no bitwise '~'. Use '!' if a logical NOT was meant."
        )
    # A lone ':', so that the '::' of TMath::Sqrt does not trigger this.
    if re.search(r"(?<!:):(?!:)", exp):
        suggestions.append(
            "- ':' separates the expressions of a TTree::Draw and is only "
            "allowed between whole expressions, not inside parentheses or "
            "function arguments."
        )
    if "//" in exp:
        suggestions.append("- ROOT does not support floor division '//'.")
    if "<<" in exp or ">>" in exp:
        suggestions.append("- ROOT does not support bit-shift operators ('<<', '>>').")
    if _CONDITIONAL_RE.search(exp):
        suggestions.append("- ROOT does not support Python 'if'/'else' expressions.")
    return _build_parse_error(exp, error, suggestions)


def debug_numexpr(
    exp: str, error: lark.LarkError, *, root_hint: str | None = None
) -> ParseError:
    """Turn a lark failure on a NumExpr expression into a :class:`ParseError`.

    Suggests the NumExpr spelling of the logical operators when the expression
    contains the ROOT or Python one, and points out chained comparisons, which
    NumExpr does not support.

    :param exp: the expression that failed to parse.
    :param error: the error lark raised for it.
    :param root_hint: how to read `exp` as ROOT instead, given only if it is
        valid ROOT syntax; it is then the first suggestion.
    """
    suggestions = []
    if root_hint is not None:
        suggestions.append(
            f"- This is valid ROOT syntax. If it was written for ROOT, {root_hint}."
        )
    if "&&" in exp or " and " in exp:
        suggestions.append("- Use '&' instead of '&&' or 'and'.")
    if "||" in exp or " or " in exp:
        suggestions.append("- Use '|' instead of '||' or 'or'.")
    if re.search(r"!(?!\=)", exp):
        suggestions.append("- Use '~' instead of '!'.")
    if "//" in exp:
        suggestions.append("- NumExpr does not support floor division '//'.")
    if "<<" in exp or ">>" in exp:
        suggestions.append(
            "- NumExpr does not support bit-shift operators ('<<', '>>')."
        )
    if _CONDITIONAL_RE.search(exp):
        suggestions.append(
            "- NumExpr does not support 'if'/'else' expressions; "
            "use 'where(c, a, b)' instead."
        )
    if any(comp in exp for comp in ["<", ">", "==", "!="]):
        suggestions.append(
            "- Make sure you don't have chained comparisons "
            "(e.g., 'a < b < c'), as these are not supported."
        )
    return _build_parse_error(exp, error, suggestions)


def debug_python(
    exp: str, error: lark.LarkError, *, root_hint: str | None = None
) -> ParseError:
    """Turn a lark failure on a Python expression into a :class:`ParseError`.

    Reports statements (and empty input) as expecting a single expression, and
    suggests ``&``/``|``/``~``, ``(a < b) & (b < c)`` and ``where(c, a, b)``
    for unsupported Python logical keywords, chained comparisons and
    conditional expressions.

    :param exp: the expression that failed to parse.
    :param error: the error lark raised for it.
    :param root_hint: how to read `exp` as ROOT instead, given only if it is
        valid ROOT syntax; it is then the first suggestion.
    """
    suggestions = []
    if root_hint is not None:
        suggestions.append(
            f"- This is valid ROOT syntax. If it was written for ROOT, {root_hint}."
        )
    # Strip quoted strings so characters inside them (e.g. get("a=b") +) do not
    # trigger false-positive hints.
    stripped = _STRING_RE.sub("''", exp)
    if not stripped.strip() or _STATEMENT_RE.search(stripped):
        suggestions.append(
            "- Statements are not supported: expected a single expression."
        )
    if "&&" in stripped or re.search(r"\band\b", stripped):
        suggestions.append("- Use '&' instead of '&&' or 'and'.")
    if "||" in stripped or re.search(r"\bor\b", stripped):
        suggestions.append("- Use '|' instead of '||' or 'or'.")
    if re.search(r"!(?!=)|\bnot\b", stripped):
        suggestions.append("- Use '~' instead of '!' or 'not'.")
    if _CONDITIONAL_RE.search(stripped):
        suggestions.append(
            "- Conditional expressions ('a if c else b') are not supported; "
            "use 'where(c, a, b)' instead."
        )
    if any(
        len(_COMPARISON_RE.findall(part)) >= 2 for part in _COMBINER_RE.split(stripped)
    ):
        suggestions.append(
            "- Chained comparisons (e.g., 'a < b < c') are not supported; "
            "write '(a < b) & (b < c)' instead."
        )
    return _build_parse_error(exp, error, suggestions)
