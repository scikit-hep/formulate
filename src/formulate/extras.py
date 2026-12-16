# Licensed under a 3-clause BSD style license, see LICENSE.

"""Loaders for the optional dependencies.

Translating expressions needs nothing beyond formulate's own requirements, so
the packages that evaluation runs on are not installed with it. Each function
here imports one of them on first use and returns the module, or raises
``ModuleNotFoundError`` saying how to install it, so that the error a user sees
names the fix rather than only the missing module.
"""

import importlib
from types import ModuleType


def _missing(package: str, extra: str) -> str:
    return f"""install the '{package}' package with:

    pip install {package}

or install formulate with the '{extra}' extra:

    pip install "formulate[{extra}]\""""


def numpy() -> ModuleType:
    """Import and return NumPy, which the default ``"python"`` engine runs on.

    :raises ModuleNotFoundError: if NumPy is not installed.
    """
    try:
        return importlib.import_module("numpy")
    except ModuleNotFoundError as err:
        raise ModuleNotFoundError(_missing("numpy", "numpy")) from err


def numexpr() -> ModuleType:
    """Import and return NumExpr, which the ``"numexpr"`` engine runs on.

    :raises ModuleNotFoundError: if NumExpr is not installed.
    """
    try:
        return importlib.import_module("numexpr")
    except ModuleNotFoundError as err:
        raise ModuleNotFoundError(_missing("numexpr", "numexpr")) from err
