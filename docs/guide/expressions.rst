Supported Expressions
===================================

This page is the reference for what formulate accepts and what it produces: the
operators of each language, the functions and constants it knows, and the
handful of constructs it deliberately refuses.

Three languages are involved — Python, NumExpr, and ROOT — and all three can
be both parsed (:func:`~formulate.from_python`, :func:`~formulate.from_numexpr`,
:func:`~formulate.from_root`) and rendered (:meth:`~formulate.AST.AST.to_python`,
:meth:`~formulate.AST.AST.to_numexpr`, :meth:`~formulate.AST.AST.to_root`).
Python output is rendered with NumPy function names (``np.`` prefix), so it is
meant to be evaluated somewhere ``numpy`` is imported as ``np``;
:func:`~formulate.from_python` also accepts ``np.`` and ``numpy.`` prefixes so
``to_python()`` output round-trips cleanly.
What formulate can compute itself, with :func:`formulate.evaluate`, is listed
under :ref:`expressions-evaluation`.

.. jupyter-execute::
   :hide-code:

   import formulate

Two things are true of every conversion. Output is **fully parenthesized**,
because the languages disagree about precedence and formulate would rather be
explicit than clever:

.. jupyter-execute::

   print(formulate.from_root("a + b * c").to_numexpr())

And a parsed expression is **immutable and reusable** — parse once, render as
many times as you like:

.. jupyter-execute::

   expr = formulate.from_root("TMath::Sqrt(px**2 + py**2)")
   print(expr.to_root())
   print(expr.to_numexpr())
   print(expr.to_python())

Operators
----------------

Arithmetic
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 25 25 25 25

   * - Operation
     - ROOT
     - NumExpr
     - Python
   * - Addition
     - ``x + y``
     - ``x + y``
     - ``x + y``
   * - Subtraction
     - ``x - y``
     - ``x - y``
     - ``x - y``
   * - Multiplication
     - ``x * y``
     - ``x * y``
     - ``x * y``
   * - Division
     - ``x / y``
     - ``x / y``
     - ``x / y``
   * - Floor division
     - —
     - —
     - ``x // y``
   * - Power
     - ``x**y``, ``x^y``, ``TMath::Power(x, y)``
     - ``x**y``
     - ``x**y``
   * - Modulo
     - ``x % y``
     - ``x % y``
     - ``x % y``
   * - Unary plus / minus
     - ``+x``, ``-x``
     - ``+x``, ``-x``
     - ``+x``, ``-x``

Power is the only operator that groups from the right, in all three languages:
``a**b**c`` is ``a**(b**c)``.

.. warning::

   ROOT and NumExpr disagree about what ``%`` computes, and formulate converts
   it in either direction without complaint. It is the one construct that can
   silently change meaning. See :ref:`issues-modulo`.

Comparisons
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``==``, ``!=``, ``>``, ``<``, ``>=`` and ``<=`` are spelled the same way in all
three languages.

Python and NumExpr do not support chained comparisons, so ``a < b < c`` is
rejected on input; write ``(a < b) & (b < c)``. Python's logical keywords
(``and``, ``or``, ``not``) and conditional expressions (``a if c else b``) are
likewise rejected with hints pointing to ``&``/``|``/``~`` and
``where(c, a, b)``. ROOT accepts chained comparisons, because C++ does, but
they mean ``(a < b) < c`` there rather than what they mean in Python — so they
are almost always a mistake worth rewriting too.

Logical and bitwise operators
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The two languages have different operator families here, and formulate keeps
them apart. ROOT's ``&&``, ``||`` and ``!`` are **logical**: any nonzero number
is true, and the result is ``0`` or ``1``. NumExpr's ``&``, ``|``, ``^`` and
``~`` are NumPy's **bitwise** operators, which are logical only on booleans.
ROOT's ``TTreeFormula`` also has a bitwise ``&`` and ``|``, but no ``~`` and no
XOR.

.. list-table:: Logical
   :header-rows: 1
   :widths: 25 25 25 25

   * - Operation
     - ROOT
     - NumExpr
     - Python
   * - AND
     - ``x && y``
     - ``x & y`` (booleans only)
     - ``np.logical_and(x, y)``
   * - OR
     - ``x || y``
     - ``x | y`` (booleans only)
     - ``np.logical_or(x, y)``
   * - NOT
     - ``!x``
     - ``~x`` (booleans only)
     - ``np.logical_not(x)``

.. list-table:: Bitwise
   :header-rows: 1
   :widths: 25 25 25 25

   * - Operation
     - ROOT
     - NumExpr
     - Python
   * - AND
     - ``x & y``
     - ``x & y``
     - ``x & y``
   * - OR
     - ``x | y``
     - ``x | y``
     - ``x | y``
   * - NOT
     - —
     - ``~x``
     - ``~x``
   * - XOR
     - —
     - ``x ^ y``
     - ``x ^ y``
   * - Left / right shift
     - —
     - —
     - ``x << y``, ``x >> y``

So a bit mask stays a bit mask, and a logical operator stays logical wherever
the target language has one:

.. jupyter-execute::

   print(formulate.from_numexpr("(flags & 4) != 0").to_root())
   print(formulate.from_root("(pt > 20) && (eta < 2.4)").to_python())

NumExpr has no logical operators at all, so ROOT's are written with its bitwise
ones. That is exact when the operands are booleans — comparisons, which is
what ``&&`` and ``||`` almost always combine — but not on numbers: ROOT's
``!5`` is ``0`` where NumExpr's ``~5`` is ``-6``. See
:ref:`issues-logical-bitwise`.

.. jupyter-execute::

   print(formulate.from_root("(pt > 20) && !(eta > 2.4)").to_numexpr())

Each parser accepts only its own language's operators, and tells you which one
an expression needs if you get it wrong:

.. jupyter-execute::

   try:
       formulate.from_numexpr("a && b")
   except formulate.ParseError as error:
       print(error)

Two more differences are worth internalising. The bitwise operators **bind
differently** against comparisons — tighter in NumExpr, as in Python, and looser
in ROOT, as in C++ — while ROOT's logical ones bind looser still (see
:ref:`issues-logical-binding`). And ROOT has **no XOR and no bitwise NOT**:
it spells exponentiation with ``^`` and has no ``~``, so a NumExpr expression
using either cannot be converted to ROOT.

The ROOT multi-output operator
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``TTreeFormula`` uses ``:`` to separate the several expressions of a
multi-dimensional draw. formulate parses it, and renders it in Python as the
comma-separated list that Python reads as a tuple:

.. jupyter-execute::

   print(formulate.from_root("px : py : pz").to_root())
   print(formulate.from_root("px : py : pz").to_python())

NumExpr evaluates a single expression and has no equivalent, so converting one
of these raises.

``:`` separates whole expressions rather than combining two values, so it is
only accepted between them -- ``a:b`` and ``a+1 : b*2`` are fine, but
``(a:b)+c`` and ``sqrt(a:b)`` are rejected, as they are by ROOT. This is also
what lets it be the one operator that is never parenthesized: were it allowed
to nest, ``(a:b)+c`` would have to serialize as ``a : b + c`` and would read
back as ``a:(b+c)``.

Indexing and slicing
--------------------

ROOT indexes with one bracket pair per dimension and Python with a single
comma-separated pair. ROOT's indices select within every entry, so
``to_python()`` keeps the entry axis whole with a leading ``:``, which NumPy and
awkward read the same way:

.. jupyter-execute::

   print(formulate.from_root("arr[0]").to_root())
   print(formulate.from_root("energies[2][1]").to_python())

That is only true of a fixed position, though. With an index that is itself an
array, such as ROOT's ``energies[n]``, NumPy's ``energies[:, n]`` pairs every
entry with every index rather than each entry with its own, so ``to_python()``
raises ``ValueError`` for anything but a non-negative integer literal, as
evaluating does.

Python syntax (:func:`~formulate.from_python`) additionally supports full
Python subscripting and slicing — ``x[0]``, ``x[-1]``, ``x[1:5]``, ``x[::2]``,
``x[:, 0]``, ``x[1:4, ::-1]``, ``x[mask]``, ``(x + y)[0]`` and ``x[0][1]`` —
represented as :class:`~formulate.AST.Subscript` and
:class:`~formulate.AST.Slice` nodes separate from ROOT's per-entry
:class:`~formulate.AST.Matrix`.

NumExpr has no indexing at all — arrays are passed in whole, already sliced — so
indexed or sliced expressions cannot be converted to it, and Python
subscripting/slicing cannot be converted to ROOT either.

Attribute access
----------------

In Python syntax, dotted bare names such as ``jet.pt`` stay a single
:class:`~formulate.AST.Symbol` (for split-branch and record lookup), while
postfix ``.attr`` on a computed or parenthesized expression — such as
``(x + y).real``, ``(x).real``, ``(x + 1).thing.other``, ``f(x).real`` or
``x[0].real`` — parses as an :class:`~formulate.AST.Attribute` node.
Attributes can never be called as methods (``(x).sum()`` and ``a.b()`` are
parse errors), and attribute access is refused by ``to_root()`` and
``to_numexpr()``.

Functions
----------------

In ROOT and NumExpr syntax, names are matched case-insensitively and through a
table of aliases, so ``TMath::ATan2(y, x)``, ``atan2(y, x)`` and
``arctan2(y, x)`` all parse to the same thing. The aliases are ``ln`` for
``log``, ``power`` for ``pow``, ``absolute`` for ``abs``, ``conjugate`` for
``conj``, ``finite`` for ``isfinite``, ``tgamma`` for ``gamma``, ``lgamma`` for
``lngamma``, and the
``asin``/``acos``/``atan``/``atan2``/``asinh``/``acosh``/``atanh`` spellings of
the inverse trigonometric functions. In Python syntax (:func:`~formulate.from_python`),
names are **case-sensitive** (``sin(x)`` works, ``Sin(x)`` is not a built-in),
``np.`` and ``numpy.`` prefixes are accepted on known functions and constants,
keyword arguments are supported (``round(x / 3, decimals=1)`` on the built-ins
that take them, any on user functions such as
``func(a, b=2, c="fast")``; refused by ``to_root()`` and ``to_numexpr()``), and
any bare call target ``f(...)`` parses as a :class:`~formulate.AST.Call` even
if formulate does not know ``f`` (rendered verbatim by ``to_python()`` and
resolved via ``functions=`` at evaluation time; refused by ``to_root()`` and
``to_numexpr()``). Only ``True``, ``False``, formulate's canonical constants
(``pi``, ``tau``, ``inf``, ``nan``, etc.) and ``np.``/``numpy.`` constants are
recognized as constants — not lowercase ``true``/``false`` or ROOT/NumExpr
aliases such as ``e_num`` or ``twopi`` (pass ``recognize_constants=False`` to
leave only ``True`` and ``False`` as constants).
As in NumPy, ``min``, ``max`` and ``sum`` reduce a single array (each entry,
like ROOT's ``Min$``, ``Max$`` and ``Sum$``), so converting or evaluating
built-in two-argument ``max(a, b)`` raises ``ValueError`` with a hint pointing
to ``np.maximum(a, b)`` / ``np.minimum(a, b)`` (which convert to
``TMath::Max``/``TMath::Min``), unless ``min``/``max`` is shadowed via
``functions=`` when evaluating. A call to a name that is not a Python-syntax
built-in is a user function even if it matches one of formulate's internal
names, so ``length(x)`` is not ROOT's ``Length$``.

A dash below means the language has no faithful equivalent, and converting such
an expression to it raises ``ValueError`` rather than approximating.

Common functions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 22 26 26 26

   * - Canonical name
     - ROOT
     - NumExpr
     - Python
   * - ``sqrt``
     - ``TMath::Sqrt``
     - ``sqrt``
     - ``np.sqrt``
   * - ``cbrt``
     - —
     - —
     - ``np.cbrt``
   * - ``abs``
     - ``TMath::Abs``
     - ``abs``
     - ``np.abs``
   * - ``fabs``
     - —
     - —
     - ``np.fabs``
   * - ``pow``
     - ``TMath::Power``
     - ``**``
     - ``np.power``
   * - ``exp``
     - ``TMath::Exp``
     - ``exp``
     - ``np.exp``
   * - ``exp2``
     - —
     - —
     - ``np.exp2``
   * - ``log``
     - ``TMath::Log``
     - ``log``
     - ``np.log``
   * - ``log2``
     - ``TMath::Log2``
     - —
     - ``np.log2``
   * - ``log10``
     - ``TMath::Log10``
     - ``log10``
     - ``np.log10``
   * - ``log1p``
     - —
     - ``log1p``
     - ``np.log1p``
   * - ``expm1``
     - —
     - ``expm1``
     - ``np.expm1``
   * - ``sin``
     - ``TMath::Sin``
     - ``sin``
     - ``np.sin``
   * - ``cos``
     - ``TMath::Cos``
     - ``cos``
     - ``np.cos``
   * - ``tan``
     - ``TMath::Tan``
     - ``tan``
     - ``np.tan``
   * - ``arcsin``
     - ``TMath::ASin``
     - ``arcsin``
     - ``np.arcsin``
   * - ``arccos``
     - ``TMath::ACos``
     - ``arccos``
     - ``np.arccos``
   * - ``arctan``
     - ``TMath::ATan``
     - ``arctan``
     - ``np.arctan``
   * - ``arctan2``
     - ``TMath::ATan2``
     - ``arctan2``
     - ``np.arctan2``
   * - ``sinh``
     - ``TMath::SinH``
     - ``sinh``
     - ``np.sinh``
   * - ``cosh``
     - ``TMath::CosH``
     - ``cosh``
     - ``np.cosh``
   * - ``tanh``
     - ``TMath::TanH``
     - ``tanh``
     - ``np.tanh``
   * - ``arcsinh``
     - ``TMath::ASinH``
     - ``arcsinh``
     - ``np.arcsinh``
   * - ``arccosh``
     - ``TMath::ACosH``
     - ``arccosh``
     - ``np.arccosh``
   * - ``arctanh``
     - ``TMath::ATanH``
     - ``arctanh``
     - ``np.arctanh``
   * - ``ceil``
     - ``TMath::Ceil``
     - ``ceil``
     - ``np.ceil``
   * - ``floor``
     - ``TMath::Floor``
     - ``floor``
     - ``np.floor``
   * - ``rint``
     - —
     - —
     - ``np.rint``
   * - ``round``
     - —
     - ``round`` (1 arg)
     - ``np.round``
   * - ``trunc``
     - —
     - ``trunc``
     - ``np.trunc``
   * - ``hypot``
     - ``TMath::Hypot``
     - ``hypot``
     - ``np.hypot``
   * - ``copysign``
     - —
     - ``copysign``
     - ``np.copysign``
   * - ``nextafter``
     - —
     - ``nextafter``
     - ``np.nextafter``
   * - ``fmin``
     - —
     - —
     - ``np.fmin``
   * - ``fmax``
     - —
     - —
     - ``np.fmax``
   * - ``isfinite``
     - ``TMath::Finite``
     - ``isfinite``
     - ``np.isfinite``
   * - ``isinf``
     - —
     - ``isinf``
     - ``np.isinf``
   * - ``isnan``
     - ``TMath::IsNaN``
     - ``isnan``
     - ``np.isnan``
   * - ``signbit``
     - —
     - ``signbit``
     - ``np.signbit``

``pow`` has no function spelling in NumExpr, where it is written as the ``**``
operator; ``TMath::Power(x, y)`` therefore converts to ``(x ** y)``, and a
``pow`` call with any other number of arguments has nothing to convert to.
Similarly, ``round`` accepts one or two arguments in Python (``round(x)`` or
``round(x, decimals)``), while NumExpr supports only the one-argument form.
In Python syntax, ``neg(x)`` / ``negative(x)`` / ``np.negative(x)`` also parse
to unary negation (``-x``).

Array reductions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

These take one array and return a scalar. ROOT spells them with a trailing
``$``. When evaluated, they give one value per entry of a 2-D or jagged array;
see :doc:`evaluation`.

.. list-table::
   :header-rows: 1
   :widths: 22 26 26 26

   * - Canonical name
     - ROOT
     - NumExpr
     - Python
   * - ``sum``
     - ``Sum$``
     - ``sum``
     - ``np.sum``
   * - ``prod``
     - —
     - ``prod``
     - ``np.prod``
   * - ``min``
     - ``Min$``
     - ``min``
     - ``np.min``
   * - ``max``
     - ``Max$``
     - ``max``
     - ``np.max``
   * - ``length``
     - ``Length$``
     - —
     - —

Element-wise minimum and maximum
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``TMath::Min`` and ``TMath::Max`` take *two* arguments and compare them
element-wise, which is a different operation from the reductions above. They are
tracked separately so that ``Min$(arr)`` and ``TMath::Min(a, b)`` do not collide.

.. list-table::
   :header-rows: 1
   :widths: 22 26 26 26

   * - Canonical name
     - ROOT
     - NumExpr
     - Python
   * - ``tmath_min``
     - ``TMath::Min``
     - —
     - ``np.minimum``
   * - ``tmath_max``
     - ``TMath::Max``
     - —
     - ``np.maximum``

NumExpr's ``min`` and ``max`` are the reductions, not these, so there is nothing
to convert them to; the equivalent would be ``where(a < b, a, b)``, which is an
expression rather than a function name:

.. jupyter-execute::

   try:
       formulate.from_root("TMath::Min(a, b)").to_numexpr()
   except ValueError as error:
       print(error)

NumExpr-specific functions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 22 26 26 26

   * - Canonical name
     - ROOT
     - NumExpr
     - Python
   * - ``where``
     - —
     - ``where``
     - ``np.where``
   * - ``conj``
     - —
     - ``conj``
     - ``np.conj``
   * - ``real``
     - —
     - ``real``
     - ``np.real``
   * - ``imag``
     - —
     - ``imag``
     - ``np.imag``
   * - ``complex``
     - —
     - ``complex``
     - —
   * - ``contains``
     - —
     - ``contains``
     - —

``contains`` is a substring test, and NumPy has no equivalent that can be
written as a single function name, so it converts to neither of the other two.

``complex`` is the same story. ``np.complex128`` looks like the counterpart,
but it is a scalar *type* constructor rather than an element-wise function: it
accepts 0-d input only and raises ``TypeError`` on arrays, which is what these
expressions are almost always evaluated against. The element-wise form is
``a + 1j*b``, an expression rather than a name, so ``to_python()`` refuses it
instead of emitting something that works only for single values.

ROOT-specific functions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The rest of ``TMath`` that formulate knows about. None of these have NumExpr or
NumPy equivalents, so they can only be converted back to ROOT — but they parse,
which is what makes :attr:`~formulate.AST.AST.variables` usable on any ROOT
expression.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Arguments
     - ``TMath`` functions
   * - One
     - ``BesselI0``, ``BesselI1``, ``BesselJ0``, ``BesselJ1``, ``BesselY0``,
       ``BesselY1``, ``CeilNint``, ``DiLog``, ``Erf``, ``Erfc``,
       ``ErfInverse``, ``ErfcInverse``, ``Even``, ``Factorial``,
       ``FloorNint``, ``Freq``, ``Gamma``, ``KolmogorovProb``, ``LandauI``,
       ``LnGamma``, ``NextPrime``, ``NormQuantile``, ``Odd``, ``StruveH0``,
       ``StruveH1``, ``StruveL0``, ``StruveL1``
   * - Two
     - ``BesselI``, ``BesselK``, ``Beta``, ``Binomial``,
       ``ChisquareQuantile``, ``Ldexp``, ``Permute``, ``Poisson``,
       ``PoissonI``, ``Prob``, ``Student``, ``StudentI``
   * - Three
     - ``AreEqualAbs``, ``AreEqualRel``, ``BetaCf``, ``BetaDist``,
       ``BetaDistI``, ``BetaIncomplete``, ``BinomialI``, ``BubbleHigh``,
       ``BubbleLow``, ``FDist``, ``FDistI``, ``Vavilov``, ``VavilovI``
   * - Four or more
     - ``Gaus``, ``RootsCubic``, ``Quantiles``

.. note::

   formulate does not check how many arguments a function is given — the tables
   above record what ROOT's signatures are, but ``TMath::Erf(a, b)`` will parse
   and convert. The one exception is ``pow`` converted to NumExpr, because the
   ``**`` operator it becomes has nowhere to put a third argument.

Constants
----------------

Constants are recognised by name, and in ROOT also in their ``TMath::X()`` call
form. They are stored canonically, so ``TMath::E()``, ``e_num`` and ``ℯ`` are
the same constant and all report as ``exp1``.

NumExpr has no symbolic constants, so converting to it — and to Python, for the
numeric ones — substitutes the value. This is a one-way street: see
:ref:`issues-constants-round-trip`.

A few constants have no single-name spelling in a backend — ``hbarc`` is a
product, ``eminus`` and ``neginf`` are negations — and those are emitted
parenthesized, exactly as shown below, so that they keep binding as one atom
under ``**``.

Mathematical constants
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 18 26 28 28

   * - Canonical name
     - Also accepted as
     - ROOT
     - NumExpr and Python
   * - ``pi``
     - ``π``
     - ``TMath::Pi()``
     - ``3.141592653589793``
   * - ``tau``
     - ``twopi``, ``τ``
     - ``TMath::TwoPi()``
     - ``6.283185307179586``
   * - ``invpi``
     - ``oneoverpi``
     - ``TMath::InvPi()``
     - ``0.3183098861837907``
   * - ``piover2``
     - —
     - ``TMath::PiOver2()``
     - ``1.5707963267948966``
   * - ``piover4``
     - —
     - ``TMath::PiOver4()``
     - ``0.7853981633974483``
   * - ``exp1``
     - ``e``, ``e_num``, ``e_number``, ``e_euler``, ``ℯ``
     - ``TMath::E()``
     - ``2.718281828459045``
   * - ``sqrt2``
     - —
     - ``TMath::Sqrt2()``
     - ``1.4142135623730951``
   * - ``ln10``
     - —
     - ``TMath::Ln10()``
     - ``2.302585092994046``
   * - ``log10e``
     - ``loge``
     - ``TMath::LogE()``
     - ``0.4342944819032518``
   * - ``deg2rad``
     - ``degtorad``
     - ``TMath::DegToRad()``
     - ``0.017453292519943295``
   * - ``rad2deg``
     - ``radtodeg``
     - ``TMath::RadToDeg()``
     - ``57.29577951308232``

Physical constants
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Values come from :mod:`hepunits`, in SI units, matching what ``TMath`` returns.

.. list-table::
   :header-rows: 1
   :widths: 18 22 24 20 16

   * - Canonical name
     - Also accepted as
     - ROOT
     - NumExpr and Python
     - Unit
   * - ``c_light``
     - ``clight``, ``c()``
     - ``TMath::C()``
     - ``299792458.0``
     - m/s
   * - ``h_planck``
     - ``hplanck``, ``h()``
     - ``TMath::H()``
     - ``6.626070149999999e-34``
     - J·s
   * - ``hbar``
     - ``h_bar``, ``ℏ``
     - ``TMath::Hbar()``
     - ``1.0545718176461563e-34``
     - J·s
   * - ``hbarc``
     - ``h_bar_c``, ``ℏc``
     - ``(TMath::Hbar() * TMath::C())``
     - ``3.16152677349669e-26``
     - J·m
   * - ``k_boltzmann``
     - ``kboltzmann``, ``k()``
     - ``TMath::K()``
     - ``1.380649e-23``
     - J/K
   * - ``avogadro``
     - ``na()``
     - ``TMath::Na()``
     - ``6.02214076e+23``
     - 1/mol
   * - ``eplus``
     - ``e_plus``, ``qe()``
     - ``TMath::Qe()``
     - ``1.602176634e-19``
     - C
   * - ``eminus``
     - ``e_minus``
     - ``(-TMath::Qe())``
     - ``(-1.602176634e-19)``
     - C

.. note::

   The single-letter forms — ``e``, ``c``, ``h``, ``k``, ``na``, ``qe`` — are
   recognised only in their call form, ``c()`` or ``TMath::C()``. A bare ``c``
   is a variable, which is what you want when ``c`` is a branch name. This
   changed in v1.0.1; expressions written for older versions that relied on a
   bare ``c`` meaning the speed of light need ``c_light``.

Booleans and special values
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 20 20 20 20 20

   * - Canonical name
     - Also accepted as
     - ROOT
     - NumExpr
     - Python
   * - ``true``
     - ``True``
     - ``true``
     - ``True``
     - ``True``
   * - ``false``
     - ``False``
     - ``false``
     - ``False``
     - ``False``
   * - ``inf``
     - ``infinity``
     - ``TMath::Infinity()``
     - —
     - ``float('inf')``
   * - ``neginf``
     - ``negative_infinity``
     - ``(-TMath::Infinity())``
     - —
     - ``float('-inf')``
   * - ``nan``
     - ``quietnan``, ``signalingnan``
     - ``TMath::QuietNaN()``
     - —
     - ``float('nan')``

NumExpr has no literal for the non-finite values, so those three cannot be
converted to it.

.. _expressions-evaluation:

What can be evaluated
--------------------------------------

:func:`formulate.evaluate` computes an expression rather than converting it
(see :doc:`evaluation`). What it supports depends on the engine.

The default ``"python"`` engine supports every operator above, indexing by a
non-negative integer literal, and:

* every function with a Python spelling in the tables above, computed with that
  NumPy function -- ``TMath::Min`` and ``TMath::Max`` included;
* ``complex``, ``length`` and the array reductions ``sum``, ``prod``,
  ``min`` and ``max``, even where the Python column has a dash;
* the special functions ``erf``, ``erfc``, ``factorial``, ``gamma``
  (``tgamma``) and ``lngamma`` (``lgamma``), implemented in pure NumPy without
  requiring SciPy;
* every constant, including ``inf``, ``neginf`` and ``nan``.

It does not support the remaining ROOT-specific ``TMath`` functions, or
NumExpr's ``contains``; those raise ``ValueError``. Reductions work per entry on
2-D and jagged arrays, as in ROOT; see :doc:`evaluation`.

The ``"numexpr"`` engine supports what converts to NumExpr: the NumExpr column
of every table on this page, with a reduction only as the outermost operation
(see :ref:`issues-engines`).

In both engines every function takes a fixed number of arguments, and a call
with any other number raises ``ValueError`` before anything is computed. A
built-in accepts only the keyword arguments
:data:`~formulate.identifiers.KEYWORD_ARGUMENTS` lists for it, which so far is
``round``'s ``decimals``; any other, such as ``out=`` on a ufunc, raises
``ValueError`` when converting or evaluating. The
reductions take exactly one: NumExpr's optional axis argument is not accepted,
since what they reduce is always fixed: every axis after the first, which is
all the values of each entry.

Inspecting an expression
--------------------------------------

Beyond conversion, a parsed expression reports what it refers to. This is what
you want when deciding which branches to read from a file:

.. jupyter-execute::

   expr = formulate.from_root("TMath::Sqrt(px**2 + py**2) > 5 * TMath::Pi() + 1.5")
   print(list(expr.variables))
   print(list(expr.named_constants))
   print(list(expr.unnamed_constants))

Names come out in the order they first appear, and each is reported once. They
are reported as ROOT spells them, which for a dotted branch name is *not* how
``to_numexpr()`` writes it — numexpr cannot take a dot, so those names are
hex-encoded on the way out and it is the encoded name you must supply when you
evaluate the result with numexpr yourself (:func:`formulate.evaluate` takes the
name as written). See :ref:`issues-dotted-names`.

``str()`` on the expression shows the parsed structure in canonical names, which
is the quickest way to check how something was grouped:

.. jupyter-execute::

   print(formulate.from_root("a && b < c"))
   print(formulate.from_numexpr("a & b < c"))

Limitations
-----------------------

Anything with no faithful equivalent in the target language raises
``ValueError`` rather than converting to something subtly different — the
dashes throughout this page are all instances of that. The :doc:`issues` page
covers the cases people hit most.

Beyond those:

1. **Not every function is known.** The tables above are hand-maintained, and a
   name that is not in them raises rather than being passed through, so that a
   typo does not become a mysterious failure in the target engine. If something
   is missing, please open an issue — or add it: a function is one entry per
   table, and :doc:`../contributing/contributing` describes how.

2. **User-defined functions are not supported**, for the same reason.

3. **Argument counts are not validated**, except for ``pow``.

4. **Strings are not supported.** NumExpr's ``contains`` takes them, but
   formulate's grammars only accept numbers, names and operators, so an
   expression containing a string literal will not parse.

5. **Types are not tracked.** formulate translates syntax; whether a branch is
   an integer or a float, a scalar or an array, is something only the target
   engine knows. This is what makes ``%`` dangerous — see :ref:`issues-modulo`.
