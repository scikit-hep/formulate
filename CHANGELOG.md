# Changelog

## Unreleased

This release adds evaluation of expressions, alongside bug fixes and maintenance. Its breaking changes are that Python 3.10 is no longer supported, and that logical and bitwise operators are now distinct, which changes the output of some conversions.

### Breaking changes

- Python 3.10, which has reached end of life, is no longer supported; Python 3.11 or newer is required.
- NumExpr's `&`, `|` and `~` were treated as the logical operators ROOT spells `&&`, `||` and `!`, which is only true on booleans: `(flags & 4) != 0` converted to ROOT as `((flags && 4) != 0)`, losing the bit mask. They now parse to new bitwise operators (`bitand`, `bitor`, `bitnot` in the AST). NumExpr's `&` and `|` convert to ROOT's bitwise `&` and `|`, and `~`, which ROOT does not have, raises instead of becoming `!`.
- The ROOT parser now accepts the bitwise `&` and `|` that `TTreeFormula` supports, with C++ precedence (looser than comparisons, tighter than `&&` and `||`). Its parse errors no longer suggest `&&` and `||` in place of them.
- `to_python()` renders ROOT's `&&` and `||` as `np.logical_and` and `np.logical_or` instead of the bitwise `&` and `|`, which disagree with them on integers and raise on floats, matching how `!` was already rendered as `np.logical_not`.
- `to_python()` renders ROOT's per-entry indexing `arr[0]` as `arr[:, 0]` instead of `arr[0]`, which in Python (and in `from_python()`) selects the first entry rather than the first element of every entry. An index that is not a non-negative integer literal, such as `arr[n]`, now raises, since NumPy's `arr[:, n]` pairs every entry with every index.
- ROOT's `&&`, `||` and `!` still convert to NumExpr's `&`, `|` and `~`, since NumExpr has no logical operators, but this is now documented as exact only for boolean operands.

### Features

- `formulate.from_python()` parses Python expressions with Python operator precedence (including `//`, `<<`, `>>`, string literals, postfix attribute access, subscripting/slicing, keyword arguments, and arbitrary bare user function calls), case-sensitive names, `np.`/`numpy.` prefixes (so `to_python()` output round-trips), `recognize_constants=` to opt out of non-boolean constants, `variables=` to override constant names, and `getter=` to fold calls like `get('evt/P3/P3.Py')` directly into variable symbols. Statements give `"expected a single expression"`, and `and`/`or`/`not`, chained comparisons, and `a if c else b` are refused with hints pointing to `&`/`|`/`~`, `(a < b) & (b < c)`, and `where(c, a, b)`. Like NumPy's, built-in `min`/`max` reduce a single array, so converting or evaluating two-argument `max(a, b)` raises with a hint pointing to `np.maximum`/`np.minimum` (unless shadowed via `functions=` when evaluating). A bare call to a name that is not a Python-syntax built-in is a user function even if it matches an internal name such as `length`. The CLI also adds `--from-python`.
- Added `AST.Attribute`, `AST.Subscript`, `AST.Slice`, and `Call.keywords` for Python expressions (refused by `to_root()` and `to_numexpr()`). `Attribute` can never be a call target and evaluates through a guarded lookup refusing `_`-prefixed, unsafe frame/code, and callable attributes. `Subscript`/`Slice` evaluate via `operator.getitem`/`slice` and remain separate from ROOT's per-entry `Matrix`.
- `formulate.evaluate()` and `AST.evaluate()` accept a keyword-only `functions=` mapping of user callables for `engine="python"` (shadowing built-ins and skipping built-in arity checks). Its keys can be any Python spelling of a built-in (such as `minimum`), but only bare Python-syntax calls can be replaced: `np.`/`numpy.`-qualified calls, and calls in ROOT or NumExpr syntax, always mean the built-in. Built-ins accept only the keyword arguments `formulate.identifiers.KEYWORD_ARGUMENTS` lists (`round`'s `decimals`), so `sqrt(x, out=y)` is refused rather than overwriting `y`. Bare names resolve in order: `variables`, user `functions`, then constants (with bare constants in Python syntax shadowed by `variables`/`functions`); a name passed directly to a user function can also be a built-in function, the same one the name calls (enabling e.g. `apply(sqrt, x)`).
- Added the full set of built-in NumPy math functions (`absolute`, `cbrt`, `conjugate`, `copysign`, `exp2`, `fabs`, `fmax`, `fmin`, `hypot`, `isfinite`, `isinf`, `isnan`, `logical_and`, `logical_or`, `neg`/`negative`, `nextafter`, `rint`, `round` with 1 or 2 arguments, `signbit`, `trunc`, with `ROOT`/`NumExpr` mappings where a faithful equivalent exists such as `TMath::Hypot`, `TMath::Finite`, and `TMath::IsNaN`) plus pure-NumPy implementations of `erf`, `erfc`, `factorial`, `gamma`/`tgamma` (`TMath::Gamma`), and `lngamma`/`lgamma` (`TMath::LnGamma`) for `engine="python"` without requiring SciPy.
- `formulate.evaluate()` and `AST.evaluate()` compute an expression on arrays, in Python (the default), NumExpr, or ROOT syntax. The default `"python"` engine dispatches through Python's `operator` module and NumPy ufuncs with native Python/NumPy typing, preserving pandas `Series` (and their index), NumPy object arrays, and bare variables untouched, while reading integers and booleans as floating-point numbers in ROOT-syntax arithmetic and function arguments, as `TTreeFormula` does; it works on NumPy and awkward arrays, jagged ones included, with ROOT's per-entry meaning for `Sum$`, `Min$`, `Length$` and indexing. The `"numexpr"` engine hands the expression to NumExpr with NumExpr's typing. Both engines only call `__contains__` and `__getitem__` on `variables` for the names the expression needs. See the [evaluation guide](https://formulate.readthedocs.io/latest/guide/evaluation.html).
- `evaluate()` finds a dotted name such as `jet.pt` either as one key, which is how uproot's `tree.arrays()` names a split object's sub-branches, or, failing that, as a field `pt` inside `jet`, which is how it returns leaf-list branches and unsplit objects; nested dicts and structured arrays work the same way. See [dotted names](https://formulate.readthedocs.io/latest/guide/evaluation.html#dotted-names).
- A dotted name whose later parts start with a digit, such as LHCb's `header_0.30_cc_asy_PT`, now parses in all three syntaxes, as it does in ROOT ([#21](https://github.com/scikit-hep/formulate/issues/21)). `to_python()` refuses it, since Python would read the dot as attribute access.
- When `formulate.evaluate()` reads a string as Python (its default) or NumExpr and it fails to parse there but is valid ROOT, as a cut such as `a && b` is, the `ParseError` suggests passing `syntax='root'`. It does not where ROOT would read the expression differently from how it was likely meant, as with `^`, a power in ROOT and XOR in Python/NumExpr.
- A new `numpy` extra, `pip install formulate[numpy]`, installs what the default engine needs. `formulate.extras` imports the optional libraries with an error that says how to install them.
- Added a public AST inspection API: iterative `AST.walk()`, `AST.functions` returning the canonical function names called in an expression, and `Symbol.is_constant`.
- `ParseError` now subclasses `SyntaxError` (and survives pickling, dropping the unpicklable `lark_error`) and is also raised for names that cannot be a symbol (such as `lambda` or `None`) and for arguments passed to a constant, which raised a plain `SyntaxError` before, and unknown function, constant, or namespace names now raise `UnknownNameError(ValueError)` carrying the offending `.name`.
- `from_root()` and `from_numexpr()` accept a keyword-only `variables=` iterable so bare names in `variables` parse as variables rather than constants (e.g. a branch named `pi` or `tau`).
- `from_root()` and `from_numexpr()` cache parsed ASTs with an LRU cache when `variables` is omitted.

### Bug fixes

- `to_python()` raised for every named constant except `inf`, `neginf` and `nan`, because the Python constant table was built from the wrong source. All of them now convert.
- `to_python()` emitted `np.pow`, which only exists in NumPy 2.0 and later; it now emits `np.power`.
- `TMath::Min(a, b)` and `TMath::Max(a, b)`, which are element-wise two-argument functions, were conflated with the `Min$`/`Max$` array reductions and silently round-tripped as the wrong one. They are now distinct, and convert to `np.minimum`/`np.maximum` in Python. They have no numexpr equivalent, and say so rather than converting.
- ROOT's `$` functions used without parentheses, such as a bare `Length$`, are now parsed.
- An index followed by a power, such as `Jet_pt[0]**2`, was a parse error in ROOT.
- Zero-argument calls such as `Length$()` raised an internal error.
- `named_constants` and `unnamed_constants` ignored the indexed expression itself, so `pi[0]` reported no constants.
- `from_root()` and `from_numexpr()` accepted arbitrary keyword arguments and silently ignored them, turning a typo into a no-op.
- `to_numexpr()` writes `branch.leaf` as `branch_2e_leaf`, and so silently merged it with a variable really called `branch_2e_leaf` in the same expression. It now raises `ValueError` instead.
- Converting `TMath::Min`/`TMath::Max` to numexpr reported the internal name (`Function "tmath_min" is not supported`) rather than what was written.
- Converting an operator a language lacks reported its internal name, such as `Operator "multi_out" is not supported in NumExpr.` for ROOT's `a:b`. It is now named as written, with what it means: `Operator ":" (several outputs)`, `Operator "^" (bitwise XOR)` and `Operator "~" (bitwise NOT)`.
- `to_python()` refused `log2` (ROOT's `TMath::Log2`), because the Python function table was derived from NumExpr's, which has no `log2`. It now converts to `np.log2`.

### Improvements

- Expression trees are now walked iteratively throughout, so deeply nested expressions are limited by memory rather than by Python's recursion limit.
- AST nodes are immutable (frozen, slotted dataclasses).
- Each grammar is compiled on first use rather than at import, so parsing only one language costs only one parser.
- The package ships a `py.typed` marker, so type checkers now see its annotations.
- The documentation has been substantially expanded: every supported operator, function and constant is now listed with its spelling in each language, and the API reference is generated from real docstrings.
- Python 3.14 and 3.15, including their free-threaded builds, are tested in CI.

## v1.0.1 (16 Oct. 2025)

This release provided significant bug fixes and cleanup with respect to the previous overhaul. The switch to Lark as the parsing backend and the internal AST were kept, but the code was significantly simplified and many issues were ironed out.

### Breaking changes

- A `numexpr` parsing bug was fixed, which had been present since the initial release of `formulate`. Bitwise operator precedence was changed, so some expressions will be interpreted differently, or fail to be parsed if they are not valid `numexpr` expressions. (See bug fixes section for more details.)
- Some constant names were changed. In particular, very generic names are not assumed to be constants and will instead need more specific names. For example `c` is no longer interpreted as the speed of light, so `c_light` should be used instead. Constant names were taken from `hepunits` for consistency within Scikit-HEP.

### Features and improvements

- The CLI interface (which was briefly removed) was reintroduced.
- Added dependency on `hepunits` in order to provide a useful set of constants.
- Added methods to suggest fixes to parsing issues. These will be expanded in the future.

### Bug fixes

- ROOT parsing issues were resolved.
- Various issues with constant and function conversions were resolved.
- Bitwise operator precedence for `numexpr` expressions was fixed. An expression like `x > 1 & x < 3` was being parsed as `(x > 1) & (x < 3)` whereas `numexpr` would actually parse it as `x > (1 & x) < 3`.

### Maintainability improvements

- Added `lark` as a dependency, and moved away from standalone parsers. This simplifies the code and makes future adjustments to the grammar rules much easier.
- Moved function and constant conversions into a central location instead of having them in each `to_*` function. Expressions are converted into a unified internal representation when they are parsed. This makes it easier to identify parsing and conversion issues.
