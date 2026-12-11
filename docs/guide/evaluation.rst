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

A string is read as NumExpr unless ``syntax="root"`` says otherwise. The choice
matters, since the same characters can mean different things in the two
languages (see :doc:`issues`):

.. jupyter-execute::

   formulate.evaluate("px > 2 && TMath::Sqrt(py) < 2.5", data, syntax="root")

``variables`` can be anything indexed by name: a ``dict``, a pandas
``DataFrame``, an awkward record array or a NumPy structured array. Lists are
converted to NumPy arrays. Unlike ``numexpr.evaluate``, nothing is read from
the calling scope, so ``variables`` may only be left out when the expression
has no variables at all. A result
that would be a scalar comes back as a zero-dimensional array, as it does from
NumExpr:

.. jupyter-execute::

   formulate.evaluate("2 * pi")

An expression that has already been parsed, by :func:`~formulate.from_root` or
:func:`~formulate.from_numexpr`, can be evaluated with its
:meth:`~formulate.AST.AST.evaluate` method, or passed to
:func:`~formulate.evaluate` in place of the string. Parsing once is worthwhile
if the same expression is computed on many batches of data:

.. jupyter-execute::

   selection = formulate.from_root("TMath::Sqrt(px**2 + py**2) > 5")
   print(list(selection.variables))
   selection.evaluate(data)

.. _evaluation-variables:

Dotted names
------------------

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

ROOT's own rules for a dotted name depend on how the tree was written, and in
one corner they differ from these; see :ref:`issues-dotted-lookup`.

What the operators mean
------------------------

An expression computes the same thing whichever language it was written in;
only the parsing differs. Where ROOT and NumExpr would disagree, evaluation
picks one meaning and keeps it:

* ``&&``, ``||`` and ``!`` (ROOT) and ``&``, ``|``, ``^`` and ``~`` (NumExpr)
  are **logical** operations, so ``!5`` is ``False`` rather than NumExpr's
  bitwise ``-6``.
* ``**`` computes in **floating point**. Integer and boolean bases are
  promoted, so ``n ** -1`` is a fraction, as in ROOT, where NumPy alone would
  refuse:

  .. jupyter-execute::

     formulate.evaluate("n ** -1", {"n": [1, 2, 4]})

* ``%`` is floating-point modulo, as in NumExpr and NumPy, which is *not* what
  ROOT computes for negative or fractional operands. See :ref:`issues-modulo`.
* Division by zero and invalid operations give ``inf`` and ``nan`` without a
  warning, as in NumExpr (see :ref:`issues-division-by-zero` for ROOT). NumPy
  computes both branches of ``where``, so without this a guarded expression
  would warn about exactly the values it guards against:

  .. jupyter-execute::

     formulate.evaluate("where(x > 0, 1 / x, 0)", {"x": [0.0, 2.0]})

  This takes precedence over an ``np.errstate`` you set for ``divide`` or
  ``invalid``; overflow and underflow follow your settings as usual.
* ROOT's ``a:b`` returns a tuple, one array per expression:

  .. jupyter-execute::

     formulate.evaluate("px : px + py", data, syntax="root")

These hold for the default engine. The ``"numexpr"`` engine hands the
expression to NumExpr, and NumExpr's own rules apply instead; see
:ref:`issues-engines`.

Engines
------------------

``engine=`` picks what does the computing:

``"numpy"`` (the default)
   Applies a NumPy function at each node of the expression. Any array NumPy
   dispatches to works, which includes awkward arrays, jagged ones too, and
   pandas columns. It supports everything below.

``"numexpr"``
   Renders the expression with :meth:`~formulate.AST.AST.to_numexpr` and passes
   the string to NumExpr, which evaluates it in one multithreaded pass without
   allocating an array for every intermediate result. On large, flat arrays it
   is faster and uses less memory. It supports only what ``to_numexpr()`` can
   render, so no indexing, ``Length$`` or ``a:b``, and it refuses reductions
   when any input has more than one dimension, because NumExpr would reduce the
   whole array rather than each entry.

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

The NumPy engine supports every function that has a :meth:`~formulate.AST.AST.to_python`
spelling, plus ``log2``, ``complex``, ``length`` and the reductions; the
:ref:`expressions-evaluation` section of the expressions page has the details.

Jagged data
------------------

ROOT's array functions are defined per entry: ``Sum$(pt)`` is one number for
each event, totalling that event's ``pt``. Evaluation follows the same model.
The first axis of every array is the entries, and ``sum``, ``prod``, ``min``,
``max`` and ``length`` reduce along the *last* axis. On a 2-D or jagged array
that gives one value per entry:

.. jupyter-execute::

   events = ak.Array(
       {
           "pt": [[50.0, 20.0], [], [40.0, 30.0, 10.0]],
           "met": [10.0, 5.0, 20.0],
       }
   )

   print(formulate.evaluate("Sum$(pt)", events, syntax="root"))
   print(formulate.evaluate("Length$(pt)", events, syntax="root"))

``Min$`` and ``Max$`` of an empty entry are 0, as they are in ROOT:

.. jupyter-execute::

   print(formulate.evaluate("Min$(pt)", events, syntax="root"))

``pt[i]`` picks position ``i`` in every entry. An entry too short to have it
gives a missing value, where ROOT gives no value for that entry. On a NumPy
array, which cannot have short entries, an index past the end raises
``IndexError``. Only non-negative integer literals can be used as indices, so
an index that varies per entry, such as ``pt[n - 1]``, is rejected.

.. jupyter-execute::

   print(formulate.evaluate("pt[1]", events, syntax="root"))

A per-entry value broadcasts against a jagged branch, so the ``met`` of each
event is compared with every ``pt`` in it:

.. jupyter-execute::

   print(formulate.evaluate("pt > met", events, syntax="root"))
   print(formulate.evaluate("Sum$(pt > met)", events, syntax="root"))

On a 1-D array, the last axis is the only axis, so a reduction totals the whole
array, as NumExpr's ``sum`` does. That is *not* what ROOT does with a scalar
branch; see :ref:`issues-scalar-reductions`.

Errors
------------------

Variables are looked up before any computing starts, and every missing name
is reported at once:

.. jupyter-execute::

   try:
       formulate.evaluate("px + py + pz + mass", {"px": [1.0]})
   except NameError as error:
       print(error)

The whole expression is also checked against the engine first, so something it
cannot compute raises ``ValueError`` without any array work having been done:

.. jupyter-execute::

   try:
       formulate.evaluate("TMath::Erf(px)", data, syntax="root")
   except ValueError as error:
       print(error)

   try:
       pt = np.array([[50.0, 20.0], [40.0, 30.0]])
       formulate.evaluate("Sum$(pt)", {"pt": pt}, syntax="root", engine="numexpr")
   except ValueError as error:
       print(error)

If the engine's library is not installed, the ``ModuleNotFoundError`` says how
to install it. :mod:`formulate.extras` is where those imports happen.
