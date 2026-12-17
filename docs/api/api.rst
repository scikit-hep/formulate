API Reference
======================

Formulate's public interface is small: three functions that parse, one that
evaluates, and one class whose methods and properties do everything else.

.. code-block:: pycon

   >>> import formulate
   >>> expression = formulate.from_root("TMath::Sqrt(x**2 + y**2) > 10")
   >>> expression.to_numexpr()
   '(sqrt(((x ** 2) + (y ** 2))) > 10)'
   >>> list(expression.variables)
   ['x', 'y']
   >>> formulate.evaluate(expression, {"x": [6.0, 3.0], "y": [9.0, 4.0]})
   array([ True, False])

:doc:`modules/formulate` covers the parsing functions and
:func:`~formulate.evaluate`, :doc:`modules/ast` the expression objects they
return, and :doc:`modules/extras` the loaders for the optional libraries that
evaluation runs on. The remaining pages document the internals: the lookup
tables that decide how each name is spelled in each language, the parse-tree
conversion, and the exceptions.

.. toctree::
   :maxdepth: 1
   :caption: Modules

   modules/formulate
   modules/ast
   modules/extras
   modules/identifiers
   modules/toast
   modules/exceptions
