"""Timings for reading and converting expressions, across three shapes of input.

The three corpora are deliberately different shapes rather than three sizes of
the same thing, because they stress different parts of the pipeline. `CHAIN` is
a long flat run of binary operators, generated with the seeded generator in
`test_performance.py`, so it is the parser's throughput on a tree that is wide
and shallow. `SELECTION` is a real-world ROOT cut string, taken from the one in
issue #8: nested boolean groups, 37 distinct variables and arithmetic several
levels deep inside a call. `ANALYTIC` is function-heavy, so most of its cost is
in the identifier tables and the per-node serializer lookups rather than in the
grammar.

Reading and converting are timed apart. The conversion benchmarks start from an
AST parsed once and cached, so what they measure is the serializer and not the
parse that would otherwise dominate it. Nothing is built at import: a parser
regression should fail these benchmarks, not break collection for the file.

Benchmarks are disabled by default, from `tests/conftest.py`, which runs each
one once as an ordinary test for the cost of the call itself. Pass
`--benchmark-enable` for the numbers, and leave `--cov` off when you do:
coverage tracing roughly doubles the times and scatters them.
"""

from __future__ import annotations

import functools

import pytest

# `tests/conftest.py` keeps this file out of a suite-wide run when the plugin is
# missing, but that hook is not consulted for a path named on the command line,
# so skip on the import too.
pytest.importorskip("pytest_benchmark")

from test_performance import generate_long_expression

import formulate

# Long enough to be dominated by the expression rather than by call overhead,
# small enough that the whole file stays quick once enabled. Parsing is linear
# in the term count here, so a bigger number would buy no more information.
CHAIN_LENGTH = 1_000

# The real-world ROOT cut string from issue #8, minus the six clauses that call
# into the `ROOTex` namespace (`Leading`, `SecondLeading` and `ThirdLeading`,
# each on both `PT` and `Loki_MIPCHI2DV`): those names are not in
# `identifiers.py`, so the expression as posted raises
# `Unknown namespace "ROOTex"` before any of it is timed. What is left is the
# rest of that string, unchanged, and still the messiest input here.
SELECTION = (
    "((1 && Ds_h1_PT > 800 && Ds_h1_P > 3000.0 && Ds_h1_Loki_MIPCHI2DV > 10.0 && "
    "Ds_h1_TRACK_CHI2NDOF < 3.0 && Ds_h1_Loki_nVeloHits > 9)||(1 && Ds_h2_PT > 800 && "
    "Ds_h2_P > 3000.0 && Ds_h2_Loki_MIPCHI2DV > 10.0 && Ds_h2_TRACK_CHI2NDOF < 3.0 && "
    "Ds_h2_Loki_nVeloHits > 9)||(1 && Ds_h3_PT > 800 && Ds_h3_P > 3000.0 && "
    "Ds_h3_Loki_MIPCHI2DV > 10.0 && Ds_h3_TRACK_CHI2NDOF < 3.0 && "
    "Ds_h3_Loki_nVeloHits > 9))&&1 && Ds_h1_P > 2000.0 && Ds_h2_P > 2000.0 && "
    "Ds_h3_P > 2000.0 && Ds_h1_TRACK_CHI2NDOF < 3.0 && Ds_h2_TRACK_CHI2NDOF < 3.0 && "
    "Ds_h3_TRACK_CHI2NDOF < 3.0 && Ds_M > 1889.0 && Ds_M < 2049.0 && "
    "Ds_ENDVERTEX_CHI2/Ds_ENDVERTEX_NDOF < 25.0 && Ds_DIRA_OWNPV > 0.9994 && "
    "Ds_FDCHI2_OWNPV > 16.0 && Ds_Loki_BPVLTIME > 0.00015&&1 && Ds_M > 1900 && "
    "Ds_M < 2050 && Ds_Loki_M12 > 999.46 && Ds_Loki_M12 < 1039.46 && "
    "Ds_ENDVERTEX_CHI2/Ds_ENDVERTEX_NDOF < 6.0 && Ds_DIRA_OWNPV > 0.9999 && "
    "Ds_h1_P > 3000.0 && Ds_h1_P < 100000.0 && Ds_h2_P > 3000.0 && "
    "Ds_h2_P < 100000.0 && Ds_h3_P > 3000.0 && Ds_h3_P < 100000.0 && "
    "Ds_h1_ETA > 2.0 && Ds_h1_ETA < 5.0 && Ds_h2_ETA > 2.0 && Ds_h2_ETA < 5.0 && "
    "Ds_h3_ETA > 2.0 && Ds_h3_ETA < 5.0 && Ds_h1_TRACK_GhostProb < 0.3 && "
    "Ds_h2_TRACK_GhostProb < 0.3 && "
    "Ds_h3_TRACK_GhostProb < 0.3&&(Ds_BKGCAT == 0 || Ds_BKGCAT == "
    "10)&&(TMath::Sqrt(((Ds_h1_PE+Ds_h2_PE)*(Ds_h1_PE+Ds_h2_PE)) - "
    "(((Ds_h1_PX+Ds_h2_PX)*(Ds_h1_PX+Ds_h2_PX)) + "
    "((Ds_h1_PY+Ds_h2_PY)*(Ds_h1_PY+Ds_h2_PY)) + "
    "((Ds_h1_PZ+Ds_h2_PZ)*(Ds_h1_PZ+Ds_h2_PZ)))) > (1019.46-20.) && "
    "TMath::Sqrt(((Ds_h1_PE+Ds_h2_PE)*(Ds_h1_PE+Ds_h2_PE)) - "
    "(((Ds_h1_PX+Ds_h2_PX)*(Ds_h1_PX+Ds_h2_PX)) + "
    "((Ds_h1_PY+Ds_h2_PY)*(Ds_h1_PY+Ds_h2_PY)) + "
    "((Ds_h1_PZ+Ds_h2_PZ)*(Ds_h1_PZ+Ds_h2_PZ)))) < (1019.46+20.))"
)

# A realistic selection with a function at nearly every node: the identifier
# tables are consulted once per call on the way in and once per call on the way
# out, which a chain of bare operators never exercises.
ANALYTIC = (
    "TMath::Sqrt(mu1_px*mu1_px + mu1_py*mu1_py) > 25.0 && "
    "TMath::Sqrt(mu2_px*mu2_px + mu2_py*mu2_py) > 15.0 && "
    "TMath::Abs(mu1_eta) < 2.4 && TMath::Abs(mu2_eta) < 2.4 && "
    "TMath::Abs(TMath::ATan2(mu1_py, mu1_px) - TMath::ATan2(mu2_py, mu2_px)) > "
    "TMath::Pi()/2.0 && "
    "TMath::Log10(mu1_iso + 0.000001) < -1.5 && "
    "TMath::Log10(mu2_iso + 0.000001) < -1.5 && "
    "TMath::Exp(-0.5*((dimuon_mass - 91.1876)/2.4952)^2) > 0.05 && "
    "TMath::Sqrt(2.0*mu1_pt*mu2_pt*(1.0 - TMath::Cos(mu1_phi - mu2_phi))) > 60.0 && "
    "TMath::Abs(TMath::TanH(0.5*TMath::Log((e_tot + pz_tot)/(e_tot - pz_tot)))) "
    "< 0.99 && "
    "TMath::Floor(n_vertices/5.0) <= 8.0 && TMath::Ceil(pileup_weight*10.0) >= 1.0 && "
    "TMath::Tan(theta_star) * TMath::Sin(phi_star) < TMath::Sqrt2()"
)

# Built on first use rather than at import, so that a parser regression fails
# the benchmarks below instead of erroring during collection and taking the
# rest of the file with it. Each helper is cached, so the work still happens
# once per session and outside anything that is timed.
CORPORA = ("chain", "selection", "analytic")


@functools.cache
def sources() -> dict[str, str]:
    return {
        "chain": generate_long_expression(CHAIN_LENGTH),
        "selection": SELECTION,
        "analytic": ANALYTIC,
    }


@functools.cache
def asts() -> dict[str, formulate.AST]:
    return {name: formulate.from_root(source) for name, source in sources().items()}


@functools.cache
def numexpr_sources() -> dict[str, str]:
    """The canonical NumExpr form of each corpus, which is what a NumExpr parser
    actually gets handed in a round trip. Serialization is fully parenthesized,
    so these are longer and more deeply nested than the ROOT sources."""
    return {name: ast.to_numexpr() for name, ast in asts().items()}


READ_CASES = (
    "root/chain",
    "root/selection",
    "root/analytic",
    "numexpr/chain",
    "numexpr/selection",
    "numexpr/analytic",
)


def read_case(case: str) -> tuple[object, str]:
    language, corpus = case.split("/")
    if language == "root":
        return formulate.from_root, sources()[corpus]
    return formulate.from_numexpr, numexpr_sources()[corpus]


def _clear_parse_caches() -> None:
    """Clear the expression parse caches so read benchmarks time parsing
    rather than an `lru_cache` hit, while leaving the compiled grammars cached."""
    formulate._parse_root.cache_clear()
    formulate._parse_numexpr.cache_clear()


@pytest.mark.benchmark(group="read")
@pytest.mark.parametrize("case", READ_CASES)
def test_read(benchmark, case):
    parse, expression = read_case(case)

    parsed = benchmark.pedantic(
        parse,
        args=(expression,),
        setup=_clear_parse_caches,
        rounds=20,
        warmup_rounds=1,
    )

    assert parsed.variables


# Parametrized over the key rather than over the AST itself: `AST.__eq__` raises
# and `__hash__` is `None` on purpose, so nothing should hand a node to
# machinery that may compare or hash it.
@pytest.mark.benchmark(group="convert")
@pytest.mark.parametrize("backend", ["to_root", "to_numexpr", "to_python"])
@pytest.mark.parametrize("corpus", CORPORA)
def test_convert(benchmark, corpus, backend):
    convert = getattr(asts()[corpus], backend)

    converted = benchmark(convert)

    assert converted


@pytest.mark.benchmark(group="convert")
@pytest.mark.parametrize("corpus", CORPORA)
def test_collect_variables(benchmark, corpus):
    """The `variables` family walks the AST too, and is the walk a caller is
    most likely to run on its own rather than as part of a conversion."""
    ast = asts()[corpus]

    variables = benchmark(lambda: ast.variables)

    assert variables


ROUND_TRIPS = {
    "chain root->numexpr->root": ("chain", "to_numexpr", "to_root"),
    "chain numexpr->root->numexpr": ("chain", "to_root", "to_numexpr"),
    "selection root->numexpr->root": ("selection", "to_numexpr", "to_root"),
}


@pytest.mark.benchmark(group="round trip")
@pytest.mark.parametrize("case", list(ROUND_TRIPS))
def test_round_trip(benchmark, case):
    """What a caller pays end to end: parse, convert, parse the canonical form
    back, convert again. Dominated by the second parse, since the canonical form
    is fully parenthesized and much longer than the source it came from."""
    corpus, out, back = ROUND_TRIPS[case]
    expression = sources()[corpus]
    forward, backward = (
        (formulate.from_root, formulate.from_numexpr)
        if out == "to_numexpr"
        else (formulate.from_numexpr, formulate.from_root)
    )

    def round_trip():
        return getattr(backward(getattr(forward(expression), out)()), back)()

    # Re-converting the round-tripped string back to `out` must land on the
    # same canonical form: ROOT logical `&&`/`||` normalize to bitwise `&`/`|`
    # on the way through NumExpr (which has no logical operators), so the
    # fixed point is the `out` representation rather than the original source.
    # Computed outside the timed call, so asserting it costs the benchmark
    # nothing.
    canonical = getattr(forward(expression), out)()
    round_tripped = benchmark.pedantic(
        round_trip,
        setup=_clear_parse_caches,
        rounds=10,
        warmup_rounds=1,
    )

    assert getattr(forward(round_tripped), out)() == canonical
