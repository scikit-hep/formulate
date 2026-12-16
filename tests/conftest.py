"""Keep the benchmarks untimed by default without making pytest-benchmark a
requirement of the suite.

`--benchmark-disable` cannot live in `addopts`: wherever the plugin is not
installed, pytest exits at startup with `unrecognized arguments` and runs
nothing at all, so a plain `pip install pytest` could not run the suite from an
sdist. Setting the option here keeps that default and leaves the plugin
optional. It is left alone under `--benchmark-only`, which refuses to run
alongside `--benchmark-disable`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    import pathlib

BENCHMARKS = "test_benchmarks.py"


def _benchmarks_available(config: pytest.Config) -> bool:
    return config.pluginmanager.hasplugin("benchmark")


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    if not _benchmarks_available(config):
        return
    if config.getoption("benchmark_only", default=False) or config.getoption(
        "benchmark_enable", default=False
    ):
        return
    config.option.benchmark_disable = True


def pytest_ignore_collect(collection_path: pathlib.Path, config: pytest.Config):
    """Leave the benchmarks out when the plugin is gone, rather than failing
    collection on the missing `benchmark` fixture and marker and taking the
    rest of the suite down with them."""
    if collection_path.name == BENCHMARKS and not _benchmarks_available(config):
        return True
    return None
