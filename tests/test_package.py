from __future__ import annotations

import subprocess
import sys

import formulate


def test_version():
    assert formulate.__version__


def test_translating_does_not_import_numpy():
    """NumPy is an optional dependency, needed only to evaluate. A fresh
    interpreter is the only place to see what importing and using formulate
    loads, since the test suite itself has long since imported NumPy."""
    script = (
        "import sys\n"
        "import formulate\n"
        "assert 'numpy' not in sys.modules, 'import formulate'\n"
        "expression = formulate.from_root('TMath::Sqrt(x**2 + y**2) > pi')\n"
        "expression.to_numexpr()\n"
        "expression.to_root()\n"
        "expression.to_python()\n"
        "formulate.from_numexpr('where(x > 1, x, 0)').to_numexpr()\n"
        "formulate.from_python('x // 2 + (y << 1)').to_python()\n"
        "assert 'numpy' not in sys.modules, 'parsing and converting'\n"
    )
    subprocess.run([sys.executable, "-c", script], check=True)
