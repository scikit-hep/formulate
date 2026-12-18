Evaluating Expressions
===================================

Besides translating an expression, formulate can compute it on arrays with
:func:`formulate.evaluate`. Evaluation needs an array library that formulate
does not install by default; ``pip install "formulate[numpy]"`` adds NumPy,
which the default engine runs on, and ``"formulate[numexpr]"`` adds NumExpr
too (see :doc:`../quickstart/installation`).

Basic use
------------------

Pass the expression and something that maps each variable name to an array:

.. jupyter-execute::

   import numpy as np
   import formulate

   data = {"px": np.array([3.0, 6.0, 1.0]), "py": np.array([4.0, 8.0, 1.0])}

   formulate.evaluate("sqrt(px**2 + py**2)", data)

A string is read as Python unless ``syntax="numexpr"`` or ``syntax="root"``
says otherwise. The choice matters, since the same characters can mean
different things in the languages (see :doc:`issues`):

.. jupyter-execute::

   formulate.evaluate("px > 2 && TMath::Sqrt(py) < 2.5", data, syntax="root")

Without it, a ROOT expression that is not valid Python, such as this one,
fails to parse, and the ``ParseError`` suggests passing ``syntax="root"``.
It does not where ROOT reads the expression differently from Python, as
with ``^``, a power in ROOT and XOR in Python, since the expression could
have been meant either way.

``variables`` can be anything indexed by name: a ``dict`` of arrays, an
awkward record array, a NumPy structured array, a pandas ``DataFrame``, or a
lazy :class:`~collections.abc.Mapping`. Formulate only calls ``__contains__``
and ``__getitem__`` on ``variables``, and only for the names the expression
actually needs — it never iterates over ``variables`` or calls ``len()``. The
default ``"python"`` engine preserves containers such as pandas ``Series``
(including their index) and NumPy object arrays, and returns a bare variable
untouched. A dotted ROOT branch name such as ``branch.leaf`` is looked up as
written, or failing that within nested records (see :ref:`evaluation-variables`).
Unlike ``numexpr.evaluate``, nothing is read from the calling scope, so
``variables`` may only be left out when the expression has no variables at all.
A scalar expression returns a Python scalar in the ``"python"`` engine (and a
zero-dimensional NumPy array in ``"numexpr"``):

.. jupyter-execute::

   formulate.evaluate("2 * pi")

An expression that has already been parsed, by :func:`~formulate.from_python`,
:func:`~formulate.from_numexpr` or :func:`~formulate.from_root`, can be
evaluated with its
:meth:`~formulate.AST.AST.evaluate` method, or passed to
:func:`~formulate.evaluate` in place of the string. Parsing once is worthwhile
if the same expression is computed on many batches of data:

.. jupyter-execute::

   selection = formulate.from_root("TMath::Sqrt(px**2 + py**2) > 5")
   print(list(selection.variables))
   selection.evaluate(data)

.. _evaluation-variables:

Dotted names
------------

A name with a dot in it, such as ROOT's ``jet.pt``, is first looked up as it
is, as one key. That is how uproot's ``tree.arrays()`` names the sub-branches
of a split object, so the flat arrays it returns just work:

.. jupyter-execute::

   import awkward as ak

   flat = ak.Array({"jet.pt": [[50.0, 20.0], [], [40.0]], "met": [10.0, 5.0, 20.0]})
   formulate.evaluate("jet.pt > met", flat, syntax="root")

If there is no such key, the name is split at a dot and the rest is looked up
inside what the first part names. That is how ``tree.arrays()`` returns a
leaf-list branch or an unsplit object, as a record of its members, and how
nested dicts and structured arrays are read:

.. jupyter-execute::

   nested = ak.Array({"jet": {"pt": [[50.0, 20.0], [], [40.0]]}, "met": [10.0, 5.0, 20.0]})
   formulate.evaluate("jet.pt > met", nested, syntax="root")

A name with more than one dot is searched depth first, trying the longest key
at each level before a shorter one: ``a.b.c`` is ``variables["a.b.c"]`` if
there is one, else ``variables["a.b"]["c"]``, else ``variables["a"]["b.c"]``,
else ``variables["a"]["b"]["c"]``. The first that exists is used, without
complaint if a later one would also have matched, so a key that is spelled
exactly as in the expression always wins. A name that is found nowhere is
reported as missing, under the name as written.

This order is kept stable, so that code which has to decide beforehand which
key a name will come from, such as code that reads only the branches an
expression uses, can follow the same rule. Finding a name may index
``variables``, and what is found in it, several times, once for each key
tried, so indexing should not be expensive or have side effects.

ROOT's own rules for a dotted name depend on how the tree was written, and in
one corner they differ from these; see :ref:`issues-dotted-lookup`.

.. _evaluation-operators:

What the operators mean
------------------------

In the default ``"python"`` engine, operators dispatch through Python's
:mod:`operator` module and NumPy ufuncs, with one syntax-specific rule: ROOT
syntax reads integers and booleans as floating-point numbers in arithmetic
and in function arguments, as ``TTreeFormula`` does. Otherwise, an expression
computes the same thing whichever language it was written in:

* ``&&``, ``||`` and ``!`` (ROOT) are **logical** operations, so ``!5`` is
  ``False``. ``&``, ``|``, ``^`` and ``~`` (Python and NumExpr) are **bitwise**,
  so a bit mask tests a bit. On booleans the two families agree:

  .. jupyter-execute::

     flags = np.array([1, 4, 5, 8])
     print(formulate.evaluate("(flags & 4) != 0", {"flags": flags}))
     print(formulate.evaluate("flags && 4", {"flags": flags}, syntax="root"))

  Python and NumExpr's ``^`` is XOR, so it is not defined for floating-point
  numbers, and a ``TypeError`` suggests ``**``, or ``syntax="root"``, where
  ``^`` is a power.
* **Integers and booleans in arithmetic** depend on the syntax. ``TTreeFormula``
  computes in ``double``, so in **ROOT syntax** every operand of an arithmetic
  operator (``+``, ``-``, ``*``, ``/``, ``%``, ``**`` and the unary signs) and
  every argument of a function that could be an integer or a boolean is read
  as a floating-point number: integers as ``float64`` and booleans as
  ``float32``, which holds 0 and 1 exactly without widening a ``float32``
  branch they are combined with. A cut then counts, an unsigned ``u - 1`` can
  be negative, and a negative power of an integer is a fraction:

  .. jupyter-execute::

     formulate.evaluate("(px > 2) + (py > 2)", data, syntax="root")

  Floats keep their own type, integer literals take the type of what they are
  combined with (so an expression of literals alone, such as ``abs(-1)^-1``,
  follows NumPy's integer rules), and ``Length$`` still counts in integers. The conversion is
  part of the parsed tree, shown as ``tofloat`` by ``str()``, so a tree that
  computes differently also looks different; every language reads the
  operand that way already, so the ``to_*`` methods write the operand alone:

  .. jupyter-execute::

     print(formulate.from_root("(px > 2) + py"))
     print(formulate.from_root("(px > 2) + py").to_numexpr())

  In **NumExpr syntax**, native Python/NumPy semantics apply: ``bool + bool``
  on arrays is logical OR, ``-bool`` raises ``TypeError``, and integers keep
  their own type. Logical, bitwise and comparison operators keep booleans as
  they are in both syntaxes.
* ``**`` dispatches through Python's ``operator.pow`` in the ``"python"``
  engine, following native NumPy rules (so ``x ** 2`` uses NumPy's fast
  ``np.square`` path, integer powers stay integral, and raising an integer
  array to a negative integer power raises ``ValueError``):

  .. jupyter-execute::

     formulate.evaluate("px ** -1", data)

* ``%`` is floating-point modulo, as in NumExpr and NumPy, which is *not* what
  ROOT computes for negative or fractional operands. See :ref:`issues-modulo`.
* Division by zero and invalid operations give ``inf`` and ``nan`` (see
  :ref:`issues-division-by-zero` for ROOT). The ``"python"`` engine does not
  suppress NumPy's native ``RuntimeWarning``; use ``np.errstate`` if you want
  to silence warnings on guarded expressions such as
  ``where(x > 0, 1 / x, 0)``. The ``"numexpr"`` engine computes them silently.
* ROOT's ``a:b`` returns a tuple, one value per expression:

  .. jupyter-execute::

     formulate.evaluate("px : px + py", data, syntax="root")

These hold for the default ``"python"`` engine. The ``"numexpr"`` engine hands
the expression to NumExpr, and NumExpr's own rules apply instead, which differ
for ROOT's logical operators on numbers and for integers and booleans in
ROOT-syntax arithmetic; see :ref:`issues-engines`.

.. _evaluation-types:

Types
------------------

Types follow the engine.

The default ``"python"`` engine dispatches through Python's :mod:`operator`
module and NumPy ufuncs with **native Python/NumPy typing** (NEP 50 weak scalar
typing):

* Input arrays keep their own dtypes: ``float32``, ``int8``, ``int16``,
  ``uint32``, and so on are not widened, and a bare variable is returned
  untouched.
* Numeric literals and named constants such as ``pi`` are native Python
  ``int`` and ``float`` values, so ``pt * 0.5`` and ``pt * pi`` stay
  ``float32`` for a ``float32`` ``pt``.
* Functions follow NumPy directly, so ``abs(n)`` stays ``int32`` for an
  ``int32`` ``n`` (with NumExpr syntax; ROOT syntax converts integer and
  boolean operands of arithmetic and function arguments to floating point as
  described above).
* Unsigned integers wrap around natively in NumExpr syntax, just as in NumPy.

.. jupyter-execute::

   pt = np.array([10.0, 20.0, 30.0], dtype=np.float32)
   formulate.evaluate("pt * 0.5", {"pt": pt})

The ``"numexpr"`` engine computes in the fixed set of types NumExpr supports:
``bool``, ``int32``, ``int64``, ``float32``, ``float64`` and ``complex128``.
Any other input is converted before computing starts:

.. list-table::
   :header-rows: 1

   * - Input
     - Computed as (``engine="numexpr"``)
   * - ``int8``, ``int16``, ``uint8``, ``uint16``
     - ``int32``
   * - ``uint32``, ``uint64``
     - ``int64``
   * - ``float16``
     - ``float32``
   * - ``complex64``
     - ``complex128``

In ``engine="numexpr"``, float literals and constants are ``float64`` (so
``pt * 0.5`` becomes ``float64``), integer literals are ``int32`` (or ``int64``
if they do not fit), and functions such as ``sqrt``, ``exp``, ``abs`` and
``floor`` give ``float64`` for an integer argument. See
:ref:`type differences between the engines <issues-engine-types>` for the full
comparison.

In ROOT and NumExpr syntax, a bare name the expression reads as a constant,
such as ``pi`` or ``tau``, cannot also be a variable: if ``variables`` has a
value under that name, evaluation raises ``ValueError`` rather than silently
using the constant. To treat such a name as a variable instead, parse the
expression first with ``variables=``, which takes the names
(for example ``formulate.from_root("tau + phi", variables=["tau", "phi"])``, or
``variables=events.fields`` for an awkward record array). Explicit constants
written as a call, such as ``TMath::TwoPi()``, could not have meant a variable,
so a ``tau`` branch in the same data is no conflict:

.. jupyter-execute::

   events = {"phi": np.array([0.5, 3.0]), "tau": np.array([1.0, 2.0])}
   formulate.evaluate("TMath::TwoPi() - phi", events, syntax="root")

In Python syntax, bare constants (other than ``True`` and ``False``) are
shadowed by a matching key in ``variables`` (or ``functions``), while explicit
constants such as ``np.pi`` always refer to the constant:

.. jupyter-execute::

   formulate.evaluate("np.pi + pi", {"pi": np.array([1.0, 2.0])})

The constant is still a constant when parsing, though, so it is not in the
expression's :attr:`~formulate.AST.AST.variables`. Code that loads only the
names listed there, rather than passing all of its data, never sees the
conflict and uses the constant. Pass the names the data has as ``variables=``
when parsing, and a ``pi`` among them is listed as a variable:

.. jupyter-execute::

   print(formulate.from_python("pi * r").variables)
   print(formulate.from_python("pi * r", variables=["pi", "r"]).variables)

User functions, attribute access, and indexing
----------------------------------------------

With ``engine="python"``, :func:`formulate.evaluate` and
:meth:`~formulate.AST.AST.evaluate` accept a ``functions=`` mapping of
user-defined callables:

* **Call targets** resolve in ``functions=`` first (shadowing built-ins and
  skipping built-in arity checks, so arbitrary positional and keyword arguments
  are accepted), then in formulate's built-ins, otherwise raising
  :class:`~formulate.UnknownNameError`. A key can be any spelling Python syntax
  reads as a built-in, such as ``atan2`` or ``minimum``. Only a call written
  as a bare name in Python syntax can be replaced: ``functions=`` can replace
  ``sqrt(x)``, but ``np.sqrt(x)`` always means NumPy's function, and a call in
  ROOT or NumExpr syntax, such as ``TMath::Sqrt(x)``, always means
  formulate's built-in.
* **Bare names** resolve in ``variables``, then ``functions=``, then constants.
  A name passed directly to a user function, as in ``apply(sqrt, x)``, can
  also be a built-in function, which is the one the name runs when called:
  ``apply(sum, x)`` sums every entry, as ``sum(x)`` does. Anywhere else, such
  a name with no value is a missing variable.
* **Keyword arguments** work on user functions, and on the built-ins
  :data:`~formulate.identifiers.KEYWORD_ARGUMENTS` lists (for example
  ``round(px / 3, decimals=1)``); any other raises ``ValueError``.
* **Attribute access** on computed or parenthesized expressions (such as
  ``(x + y).real`` or ``(x).thing.other``) goes through a guarded lookup that
  refuses private names (starting with ``_``), unsafe Python frame/code
  attributes (such as ``gi_frame`` and ``f_globals``), and any callable
  attribute (raising ``AttributeError``).
* **Python subscripting and slicing** (``x[0]``, ``x[1:5]``, ``x[:, 0]``,
  ``x[mask]``) evaluate directly via Python indexing (``operator.getitem``),
  unlike ROOT-syntax ``x[0]`` which indexes within every entry.

.. jupyter-execute::

   formulate.evaluate(
       "apply(sqrt, px)",
       data,
       functions={"apply": lambda fn, a: fn(a)},
   )

The ``"numexpr"`` engine refuses ``functions=`` when an expression calls a
user function or shadows a called built-in.

Engines
------------------

``engine=`` picks what does the computing:

``"python"`` (the default)
   Dispatches through Python's :mod:`operator` module and NumPy ufuncs at each
   node of the expression, with native Python/NumPy typing and container
   preservation (including pandas ``Series`` and NumPy object arrays). NumPy
   arrays and awkward arrays, jagged ones too, both work. It supports
   everything below.

``"numexpr"``
   Renders the expression with :meth:`~formulate.AST.AST.to_numexpr` and passes
   the string to NumExpr, which evaluates it in one multithreaded pass without
   allocating an array for every intermediate result. On large, flat arrays it
   is faster and uses less memory. It supports only what ``to_numexpr()`` can
   render, so no indexing, ``Length$`` or ``a:b``. NumExpr can only reduce as
   the last step, so ``sum(x)`` is accepted but ``sum(x) + 1`` is not. NumExpr
   computes the argument of the reduction, and the reduction itself is the
   default engine's, so it is per entry in either engine.

   Awkward arrays work here too, jagged ones included: they are passed to
   awkward's ``ak.numexpr.evaluate``, which runs NumExpr on the values and
   broadcasts per entry, so the result is an awkward array as it would be from
   the default engine. NumPy input gives NumPy output.

.. jupyter-execute::

   formulate.evaluate("sqrt(px**2 + py**2)", data, engine="numexpr")

.. jupyter-execute::

   jagged = ak.Array({"pt": [[50.0, 20.0], [], [40.0]], "met": [10.0, 5.0, 20.0]})
   formulate.evaluate("pt > met", jagged, engine="numexpr")

Start with the default, and switch to ``"numexpr"`` for large flat columns once
the expression is known to be supported there. The engines deliberately differ
in what they accept; :ref:`issues-engines` lists where they also differ in what
they compute.

The Python engine supports every function that has a :meth:`~formulate.AST.AST.to_python`
spelling, plus ``complex``, ``length`` and the reductions; the
:ref:`expressions-evaluation` section of the expressions page has the details.

Jagged data
------------------

ROOT's array functions are defined per entry: ``Sum$(pt)`` is one number for
each event, totalling that event's ``pt``. Evaluation follows the same model.
The first axis of every array is the entries, and ``sum``, ``prod``, ``min``,
``max`` and ``length`` reduce all the others. On a 2-D or jagged array that
gives one value per entry:

.. jupyter-execute::

   events = ak.Array(
       {
           "pt": [[50.0, 20.0], [], [40.0, 30.0, 10.0]],
           "met": [10.0, 5.0, 20.0],
       }
   )

   print(formulate.evaluate("Sum$(pt)", events, syntax="root"))
   print(formulate.evaluate("Length$(pt)", events, syntax="root"))

``Min$`` and ``Max$`` of an empty entry are 0, as they are in ROOT, and they
skip NaN (see :ref:`issues-nan-min-max`). An entry that is missing
altogether, ``None`` in awkward, stays missing, as it does for ``Sum$`` and
``Length$``:

.. jupyter-execute::

   print(formulate.evaluate("Min$(pt)", events, syntax="root"))

A doubly nested branch, such as a ``vector<vector<double>>``, is reduced as a
whole too, as in ROOT: ``Sum$`` totals every inner vector of an entry, and
``Length$`` counts all of their values. The same goes for a fixed-size
branch with more than one dimension, such as ``f[2][3]/D``:

.. jupyter-execute::

   nested = ak.Array([[[1.0, 2.0], [3.0]], [], [[], [4.0]]])
   print(formulate.evaluate("Sum$(w)", {"w": nested}, syntax="root"))
   print(formulate.evaluate("Length$(w)", {"w": nested}, syntax="root"))

``pt[i]`` picks position ``i`` in every entry. An entry too short to have it
gives a missing value, where ROOT gives no value for that entry. On a NumPy
array, which cannot have short entries, an index past the end raises
``IndexError``. Since the first axis is the entries, ``pt`` needs a second one
to index, so a 1-D array, one value per entry, raises ``IndexError`` too. Only
non-negative integer literals can be used as indices, so an index that varies
per entry, such as ``pt[n - 1]``, is rejected.

.. jupyter-execute::

   print(formulate.evaluate("pt[1]", events, syntax="root"))

A comparison of a missing value is missing too, so a cut on ``pt[1]`` is
neither true nor false for an entry with fewer than two ``pt``, and selecting
with it keeps that entry, as ``None``. ROOT skips such an entry, which
``ak.fill_none`` with ``False`` reproduces:

.. jupyter-execute::

   cut = formulate.evaluate("pt[1] > 25", events, syntax="root")
   print(cut)
   print(events[cut].met)
   print(events[ak.fill_none(cut, False)].met)

A missing value stays missing through a reduction, so for a doubly nested
``w``, ``Sum$(w[0])`` is missing in an entry with no inner vectors, where ROOT
gives the ``Sum$`` of nothing, 0.

A per-entry value broadcasts against a jagged branch, so the ``met`` of each
event is compared with every ``pt`` in it:

.. jupyter-execute::

   print(formulate.evaluate("pt > met", events, syntax="root"))
   print(formulate.evaluate("Sum$(pt > met)", events, syntax="root"))

On a 1-D array, the entries are the only axis, so a reduction totals the whole
array, as NumExpr's ``sum`` does. That is *not* what ROOT does with a scalar
branch; see :ref:`issues-scalar-reductions`.

For per-entry reductions and indexing, jagged data should be in an awkward
array. uproot's ``library="np"`` gives a jagged branch as a NumPy array of
Python objects, one array per entry: the ``"python"`` engine accepts object
arrays natively for element-wise operations, but refuses them with a
``TypeError`` for reductions, ``Length$``, and indexing; the ``"numexpr"``
engine refuses object arrays outright with a ``TypeError``. Read the branch
with ``library="ak"`` (or convert it with ``ak.Array``) for per-entry
reductions such as ``Sum$``. A fixed-size branch, such as uproot's
``N * 3 * float64``, comes out of either library as a rectangular array, which
mostly works but does not broadcast the way a jagged one does; see
:ref:`issues-fixed-size`.

Errors
------------------

Variables are looked up before any computing starts, and every missing name
is reported at once:

.. jupyter-execute::

   try:
       formulate.evaluate("px + py + pz + mass", {"px": np.array([1.0])})
   except NameError as error:
       print(error)

The whole expression is also checked against the engine first, so something it
cannot compute, or a function called with the wrong number of arguments,
raises ``ValueError`` without any array work having been done:

.. jupyter-execute::

   try:
       formulate.evaluate("TMath::BesselJ0(px)", data, syntax="root")
   except ValueError as error:
       print(error)

   try:
       formulate.evaluate("sqrt(px, py)", data)
   except ValueError as error:
       print(error)

   try:
       pt = np.array([[50.0, 20.0], [40.0, 30.0]])
       formulate.evaluate("Sum$(pt) > 60", {"pt": pt}, syntax="root", engine="numexpr")
   except ValueError as error:
       print(error)

The Python engine's own ``erf``, ``erfc``, ``gamma``, ``lngamma`` and
``factorial`` compute on real numbers only, so complex input raises
``TypeError`` rather than losing its imaginary part:

.. jupyter-execute::

   try:
       formulate.evaluate("gamma(complex(px, 1))", data)
   except TypeError as error:
       print(error)

If the engine's library is not installed, the ``ModuleNotFoundError`` says how
to install it. :mod:`formulate.extras` is where those imports happen.
