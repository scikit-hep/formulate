Common Issues
===========================================================================

.. _issues-modulo:

``%`` does not mean the same thing in ROOT and numexpr
---------------------------------------------------------------------------

``a % b`` is valid in both languages, and formulate converts it in either
direction without complaint. The two engines do not compute the same thing,
however, so this conversion can silently change the meaning of an expression.
It is one of two documented exceptions to formulate's rule of raising rather
than approximating; the other is :ref:`issues-logical-bitwise`.

ROOT's ``TTreeFormula`` truncates both operands to integers and then applies
C's ``%``, whose result takes the sign of the *dividend*. numexpr (and NumPy)
perform floating-point modulo, whose result takes the sign of the *divisor*:

.. list-table::
   :header-rows: 1
   :widths: 20 20 30 30

   * - ``a``
     - ``b``
     - ROOT
     - numexpr
   * - ``7.0``
     - ``3.0``
     - ``1.0``
     - ``1.0``
   * - ``7.5``
     - ``3.0``
     - ``1.0``
     - ``1.5``
   * - ``-7.0``
     - ``3.0``
     - ``-1.0``
     - ``2.0``
   * - ``-7.5``
     - ``3.0``
     - ``-1.0``
     - ``1.5``
   * - ``7.0``
     - ``-3.0``
     - ``1.0``
     - ``-2.0``
   * - ``0.5``
     - ``3.0``
     - ``0.0``
     - ``0.5``

The two agree only when both operands are non-negative whole numbers. Put
differently, ROOT computes ``fmod(int(a), int(b))`` while numexpr computes the
floating-point remainder.

formulate does not try to paper over this. Reproducing ROOT's behaviour in
numexpr would require emitting something like ``fmod(trunc(a), trunc(b))``
rather than an operator, and numexpr's behaviour has no ``TTreeFormula``
spelling at all, so there is no faithful translation to offer in either
direction. If an expression you intend to convert uses ``%``, check that the
values it will see make the two definitions agree.

Note also that ``%`` is specific to ``TTreeFormula``, the evaluator that
formulate's ROOT syntax targets. ``TFormula`` compiles to C++, where ``%`` is
integer-only, and will refuse to compile it against floating-point branches.

.. _issues-division-by-zero:

Division by zero gives 0 in ROOT and ``inf`` in NumExpr
---------------------------------------------------------------------------

``TTreeFormula`` checks for a zero divisor and returns 0, so ``1 / n`` is 0 in
an entry where ``n`` is 0. NumExpr and NumPy follow IEEE 754 and give ``inf``
(or ``nan`` for ``0 / 0``), and so does :func:`formulate.evaluate`, with
either engine. formulate converts ``/`` in both directions unchanged, so this
is, like ``%``, a difference in meaning that conversion does not flag. Only
``/`` is special-cased in ROOT: ``n ** -1`` is ``inf`` there as well.

Guard the division if the distinction matters, for example
``where(n != 0, 1 / n, 0)``, which gives ROOT's result in NumExpr.

.. _issues-python-vs-root-indexing:

``x[0]`` means the first entry in Python and the first element of each entry in ROOT
------------------------------------------------------------------------------------

In Python syntax (:func:`~formulate.from_python`), ``x[0]`` is a
:class:`~formulate.AST.Subscript` that evaluates directly via Python indexing
(``operator.getitem``), selecting the first entry of ``x``. In ROOT syntax
(:func:`~formulate.from_root`), ``x[0]`` is a :class:`~formulate.AST.Matrix`
that selects element ``0`` *within every entry*, which is why ``to_python()``
writes it as ``x[:, 0]``. Keep the two syntaxes apart when evaluating indexed
expressions.

.. _issues-scalar-reductions:

Reductions of a scalar branch reduce the whole array
---------------------------------------------------------------------------

When formulate :doc:`evaluates <evaluation>` an expression, ``Sum$``,
``Min$``, ``Max$``, ``Length$`` (and NumExpr's ``sum``, ``prod``, ``min`` and
``max``) reduce every axis of an array but the first, which is the entries.
For a jagged, 2-D or more deeply nested branch, such as a
``vector<vector<double>>``, that reduces each entry to one value, taking in
all of its values however they are nested, which is what ROOT does. A 1-D
array has no axis but the entries themselves, so the whole array is reduced
to one value, which is what NumExpr does:

.. jupyter-execute::

   import numpy as np
   import formulate

   s = np.array([1.0, 2.0, 3.0])
   print(formulate.evaluate("Sum$(s)", {"s": s}, syntax="root"))
   print(formulate.evaluate("Length$(s)", {"s": s}, syntax="root"))

ROOT applied to a scalar branch treats each entry as an array of one, so there
``Sum$(s)`` is ``s`` and ``Length$(s)`` is 1, entry by entry. An expression
written for ROOT that reduces a scalar branch therefore means something
different when evaluated by formulate. There is rarely a reason to write one,
since the reduction does nothing in ROOT; drop it, or reshape the array to one
column (``s[:, np.newaxis]``) if ROOT's result is what you want.

.. _issues-nan-min-max:

``Min$`` and ``Max$`` skip NaN, which ROOT does not
---------------------------------------------------------------------------

ROOT's ``Min$`` and ``Max$`` compare each value with the smallest (or
largest) so far, and every comparison with NaN is false, so what a NaN in an
entry does depends on where it is: ``Min$`` of ``[1, nan, 0.5]`` is 0.5, and
of ``[nan, 2]`` is NaN. There is no rule to reproduce there, so when
formulate :doc:`evaluates <evaluation>` ``min``, ``max``, ``Min$`` or
``Max$``, it skips NaN, as ``np.fmin`` does, in both engines and whether the
data is a NumPy or an awkward array. An entry of nothing but NaN gives NaN,
and an entry of nothing at all gives 0, as in ROOT:

.. jupyter-execute::

   import awkward as ak

   nan = float("nan")
   v = ak.Array([[nan, 2.0], [1.0, nan], [nan, nan], []])
   print(formulate.evaluate("Min$(v)", {"v": v}, syntax="root"))

``Sum$`` and ``prod`` do not skip anything: a NaN in an entry makes its sum
NaN, as in ROOT. Only floating-point NaN is skipped: of complex numbers, which
ROOT does not have, a NaN is skipped in a NumPy array but not in an awkward
one.

.. _issues-engines:

The two evaluation engines do not accept or compute the same things
---------------------------------------------------------------------------

:func:`formulate.evaluate` has two engines, and they are not interchangeable.

**They support different expressions.** The ``"numexpr"`` engine evaluates
what :meth:`~formulate.AST.AST.to_numexpr` renders, so anything that does not
convert to NumExpr -- indexing, ``Length$``, ``a:b``, ``TMath::Min``, ``//``,
``<<``, ``>>``, and string literals -- is refused. The ``"python"`` engine has
no equivalent for the ROOT-only ``TMath`` functions or for NumExpr's
``contains``, which the ``"numexpr"`` engine does run. This is intended: each
engine does what its library can do faithfully, and raises ``ValueError`` for
the rest.

**NumExpr can only reduce as its last step.** In the ``"numexpr"`` engine, a
reduction (``sum``, ``prod``, ``min``, ``max``, or ROOT's ``Sum$``, ``Min$`` and
``Max$``) has to be the outermost operation: ``sum(x * 2)`` works, while
``sum(x) + 1`` or ``Sum$(v) > 2`` raises ``ValueError`` and suggests the
``"python"`` engine. NumExpr computes the reduction's argument, and the reduction
itself is the ``"python"`` engine's, so it gives the same result from either
engine: one value per entry of a 2-D, jagged or nested array, booleans counted,
missing values skipped, and an empty array or entry reduced as ROOT reduces
one:

.. jupyter-execute::

   v = ak.Array([[0.5, 1.5, 2.5], [], [3.0, None]])
   print(formulate.evaluate("sum(v > 1)", {"v": v}, engine="numexpr"))

**NumExpr limits how deeply an expression nests.** NumExpr compiles the
expression with Python's own parser, which allows only so many nested
parentheses, and :meth:`~formulate.AST.AST.to_numexpr` writes every operation
in parentheses of its own. A sum of a couple of hundred terms is already too
deep; the ``"numexpr"`` engine then raises ``ValueError``, and the ``"python"``
engine, which has no such limit, is the way out.

**They can compute different results.** The ``"python"`` engine dispatches
through Python's :mod:`operator` module and NumPy ufuncs, with one ROOT-syntax
rule: integers and booleans are read as floating-point numbers in arithmetic
and function arguments. The ``"numexpr"`` engine leaves the expression
to NumExpr, which has its own rules. The bitwise operators of NumExpr syntax
agree, since both run bitwise operations: ``&``, ``|``, ``^`` and ``~`` are
bitwise on integers and logical on booleans, and ``(flags & 4) != 0`` tests a
bit in either. The engines differ in the following places:

* ROOT's ``&&``, ``||`` and ``!`` are logical in the ``"python"`` engine. NumExpr
  has no logical operators, so the ``"numexpr"`` engine runs them as the bitwise
  ``&``, ``|`` and ``~`` (see :ref:`issues-logical-bitwise`), which agree only
  on booleans. On integers ``!n`` is ``-n - 1`` there, and on floating-point
  numbers NumExpr has no bitwise operations at all and raises
  ``NotImplementedError``:

  .. jupyter-execute::

     n = np.array([1, 2, 4])
     print(formulate.evaluate("!n", {"n": n}, syntax="root"))
     print(formulate.evaluate("!n", {"n": n}, syntax="root", engine="numexpr"))

     try:
         formulate.evaluate(
             "!x", {"x": np.array([0.5, 1.5])}, syntax="root", engine="numexpr"
         )
     except NotImplementedError as error:
         print("NotImplementedError:", error)

* **Integers and booleans in arithmetic (ROOT syntax vs NumExpr syntax).** In
  **ROOT syntax**, the ``"python"`` engine reads integer and boolean operands
  of arithmetic, and integer and boolean function arguments, as
  floating-point numbers, as ``TTreeFormula`` does (see
  :ref:`what the operators mean <evaluation-operators>`): ``(a > 1) + (b > 1)``
  counts passed cuts (``0``, ``1``, ``2``), ``-bool`` gives ``-1``/``0``,
  ``u - 1`` of an unsigned ``0`` is ``-1`` and ``n ** -1`` of an integer is a
  fraction. In **NumExpr syntax**, the ``"python"`` engine follows native
  NumPy semantics: ``bool + bool`` is logical OR, ``bool - bool`` and ``-bool``
  raise ``TypeError``, and integers keep their own type. The ``"numexpr"``
  engine always uses NumExpr's own rules (``bool + bool`` is logical OR,
  subtraction and negation of booleans raise ``NotImplementedError``, and
  narrow and unsigned integers are widened as below). Multiplying a boolean by
  a number works in both.
* **Division-by-zero warnings.** The ``"python"`` engine does not suppress
  NumPy's ``RuntimeWarning`` on division by zero or invalid operations; the
  ``"numexpr"`` engine computes ``inf`` and ``nan`` silently.

If an expression applies logical operators to numbers, or does arithmetic on
booleans, compare explicitly (``n != 0``, ``where(a > 1, 1, 0)``) or, for
ROOT-syntax expressions, use the default ``"python"`` engine.

.. _issues-engine-types:

**The two engines use different type systems.** The ``"python"`` engine uses
native Python/NumPy typing (NEP 50), whereas the ``"numexpr"`` engine uses
NumExpr's fixed type set (``bool``, ``int32``, ``int64``, ``float32``,
``float64``, ``complex128``):

* **Float literals and constants.** In ``engine="python"``, float literals and
  constants such as ``0.5`` and ``pi`` are weakly typed Python floats, so
  ``pt * 0.5`` and ``pt * pi`` stay ``float32`` for a ``float32`` ``pt``. In
  ``engine="numexpr"``, float literals and constants are ``float64``, so
  ``pt * 0.5`` widens to ``float64``, doubling memory usage.
* **Narrow and unsigned integers.** In ``engine="python"`` with NumExpr
  syntax, ``int8``, ``int16``, ``uint8``, ``uint16``, ``uint32``, and
  ``uint64`` keep their native NumPy dtypes (so ``uint32 - 1`` wraps around
  and ``int8`` can overflow); ROOT syntax computes them as ``float64``. In
  ``engine="numexpr"``, narrow integers are widened to ``int32`` and
  ``uint32``/``uint64`` to ``int64``, ``float16`` to ``float32``, and
  ``complex64`` to ``complex128``.
* **Floating-point functions.** In ``engine="python"`` with NumExpr syntax,
  ``abs(int32)`` stays ``int32`` and ufuncs pick NumPy's native return dtypes
  (in ROOT syntax, integer arguments are converted to ``float64``). In
  ``engine="numexpr"``, functions such as ``abs``, ``floor``, ``ceil``,
  ``sqrt`` and ``exp`` convert integer arguments to ``float64`` and boolean
  arguments to ``float32``.
* **Integer literals and ``where``.** In ``engine="python"``, scalar
  expressions such as ``1 + 2`` return Python ``int``, and
  ``where(c, 1, 0)`` gives NumPy's default integer dtype (``int64``). In
  ``engine="numexpr"``, integer literals are ``int32`` (or ``int64`` if they do
  not fit) and scalar results come back as 0-D NumPy arrays.
* **Mixed ``int32`` and ``float32``.** An ``int32`` combined with a ``float32``
  is ``float64`` in ``engine="python"`` (NumPy's rule) and ``float32`` in
  ``engine="numexpr"`` (which cannot hold every ``int32`` exactly).
* **Complex numbers.** ``complex(f32, f32)`` is ``complex64`` in
  ``engine="python"`` and ``complex128`` in ``engine="numexpr"``. ``abs`` of a
  complex number is real in ``engine="python"`` and complex with zero imaginary
  part in ``engine="numexpr"``. ``real``, ``imag`` and ``conj`` follow NumPy in
  ``engine="python"`` (keeping their argument's type, except ``conj(bool)``,
  which returns ``int8``), whereas ``engine="numexpr"`` converts the argument
  to complex first. Complex ordering
  (``<``, ``>``, ``<=``, ``>=``) works lexicographically in ``engine="python"``
  and raises ``NotImplementedError`` in ``engine="numexpr"``.
* **Containers.** ``engine="python"`` returns a bare variable untouched,
  preserves pandas ``Series`` (including their index), computes on the
  elements of a list or tuple rather than concatenating it, accepts NumPy
  object arrays in elementwise operations (but refuses them in reductions,
  ``Length$`` and indexing, which NumPy would apply across the entries rather
  than within each), and allows callable values in ``variables``. ``engine="numexpr"``
  converts non-awkward containers to NumPy arrays and refuses object arrays.

.. _issues-fixed-size:

Fixed-size branches broadcast from the last axis
---------------------------------------------------------------------------

A branch with a fixed number of values per entry, such as uproot's
``N * 3 * float64``, comes out of uproot as a rectangular 2-D array, with either
library. Evaluation reads its first axis as the entries, as it does for a
jagged array, so reductions and indexing are per entry and match ROOT. Combining
it with a per-entry scalar branch is different, though: NumPy broadcasts from
the *last* axis, not the first, and so does awkward for a fixed-size dimension.
Usually the shapes do not fit and NumPy says so:

.. jupyter-execute::

   fixed = np.ones((4, 3))
   w = np.arange(4.0)

   try:
       formulate.evaluate("fixed * w", {"fixed": fixed, "w": w})
   except ValueError as error:
       print("ValueError:", error)

But when the number of entries happens to equal the size of each entry, the
shapes fit, and the scalar branch is lined up with the positions *within* each
entry instead of with the entries, silently giving a wrong answer. Here the
second entry of ``fixed`` should be compared with 2, but is compared with 0 and
2 in turn:

.. jupyter-execute::

   fixed = np.array([[1, 5], [1, 5]])
   w = np.array([0, 2])
   print(formulate.evaluate("fixed > w", {"fixed": fixed, "w": w}))

Converting the fixed-size array to a jagged one with ``ak.from_regular`` makes
it broadcast per entry, as ROOT does:

.. jupyter-execute::

   import awkward as ak

   jagged = ak.from_regular(fixed)
   print(formulate.evaluate("fixed > w", {"fixed": jagged, "w": w}))

Constructs with no equivalent raise rather than approximating
---------------------------------------------------------------------------

``%`` above is one exception, and ROOT's logical operators in numexpr (see
:ref:`issues-logical-bitwise`) are the other. Everything else that cannot be
expressed in the target language raises ``ValueError`` instead of producing
something subtly different:

.. code-block:: pycon

   >>> formulate.from_root("arr[0]").to_numexpr()
   ValueError: Matrix operations are forbidden in NumExpr.
   >>> formulate.from_root("TMath::Infinity()").to_numexpr()
   ValueError: Constant "inf" is not supported in NumExpr.
   >>> formulate.from_numexpr("where(a, b, c)").to_root()
   ValueError: Function "where" is not supported in ROOT.

Some that are easy to trip over:

* ``TMath::Min(a, b)`` and ``TMath::Max(a, b)`` are element-wise, whereas
  numexpr's ``min`` and ``max`` reduce a single array. They convert to
  ``np.minimum`` and ``np.maximum`` for ``to_python()``, but have no numexpr
  form. Note that ``Min$(arr)`` and ``Max$(arr)`` *are* the reductions, and do
  convert to numexpr's ``min`` and ``max``.
* numexpr's ``contains()`` is a string operation with no ROOT or NumPy
  counterpart.
* numexpr's ``complex(a, b)`` builds a complex array element-wise. NumPy's
  ``np.complex128`` is a scalar type constructor, not that function, so it is
  not used as a translation: ``to_python()`` raises rather than emit a call
  that raises ``TypeError`` the moment its arguments are arrays.
* A numeric literal too large for a double, such as ``1e999``, overflows to
  infinity. None of the three languages can write infinity as a *literal*, so
  it is read as the ``inf`` constant above and follows exactly the same rules:
  ``TMath::Infinity()`` for ROOT, ``float('inf')`` for Python, and the
  ``ValueError`` shown above for numexpr. It is reported under
  :attr:`~formulate.AST.AST.named_constants` rather than
  :attr:`~formulate.AST.AST.unnamed_constants` for the same reason.

``^`` is exponentiation in ROOT and XOR in numexpr
---------------------------------------------------------------------------

formulate handles this correctly, but the same character meaning two different
things is worth knowing about when reading a converted expression:

.. code-block:: pycon

   >>> formulate.from_root("a^b").to_numexpr()
   '(a ** b)'
   >>> formulate.from_numexpr("a^b").to_numexpr()
   '(a ^ b)'
   >>> formulate.from_numexpr("a^b").to_root()
   ValueError: Operator "^" (bitwise XOR) is not supported in ROOT.

ROOT has no XOR operator at all, since it spells exponentiation with ``^``, so
a numexpr expression using XOR cannot be converted.

The same goes for :func:`formulate.evaluate`, which reads a string as NumExpr
unless told otherwise. XOR is only defined for integers and booleans, so a
ROOT-style power of a floating-point branch raises, with either engine, rather
than computing something else:

.. jupyter-execute::

   try:
       formulate.evaluate("x^2", {"x": np.array([1.5, 2.0])})
   except TypeError as error:
       print("TypeError:", error)

   print(formulate.evaluate("x^2", {"x": np.array([1.5, 2.0])}, syntax="root"))

On integers, though, ``n^2`` is a valid XOR and nothing can flag it; pass
``syntax="root"`` for an expression written for ROOT.

.. _issues-logical-bitwise:

Logical and bitwise operators are different operations
---------------------------------------------------------------------------

ROOT's ``&&``, ``||`` and ``!`` are logical: any nonzero number counts as true.
numexpr's ``&``, ``|`` and ``~`` are NumPy's bitwise operators, which happen to
be logical on booleans but are bitwise on integers (and are not defined on
floats at all). formulate parses the two families to different operators and
converts each to its own kind, so a bit mask survives conversion:

.. jupyter-execute::

   import formulate

   print(formulate.from_numexpr("(flags & 4) != 0").to_root())

Writing that ``&`` as ROOT's ``&&`` would only test whether ``flags`` is
nonzero, selecting every nonzero value rather than those with bit 2 set. ROOT's
``TTreeFormula`` has a bitwise ``&`` and ``|`` of its own, so the conversion is
exact, with two limitations:

* ROOT has **no bitwise NOT**. ``~flags`` cannot be converted, and raises
  rather than becoming ``!flags``, which is ``0`` for every nonzero value:

  .. jupyter-execute::

     try:
         formulate.from_numexpr("~flags").to_root()
     except ValueError as error:
         print(error)

* ``TTreeFormula`` converts the operands of ``&`` and ``|`` to unsigned 64-bit
  integers before combining them, so it agrees with numexpr only on
  **non-negative** integers. Fractional operands are truncated, where numexpr
  rejects them; negative operands give platform-dependent results.

**The other direction is the second documented exception to "no approximations".**
numexpr has no logical operators, so ROOT's ``&&``, ``||`` and ``!`` are
written with numexpr's ``&``, ``|`` and ``~``. This is exact on booleans, which
is what ``&&`` and ``||`` almost always combine:

.. jupyter-execute::

   print(formulate.from_root("(pt > 20) && !(abs(eta) > 2.4)").to_numexpr())

On numbers, however, the two disagree. ROOT's ``n && 4`` is ``1`` whenever
``n`` is nonzero, while numexpr's ``n & 4`` is a bit mask, and ROOT's ``!n`` is
``0`` or ``1`` while numexpr's ``~n`` is ``-n - 1``. formulate cannot tell from
the expression what type a variable will have at evaluation time, and refusing
every ``&&`` would make the most common ROOT cuts unconvertible, so it converts
them and leaves this to you: if a ROOT expression applies a logical operator
directly to a number, compare it with zero first (``(n != 0) && (m != 0)``),
which converts exactly.

The same applies to a round trip. Once converted, the operator *is* numexpr's
bitwise one, so ROOT → numexpr → ROOT turns ``a && b`` into ``a & b`` (the same
value on booleans), and cannot bring ``!a`` back at all.

``to_python()`` is not affected: NumPy has logical functions, so ROOT's
``&&``, ``||`` and ``!`` render as ``np.logical_and``, ``np.logical_or`` and
``np.logical_not``, which are exact for every type.

.. _issues-logical-binding:

``&`` and ``|`` bind differently in the two languages
---------------------------------------------------------------------------

numexpr's ``&`` and ``|`` bind *tighter* than a comparison, as in Python.
ROOT's ``&`` and ``|`` bind *looser*, as in C++, and its logical ``&&`` and
``||`` looser still. Each parser follows its own language, so the same-looking
expression is grouped differently:

.. jupyter-execute::

   print(formulate.from_numexpr("flags & 4 == 4").to_numexpr())
   print(formulate.from_root("flags & 4 == 4").to_root())
   print(formulate.from_root("a && b < c").to_root())

Output is fully parenthesized, so a converted expression keeps the grouping of
the language it was read from.

This is also why ``a < b & c < d`` is rejected in numexpr: ``&`` binds tighter,
so it parses as the chained comparison ``a < (b & c) < d``, which is not
supported. Write ``(a < b) & (c < d)`` instead.

.. _issues-constants-round-trip:

Named constants do not survive a round trip through numexpr
---------------------------------------------------------------------------

numexpr has no symbolic constants, so formulate substitutes their numeric
values. Converting back to ROOT therefore yields the number rather than the
original name:

.. code-block:: pycon

   >>> formulate.from_root("TMath::Pi()").to_numexpr()
   '3.141592653589793'
   >>> formulate.from_numexpr("3.141592653589793").to_root()
   '3.141592653589793'

The value is preserved; only the spelling is lost.

.. _issues-dotted-names:

Dotted branch names are hex-encoded for numexpr
---------------------------------------------------------------------------

ROOT's ``branch.leaf`` is a single branch name that happens to contain a dot,
not an attribute access. numexpr rejects any expression containing one
("forbidden control characters") and has no quoting syntax to get around it, so
formulate encodes the name the same way uproot encodes C++ class names: each
run of characters that cannot appear in an identifier becomes those bytes in
hexadecimal, wrapped in underscores.

.. jupyter-execute::

   import formulate

   formulate.from_root("branch.leaf > 10").to_numexpr()

**This is the name you have to supply when you evaluate with numexpr
yourself.** ``.`` is ``0x2e``, so the array above must be passed to numexpr as
``branch_2e_leaf``, not as ``branch.leaf``. :func:`formulate.evaluate` does not
use these names at all, with either engine, so there the array is passed under
its original name. :attr:`~formulate.AST.AST.variables` reports the original
name, since the tree keeps ROOT's spelling:

.. jupyter-execute::

   list(formulate.from_root("branch.leaf > 10").variables)

Underscores are encoded too when they sit inside a name that is being encoded,
which keeps two dotted names from ever encoding alike: ``a.b_c`` is
``a_2e_b_5f_c``. Names that numexpr can already spell are passed through
untouched, so an ordinary ``pt_corrected`` is left alone. That leaves one
ambiguity: a name with no dot that is spelled like an encoding, such as a
branch really called ``branch_2e_leaf``. ``to_numexpr()`` refuses an
expression that uses it together with ``branch.leaf``, since numexpr would read
the same array for both:

.. jupyter-execute::

   try:
       formulate.from_root("branch.leaf - branch_2e_leaf").to_numexpr()
   except ValueError as error:
       print(error)

:func:`formulate.evaluate` computes that expression correctly with both
engines: the ``"numexpr"`` engine passes every variable to numexpr under a
generated name rather than its own.

A part after a dot may start with a digit, as in the
``header_0.30_cc_asy_PT`` branches an LHCb tuple tool writes, where ``0.30`` is
a cone size. ROOT reads that as one branch name, and so does formulate, in
either syntax; numexpr gets ``header_5f_0_2e_30_5f_cc_5f_asy_5f_PT``.

The encoding is not undone on the way back: ``from_numexpr`` cannot tell an
encoded ``branch.leaf`` from a branch genuinely named ``branch_2e_leaf``, and
silently renaming the latter would be worse than not restoring the former. A
ROOT → numexpr → ROOT round trip therefore keeps the encoded spelling, in the
same way it keeps the numeric value of a named constant.

ROOT is unaffected. ``to_python()`` emits the dot as written, where it is a
genuine attribute lookup — which is what you want only if you evaluate against
an object rather than a dict keyed by branch name — and so it refuses a name
such as ``header_0.30_cc_asy_PT``, which Python cannot read as one.

.. _issues-dotted-lookup:

ROOT, uproot and ``evaluate`` find a dotted name differently
---------------------------------------------------------------------------

``TTreeFormula`` resolves ``a.b`` against the structure of the tree it is
given. :func:`formulate.evaluate` only has the arrays read from it, and has to
find ``a.b`` among them: it looks the whole name up first, and only if that
fails splits it at a dot and looks for ``b`` inside ``a`` (see
:ref:`evaluation-variables`). On what uproot's ``tree.arrays()`` returns, that
finds what ROOT finds for the common layouts. This was checked with ROOT 6.42
and uproot 5.7:

.. list-table::
   :header-rows: 1

   * - How the branch was written
     - ROOT reads
     - ``tree.arrays()`` has
     - ``evaluate`` finds it
   * - A split object, with the trailing dot: ``Branch("jet.", obj)``
     - ``jet.pt``
     - a field ``"jet.pt"``
     - by its full name
   * - A leaf list: ``Branch("b", buf, "x/D:y/D")``
     - ``b.x``, or ``x``
     - a record ``b`` with fields ``x`` and ``y``
     - in the record
   * - An unsplit object: ``Branch("jet", obj, 32000, 0)``
     - ``jet.pt``
     - a record ``jet``
     - in the record
   * - A dotted name that is not structure: ``header_0.30_cc_asy_PT``
     - as written
     - a field under that name
     - by its full name
   * - A split object without the trailing dot: ``Branch("mu", obj)``
     - ``mu.pt``, or ``pt``
     - a field ``"pt"``
     - only as ``pt``
   * - A single leaf named differently: ``Branch("bname", buf, "lname/D")``
     - ``bname``, ``lname`` or ``bname.lname``
     - a field ``"bname"``
     - only as ``bname``

In the last two rows uproot names the array after the sub-branch or the
branch, not after every path ROOT accepts, so the expression has to use that
name. uproot's own expression language, which looks a dotted name up only as a
whole, finds the same arrays there.

The one real disagreement is a tree with both a branch called ``c.x`` and a
branch ``c`` whose leaf is ``x``. ROOT reads ``c.x`` as the leaf of ``c``,
whichever branch was written first. ``tree.arrays()`` has the two under the
names of their branches, ``"c.x"`` and ``"c"``, so ``evaluate`` reads the
branch ``c.x``, as uproot's expressions do.

When the arrays themselves could be read more than one way, such as a dict
with both a ``"jet.pt"`` key and a ``"jet"`` record that has a ``pt``, the
order of the search decides, without an error: the full name first, then the
longest key at each level. ROOT does not warn about its choices either.

ROOT also lets an expression call a method of a stored object, ``jet.Pt()``,
and index a collection of objects before the member, ``jets[0].pt``, which it
reads the same as ``jets.pt[0]``. formulate has neither: the first is
rejected as an unknown namespace and the second is a parse error.
``jets.pt[0]`` parses in ROOT syntax, as an index into the variable
``jets.pt``.
