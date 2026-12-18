# AGENTS.md

This file provides guidance to agents when working with code in this repository.

## What this is

`formulate` converts expressions between ROOT/`TTreeFormula` syntax, NumExpr syntax, and
Python/NumPy syntax. Public API is `formulate.from_python(str)` / `formulate.from_root(str)` /
`formulate.from_numexpr(str)` returning an `AST`, then `.to_root()`, `.to_numexpr()`,
`.to_python()`, or the `.variables` / `.named_constants` / `.unnamed_constants` / `.functions`
properties.
`formulate.evaluate(expression, variables, syntax=, engine=)` (and `AST.evaluate`) computes an
expression on NumPy or awkward arrays instead of converting it (defaulting to `syntax="python"`
and `engine="python"`). There is also a `formulate` CLI (`src/formulate/cli.py`).

## Commands

```bash
pip install -e . --group dev # dev install
prek install                # hook runner; reads .pre-commit-config.yaml

pytest                      # all tests
pytest tests/test_root.py -k tmath_min       # single file / single test
pytest --cov=formulate                       # with coverage; fails under 100%

nox                         # default: lint + pylint + tests
nox -s tests                # tests in an isolated env
nox -s docs -- --serve      # build and serve the Sphinx docs
nox -s coverage
prek run --all-files        # ruff, ruff-format, ty (src only), codespell, zizmor
```

`prek` is a drop-in, much faster reimplementation of `pre-commit` — same
`.pre-commit-config.yaml`, same hook IDs, same subcommands. It is what the `dev` group installs
and what `nox -s lint` runs. pre-commit.ci (configured by the `ci:` block in the config) still
runs `pre-commit` proper on pull requests, so hooks must stay compatible with both. It skips
the `ty` hook, though (`ci.skip`), because that hook runs `uv check`, which needs network
access pre-commit.ci does not allow. `.github/workflows/lint.yml` runs the full hook suite,
`ty` included, and is the only CI that type-checks — it is not a duplicate of pre-commit.ci.

`tests/test_constants.py` is the only file that checks results against ROOT itself, and
`tests/test_evaluate.py` evaluates with both of formulate's engines, NumExpr included.
`test_constants.py` imports `numexpr` at module scope — so `numexpr` is in the `test` group,
not just `docs`, or the suite cannot be collected at all — and `importorskip`s `ROOT`, which
CI installs only on Linux/Python 3.11. So `--group test` runs everything except the ROOT
half, which skips.

## Architecture

Pipeline, in order:

1. **Grammar** — `src/formulate/resources/{python,root,numexpr}_grammar.lark`, parsed by lark's LALR
   parser (cached per backend in `__init__.py`). Each grammar encodes _its own_ language's
   precedence: ROOT follows C++ (bitwise `&`/`|` bind looser than comparisons and `&&`/`||`
   looser still, `^` is exponentiation, `!` is logical not, there is no `~`), NumExpr follows
   Python (`&`/`|` bind tighter than comparisons, `^` is XOR, chained comparisons are rejected),
   and Python adds `//`, `<<`, `>>`, string literals, postfix attribute access (`.attr`,
   never callable), subscripting/slicing (`x[0]`, `x[1:5]`, `x[:, 0]`), keyword arguments
   (`round(x, decimals=1)`), and arbitrary bare user function calls (while still rejecting
   `and`/`or`/`not`, chained comparisons, and `a if c else b` with hints).
   Rule aliases (`-> add`, `-> inv`, `-> multi_out`) are the canonical operator names used
   downstream. Logical and bitwise operators are distinct canonical names: ROOT's `&&`/`||`/`!`
   are `and`/`or`/`inv`, while `&`/`|`/`~`/`^` (bitwise in both languages) are
   `bitand`/`bitor`/`bitnot`/`xor`.
2. **`toast.py`** — walks the lark parse tree and emits the backend-neutral AST. This is where
   surface names are normalized: namespaces (`TMath::`), the trailing `$` on ROOT array
   functions, function aliases (`atan2` → `arctan2`), and constant aliases (`e_num` → `exp1`).
   Unknown names raise here. `toast` itself is one `_traversal.fold` call; `_expand` is what
   handles a single parse-tree node, returning the children still to convert plus a builder
   that assembles the AST node from them.
3. **`AST.py`** — ten frozen dataclass node types (`Literal`, `Symbol`, `UnaryOperator`,
   `BinaryOperator`, `Matrix`, `Attribute`, `Slice`, `Subscript`, `Call`, `ToFloat`) plus a `_Backend` descriptor. A node type implements
   exactly four things: `_children()`, `_format(*parts)` for `str()`,
   `_serializer(backend)`, which returns the builder that joins its already-serialized
   children, and `_evaluator(evaluator)`, the same for computing it (see 5). Every
   traversal lives on the base class and is iterative: `__str__` and `_to_backend` are
   both `_traversal.fold` calls, and `walk` backs `variables` / `named_constants` /
   `unnamed_constants` / `functions`. Nothing here recurses, so depth is bounded by memory, not by the
   stack. **Nodes are deliberately not comparable or hashable**: `__eq__`
   raises and `__hash__` is `None`, because structural equality would call `a + b` and
   `b + a` different expressions while semantic equality is computer algebra, well outside
   what a syntax translator can promise. Compare `str(node)` or a `to_*` rendering instead —
   serialization is canonical, which is what the tests do. The nodes are declared `eq=False`
   so the dataclass does not generate an `__eq__`/`__hash__` that would override that; a new
   node type must repeat it. The three public `to_*` methods just pass the corresponding
   `_Backend` instance (`_ROOT`, `_NUMEXPR`, `_PYTHON`). There is no per-backend visitor
   class — a new backend is a new `_Backend` literal plus new tables. Every node validates in
   `_serializer`, which runs before its children are visited, so an expression with more than
   one unsupported construct reports the outermost one. Keep new checks there: the builder
   `_serializer` returns should only join strings, and moving a check into it would silently
   change which error surfaces.
4. **`identifiers.py`** — the hand-maintained lookup tables. `FUNCTIONS`/`CONSTANTS` are the
   canonical name sets; `ROOT_*`/`NUMEXPR_*`/`PYTHON_*` map canonical names to each backend's
   spelling. A name absent from a backend's table is how "unsupported" is expressed — the
   serializer raises `ValueError` on the `None` lookup.
5. **`_evaluation.py`** — the engines behind `evaluate`, built on the same nodes. The
   `"python"` engine (the default) first calls every node's `_evaluator` over `ast.walk()`,
   which validates the whole tree (support, `ARITIES`, index literals) before any array work,
   then `fold`s with the builders, which dispatch through Python's `operator` module and
   NumPy ufuncs with native Python/NumPy typing (NEP 50 weak scalar typing, preserving pandas
   `Series`, NumPy `object` arrays, and bare variables untouched). Its tables are built lazily
   in `_python_tables` so importing formulate never imports NumPy. ROOT computes in double,
   so `toast` wraps every operand of a ROOT arithmetic operator, and every function argument
   but `Length$`'s, that could be an integer or a boolean in a `ToFloat` node; the Python
   engine converts integers to `float64` and booleans to `float32` there. It is a node, not a
   flag, so it shows in `str()` and a tree that computes differently looks different; every
   `to_*` renders it as its operand. The `"numexpr"` engine renders
   `to_numexpr()` and calls NumExpr (or `ak.numexpr.evaluate` for awkward input) with
   NumExpr's own typing. A reduction must be its outermost node: NumExpr computes only the
   argument, and the Python engine's own reduction reduces it, so reductions never differ
   between the engines. Both engines only call `__contains__` and `__getitem__` on
   `variables` for the names the expression needs. Engine-specific semantics (booleans in
   arithmetic, empty `Min$`, per-entry reductions, typing differences) are documented in
   `docs/guide/evaluation.rst` and `issues.rst`. `extras.py` imports the optional
   NumPy/NumExpr dependencies with an install hint.

Cutting across all of it, `_traversal.py` holds the single bottom-up walk stages 2, 3 and 5
are built on. It is underscore-prefixed because unlike the modules above it names no part of
the conversion — `fold` is a generic utility, is not documented, and nothing outside the
package should import it.

Two invariants worth knowing before editing:

- **The AST is canonical, not any backend's dialect.** Node operator/function strings
  (`"add"`, `"inv"`, `"tmath_min"`) are internal identifiers. Never leak a backend spelling
  into the AST or into `toast.py`. The one record of how something was written is
  `Symbol.bare_name`, the identifier a constant was written as if it was a bare name, which
  evaluation uses only to refuse a variable of that name; no rendering reads it.
- **Serialization is fully parenthesized and deterministic**, which makes the serialized string
  a canonical form. Most tests exploit this: they parse two spellings and assert the output
  strings are identical, rather than evaluating numerically. Changing the parenthesization
  rules (`_Backend.unparenthesized_ops`) will move a lot of expected strings.

### Adding a function or constant

Add the canonical name to `FUNCTIONS`/`CONSTANTS`, then an entry in each backend map where it
is supported, plus any spelling in `FUNCTION_ALIASES` / `CONSTANTS_ALIASES` /
`CONSTANTS_FUNCTION_ALIASES`. `tests/test_identifiers.py` drives every table entry through the
parser and cross-checks the tables against each other, so a declared-but-unmapped name fails
loudly. If the name has both a scalar `TMath::` form and an array `$` form (as with
`Min`/`Max`), it needs the `tmath_`-prefixed qualified variant — see `_get_function_name` —
and an entry in `FUNCTION_DISPLAY_NAMES`, since that canonical name is one nobody writes and
would be meaningless in an error message. A function an evaluation engine can compute also
needs its argument count in `ARITIES`, which both engines check before computing anything;
`tests/test_evaluate.py` fails if an engine runs a function the table lacks. A keyword
argument Python syntax may pass it by name goes in `KEYWORD_ARGUMENTS`; any other is refused.
Each table also carries an attribute docstring, which is what the API page renders; the
name additionally needs a row in the tables in `docs/guide/expressions.rst`, which nothing
checks automatically.

### Docs

`docs/` is Sphinx (RTD theme, `nox -s docs`, `-- --serve` to serve). Two things to know
before editing it:

- **Examples execute at build time.** Narrative pages use `jupyter-execute`, not
  `code-block`, wherever an output is shown, so a stale example fails the build instead of
  lying on the website. Keep it that way — if you add an example with output, run it.
- **Which page owns what.** `guide/expressions.rst` is the reference for every supported
  operator, function and constant, and how each is spelled per backend; `guide/issues.rst`
  is the reference for where the languages disagree. Behaviour changes belong in one of
  those two. API pages are `automodule`/`autodata` over the docstrings, so the docstring is
  where API prose goes, not the `.rst`.

### Unsupported constructs

Anything with no faithful equivalent in the target raises `ValueError` rather than emitting
something subtly different. There are two documented exceptions. `%` converts silently even
though ROOT truncates its operands to integers and NumExpr does float modulo. And NumExpr has no
logical operators, so ROOT's `&&`/`||`/`!` are emitted as NumExpr's bitwise `&`/`|`/`~`, which
agree only on boolean operands. See
`docs/guide/issues.rst`; that file is the reference for the cross-language gotchas and should
be kept in sync with behaviour changes.

`exceptions.py` builds `ParseError` with heuristic suggestions (`debug_root`, `debug_numexpr`)
based on regex-scanning the source expression — e.g. suggesting `~` when a NumExpr expression
contains a `!` that is not part of `!=`. New syntax that people commonly get wrong belongs here.

## Constraints to respect

- **Coverage is enforced at 100%** for both project and patch (`codecov.yml`, threshold 0),
  and locally too: `[tool.coverage]` in `pyproject.toml` turns on branch coverage and sets
  `fail_under = 100`, so any `--cov` run — `nox -s coverage`, or CI — fails on a gap rather
  than only being caught by codecov after a push. That also means `--cov` on a filtered
  subset of tests will fail; leave it off when running one test. The suite reaches 100%
  without ROOT installed, so every job in the matrix can meet it. Genuinely unreachable code
  is marked `# pragma: no cover`; prefer deleting dead branches.
- `filterwarnings = ["error"]` and `xfail_strict` are on — a new warning fails the suite.
- `ty` type-checks `src` only; the package ships `py.typed`.
- Supported Python is 3.11+, and the CI matrix includes Windows and free-threaded 3.14 and 3.15.
  numexpr has no 3.15 or 3.15t wheels yet, so on those jobs `uv` builds it from the sdist.
- **No recursive tree walks.** `_traversal.fold` and `AST.walk` are the only two, and both
  use an explicit stack, so peak frame depth is a small constant whatever the expression
  size. Watch for walks arriving implicitly rather than being written: a dataclass-generated
  `__eq__`/`__hash__` would recurse through child fields, which is one more reason the nodes
  set `eq=False`.
  `tests/test_performance.py` runs at CPython's default recursion limit on purpose and nests
  1,000 levels deep, so a recursive walk added back anywhere fails there. The sizes in that file are
  bounded by its 3s timing budget on the slowest job (Windows/3.11 under coverage), not by the
  stack.
- Version comes from git tags via `hatch-vcs` (`_version.py` is generated; do not edit).
