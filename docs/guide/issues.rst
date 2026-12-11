Common Issues
===========================================================================

.. _issues-modulo:

``%`` does not mean the same thing in ROOT and numexpr
---------------------------------------------------------------------------

``a % b`` is valid in both languages, and formulate converts it in either
direction without complaint. The two engines do not compute the same thing,
however, so this is the one conversion that can silently change the meaning of
an expression.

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

.. _issues-scalar-reductions:

Reductions of a scalar branch reduce the whole array
---------------------------------------------------------------------------

When formulate :doc:`evaluates <evaluation>` an expression, ``Sum$``,
``Min$``, ``Max$``, ``Length$`` (and NumExpr's ``sum``, ``prod``, ``min`` and
``max``) work along the *last* axis of an array. For a jagged or 2-D branch
that is per entry, which is what ROOT does. For a 1-D array, the last axis is
the entries themselves, so the whole array is reduced to one value, which is
what NumExpr does:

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

.. _issues-engines:

The two evaluation engines do not accept or compute the same things
---------------------------------------------------------------------------

:func:`formulate.evaluate` has two engines, and they are not interchangeable.

**They support different expressions.** The ``"numexpr"`` engine evaluates
what :meth:`~formulate.AST.AST.to_numexpr` renders, so anything that does not
convert to NumExpr -- indexing, ``Length$``, ``a:b``, ``TMath::Min`` -- is
refused, as are reductions of an array with more than one dimension. The
``"numpy"`` engine has no equivalent for the ROOT-only ``TMath`` functions or
for NumExpr's ``contains``, which the ``"numexpr"`` engine does run. This is
intended: each engine does what its library can do faithfully, and raises
``ValueError`` for the rest.

**They can compute different results for integers.** The ``"numpy"`` engine
fixes the meaning of the operators that ROOT and NumExpr disagree on: logical
operators are always logical, and ``**`` is always computed in floating point.
The ``"numexpr"`` engine leaves the expression to NumExpr, where ``&``, ``|``,
``^`` and ``~`` are bitwise on integers and an integer raised to a negative
integer power is an error. On booleans and floating-point numbers the two
agree:

.. jupyter-execute::

   n = np.array([1, 2, 4])
   print(formulate.evaluate("!n", {"n": n}, syntax="root"))
   print(formulate.evaluate("!n", {"n": n}, syntax="root", engine="numexpr"))

If an expression applies logical operators to integer branches, compare them
explicitly (``n != 0``) or use the default engine.

Constructs with no equivalent raise rather than approximating
---------------------------------------------------------------------------

``%`` above is the exception. Everything else that cannot be expressed in the
target language raises ``ValueError`` instead of producing something subtly
different:

.. code-block:: pycon

   >>> formulate.from_root("arr[0]").to_numexpr()
   ValueError: Matrix operations are forbidden in NumExpr.
   >>> formulate.from_root("TMath::Infinity()").to_numexpr()
   ValueError: Constant "inf" is not supported in NumExpr.
   >>> formulate.from_numexpr("where(a, b, c)").to_root()
   ValueError: Function "where" is not supported in ROOT.

Two that are easy to trip over:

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
   ValueError: Operator "xor" is not supported in ROOT.

ROOT has no XOR operator at all, since it spells exponentiation with ``^``, so
a numexpr expression using XOR cannot be converted.

.. _issues-logical-binding:

Logical operators bind differently in the two languages
---------------------------------------------------------------------------

ROOT's ``&&`` and ``||`` are logical operators and bind *looser* than a
comparison, as in C. numexpr's ``&`` and ``|`` are bitwise and bind *tighter*
than a comparison, as in Python. Each parser follows its own language, so the
same-looking expression is grouped differently:

.. code-block:: pycon

   >>> formulate.from_root("a && b < c").to_root()
   '(a && (b < c))'
   >>> formulate.from_numexpr("a & b < c").to_numexpr()
   '((a & b) < c)'

This is why ``a < b & c < d`` is rejected in numexpr: ``&`` binds tighter, so
it parses as the chained comparison ``a < (b & c) < d``, which is not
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
rejected as an unknown namespace and the second is a parse error. ``jets.pt[0]`` parses in ROOT
syntax, as an index into the variable ``jets.pt``.
