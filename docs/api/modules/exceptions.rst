Exceptions
=======================================

Parse failures, unknown names, and the helpers that attach suggestions to them.

:class:`~formulate.exceptions.ParseError` (a ``SyntaxError`` subclass) and
:class:`~formulate.exceptions.UnknownNameError` (a ``ValueError`` subclass) are
re-exported at the top level as ``formulate.ParseError`` and
``formulate.UnknownNameError``, which is how they should normally be caught.
Note that ``ParseError`` covers *syntax* errors only (including a reserved word such as ``lambda`` used as a name): an expression that parses
but names an unknown function, constant, or namespace raises
``UnknownNameError``, and one that uses a construct the target language has no
equivalent for raises ``ValueError`` when it is rendered, not when it is parsed.

.. automodule:: formulate.exceptions
   :members:
   :show-inheritance:
