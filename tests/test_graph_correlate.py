import datetime as dt
import json
import random

import duckdb
import pytest
import pandas as pd

from eurodata.api import EuroData
from eurodata.db import init_schema
from eurodata.graph.build import build_graph
from eurodata.ingest.pipeline import load_records
from eurodata.model.seed import seed_all
from eurodata.sources.base import Record

COUNTRIES = ["FRA", "DEU", "ITA", "ESP", "POL"]
YEARS = list(range(2005, 2021))  # 16 years -> 15 growth-rate points/country


def _seeded():
    con = duckdb.connect(":memory:")
    for seq in ["seq_statistic", "seq_edge", "seq_snapshot", "seq_run"]:
        con.execute(f"CREATE SEQUENCE IF NOT EXISTS {seq} START 1")
    init_schema(con)
    seed_all(con)
    return con


def _synthetic_records(seed: int = 42) -> list[Record]:
    """Plants a real, lagged relationship: GDP and GDP-per-capita share a
    common yearly "macro shock", with GDP-per-capita responding one year
    *after* GDP -> a growth-rate correlation that's essentially invisible
    contemporaneously but strong at a 1-year lag, plus a clean lead/lag
    direction (GDP leads). Unemployment is unrelated noise, as a negative
    control that must NOT survive FDR correction.
    """
    rng = random.Random(seed)
    shocks = {y: rng.gauss(0, 0.04) for y in YEARS}
    records = []
    for iso3 in COUNTRIES:
        level_a, level_b, level_c = 100.0, 100.0, 100.0
        prev_shock = 0.0
        for y in YEARS:
            records.append(Record(iso3, "nama_10_gdp", y, round(level_a, 6)))
            records.append(Record(iso3, "sdg_08_10", y, round(level_b, 6)))
            records.append(Record(iso3, "une_rt_a", y, round(level_c, 6)))
            shock = shocks[y]
            level_a *= 1 + shock + rng.gauss(0, 0.002)
            level_b *= 1 + prev_shock + rng.gauss(0, 0.002)
            level_c *= 1 + rng.gauss(0, 0.02)
            prev_shock = shock
    return records


def _load_synthetic(con):
    load_records(con, "World Bank", _synthetic_records(), vintage=dt.date(2021, 1, 1))


def _indicator_node(con, api_code: str) -> int:
    iid = con.execute("SELECT id FROM indicator WHERE api_code = ?", [api_code]).fetchone()[0]
    return con.execute(
        "SELECT id FROM graph_node WHERE node_type = 'indicator' AND ref_id = ?", [iid]
    ).fetchone()[0]


def test_correlates_with_edge_planted_relationship_and_direction():
    con = _seeded()
    _load_synthetic(con)
    build_graph(con)

    edge_types = {r[0] for r in con.execute("SELECT DISTINCT edge_type FROM graph_edge").fetchall()}
    assert "CORRELATES_WITH" in edge_types

    gdp, gdp_pc, unemployment = (
        _indicator_node(con, code) for code in ("nama_10_gdp", "sdg_08_10", "une_rt_a")
    )

    rows = con.execute(
        "SELECT src_node_id, dst_node_id, weight, props FROM graph_edge WHERE edge_type = 'CORRELATES_WITH'"
    ).fetchall()
    by_pair = {frozenset((src, dst)): (src, dst, weight, props) for src, dst, weight, props in rows}

    # GDP and GDP-per-capita share the planted shock, one year apart ->
    # invisible contemporaneously but should survive via the lagged test.
    key = frozenset((gdp, gdp_pc))
    assert key in by_pair
    src, dst, weight, props = by_pair[key]
    assert weight > 0.7
    payload = json.loads(props)
    assert payload["q_value"] < 0.05
    assert payload["n_countries"] == len(COUNTRIES)
    assert payload["relationship"] == "a_leads_b"
    # GDP's shock happens a year before GDP-per-capita's -> GDP must lead,
    # and the edge (src -> dst) must point from leader to follower.
    assert payload["direction"] == "a_leads_b"
    assert (src, dst) == (gdp, gdp_pc)
    assert all("granger_p_a_to_b" in c for c in payload["per_country"])

    # Unemployment is unrelated noise -> must not survive FDR correction.
    assert frozenset((gdp, unemployment)) not in by_pair
    assert frozenset((gdp_pc, unemployment)) not in by_pair


def test_correlates_with_edges_are_idempotent():
    con = _seeded()
    _load_synthetic(con)
    build_graph(con)
    first = con.execute(
        "SELECT COUNT(*) FROM graph_edge WHERE edge_type = 'CORRELATES_WITH'"
    ).fetchone()[0]
    assert first > 0

    build_graph(con)
    second = con.execute(
        "SELECT COUNT(*) FROM graph_edge WHERE edge_type = 'CORRELATES_WITH'"
    ).fetchone()[0]
    assert second == first


def test_no_correlation_edges_without_enough_data():
    # Only one country/indicator loaded (mirrors test_graph_build.py's
    # minimal fixture) -> nowhere near MIN_COUNTRIES, no edges at all.
    con = _seeded()
    load_records(con, "Eurostat", [Record("DEU", "nama_10_gdp", 2020, 100.0)],
                 vintage=dt.date(2021, 1, 1))
    build_graph(con)
    count = con.execute(
        "SELECT COUNT(*) FROM graph_edge WHERE edge_type = 'CORRELATES_WITH'"
    ).fetchone()[0]
    assert count == 0


def test_correlation_graph_api():
    con = _seeded()
    _load_synthetic(con)
    build_graph(con)
    db = EuroData.from_connection(con)

    everything = db.correlation_graph()
    assert len(everything) == 1
    row = everything.iloc[0]
    assert {"GDP", "GDP per capita"} == {row["indicator_a"], row["indicator_b"]}
    assert row["domain_a"] == "Economy" and row["domain_b"] == "Economy"
    assert row["relationship"] == "a_leads_b"
    assert row["direction"] == "a_leads_b"
    assert row["q_value"] < 0.05
    assert row["n_countries"] == len(COUNTRIES)

    focused = db.correlation_graph(indicator="GDP")
    assert len(focused) == 1

    unrelated = db.correlation_graph(indicator="Unemployment Rate")
    assert unrelated.empty


def test_granger_p_does_not_swallow_api_errors(monkeypatch):
    """Regression: a broken statsmodels call must raise, not read as "no direction".

    statsmodels 0.15 removed the deprecated ``verbose`` kwarg from
    ``grangercausalitytests``. The resulting TypeError was caught by a bare
    ``except Exception`` and returned as ``None``, which silently turned every
    edge's direction into "undetermined" on a fresh install.
    """
    import pytest
    from eurodata.graph import correlate

    def broken(*args, **kwargs):
        raise TypeError("grangercausalitytests() got an unexpected keyword argument 'verbose'")

    monkeypatch.setattr(correlate, "grangercausalitytests", broken)
    y = pd.Series([float(i % 3) for i in range(12)])
    x = pd.Series([float((i + 1) % 4) for i in range(12)])
    with pytest.raises(TypeError):
        correlate._granger_p(y, x)


def test_fisher_pool_single_country_returns_its_own_r():
    from eurodata.graph.correlate import _fisher_pool

    r, p = _fisher_pool([0.6], [30])
    assert abs(r - 0.6) < 1e-9
    assert 0.0 < p < 0.05


def test_fisher_pool_weights_larger_samples_more():
    from eurodata.graph.correlate import _fisher_pool

    r, _ = _fisher_pool([0.9, 0.1], [100, 5])
    assert 0.8 < r < 0.9  # dominated by the n=100 country
    equal, _ = _fisher_pool([0.9, 0.1], [20, 20])
    assert 0.1 < equal < r


def test_fisher_pool_zero_correlation_is_not_significant_and_symmetric():
    from eurodata.graph.correlate import _fisher_pool

    r, p = _fisher_pool([0.0, 0.0], [15, 15])
    assert r == 0.0
    assert abs(p - 1.0) < 1e-9
    pos, p_pos = _fisher_pool([0.4, 0.3], [15, 20])
    neg, p_neg = _fisher_pool([-0.4, -0.3], [15, 20])
    assert abs(pos + neg) < 1e-12
    assert abs(p_pos - p_neg) < 1e-12


def test_fisher_pool_handles_perfect_correlation_without_overflow():
    from eurodata.graph.correlate import _fisher_pool

    r, p = _fisher_pool([1.0, -1.0, 1.0], [10, 10, 10])
    assert -1.0 <= r <= 1.0
    assert 0.0 <= p <= 1.0


def test_combine_p_ignores_missing_values_and_handles_empty():
    from eurodata.graph.correlate import _combine_p

    assert _combine_p([]) is None
    assert _combine_p([None, None]) is None
    only = _combine_p([0.03, None])
    assert only is not None and abs(only - 0.03) < 1e-9


def test_combine_p_rewards_consistent_evidence_and_survives_zero():
    from eurodata.graph.correlate import _combine_p

    combined = _combine_p([0.04, 0.04, 0.04])
    assert combined is not None and combined < 0.04
    assert _combine_p([0.9, 0.8, 0.95]) > 0.5
    zero = _combine_p([0.0, 0.5])
    assert zero is not None and 0.0 <= zero < 1e-100


def _growth_frame(series: dict[str, list[float]], start: int = 2000) -> pd.DataFrame:
    rows = [
        {"iso3": iso3, "year": start + i, "growth": g}
        for iso3, values in series.items()
        for i, g in enumerate(values)
    ]
    return pd.DataFrame(rows)


def test_pooled_lag_correlation_perfect_contemporaneous_relationship():
    from eurodata.graph.correlate import _pooled_lag_correlation

    base = [0.01, -0.02, 0.03, 0.00, -0.01, 0.02, 0.04, -0.03, 0.01, 0.02]
    leader = _growth_frame({c: base for c in ("FRA", "DEU", "ITA")})
    follower = _growth_frame({c: [2 * g for g in base] for c in ("FRA", "DEU", "ITA")})
    result = _pooled_lag_correlation(leader, follower, lag=0)
    assert result is not None
    assert result["n_countries"] == 3
    assert result["pooled_r"] > 0.99
    assert result["per_country"]["FRA"] == {"correlation": 1.0, "n_years": 10}


def test_pooled_lag_correlation_detects_one_year_lead_and_loses_a_year():
    from eurodata.graph.correlate import _pooled_lag_correlation

    base = [0.01, -0.02, 0.03, 0.00, -0.01, 0.02, 0.04, -0.03, 0.01, 0.02, -0.01]
    countries = ("FRA", "DEU", "ITA")
    leader = _growth_frame({c: base for c in countries})
    follower = _growth_frame({c: [0.0] + base[:-1] for c in countries})  # lags by one year
    lagged = _pooled_lag_correlation(leader, follower, lag=1)
    assert lagged is not None
    assert lagged["pooled_r"] > 0.99
    # the shifted merge drops one year of overlap per country
    assert lagged["per_country"]["DEU"]["n_years"] == 10


def test_pooled_lag_correlation_skips_short_constant_and_too_few_countries():
    from eurodata.graph.correlate import MIN_YEARS, _pooled_lag_correlation

    base = [0.01, -0.02, 0.03, 0.00, -0.01, 0.02, 0.04, -0.03, 0.01, 0.02]
    flat = [0.0] * len(base)  # no growth at all -> zero variance
    short = base[: MIN_YEARS - 1]
    leader = _growth_frame({"FRA": base, "DEU": base, "ITA": base, "ESP": base})
    follower = _growth_frame({"FRA": base, "DEU": base, "ITA": flat, "ESP": short})
    # ITA is constant and ESP is too short, leaving only two countries
    assert _pooled_lag_correlation(leader, follower, lag=0) is None

    follower_ok = _growth_frame({"FRA": base, "DEU": base, "ITA": base, "ESP": flat})
    result = _pooled_lag_correlation(leader, follower_ok, lag=0)
    assert result is not None
    assert set(result["per_country"]) == {"FRA", "DEU", "ITA"}


def test_growth_rate_frame_computes_yoy_change_per_country():
    from eurodata.graph.correlate import _growth_rate_frame

    con = _seeded()
    records = [
        Record("FRA", "nama_10_gdp", 2000, 100.0),
        Record("FRA", "nama_10_gdp", 2001, 110.0),
        Record("FRA", "nama_10_gdp", 2002, 99.0),
        Record("DEU", "nama_10_gdp", 2000, 50.0),
        Record("DEU", "nama_10_gdp", 2001, 50.0),
    ]
    load_records(con, "World Bank", records, vintage=dt.date(2021, 1, 1))
    iid = con.execute("SELECT id FROM indicator WHERE api_code = 'nama_10_gdp'").fetchone()[0]
    frame = _growth_rate_frame(con, iid)
    fra = frame[frame["iso3"] == "FRA"].set_index("year")["growth"]
    assert fra[2001] == pytest.approx(0.10)
    assert fra[2002] == pytest.approx(-0.10)
    deu = frame[frame["iso3"] == "DEU"]
    assert list(deu["growth"]) == [0.0]
    # first observation of each country has no growth rate
    assert 2000 not in set(frame["year"])


def test_growth_rate_frame_empty_for_indicator_without_data():
    from eurodata.graph.correlate import _growth_rate_frame

    con = _seeded()
    iid = con.execute("SELECT id FROM indicator WHERE api_code = 'nama_10_gdp'").fetchone()[0]
    assert _growth_rate_frame(con, iid).empty
