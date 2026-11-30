"""Method choice per mountain (method.py): the held-out season gate, live days, the CLI.

Fixtures are synthetic: lead-day-1 summit series and resort reports from
tests/unit/test_ratio.py, and `verification` rows for the live days.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from hazelst import cli, config, db, jobs, method, ratio
from hazelst.sources import historical_forecast
from tests.unit.test_learn import add_verification
from tests.unit.test_ratio import add_hours, add_report

CFG = config.load({})
MOUNTAINS = CFG.mountains
AS_OF = date(2026, 11, 27)


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    c = db.connect(tmp_path / "h.db")
    db.migrate(c)
    db.sync_mountains(c, MOUNTAINS)
    return c


def stored(conn: sqlite3.Connection, *methods: str) -> None:
    """A `forecast_window` row per method, so `method choose` treats it as a candidate."""
    run_id = db.start_run(conn, "report-build", AS_OF)
    conn.executemany(
        "INSERT INTO forecast_window (run_id, mountain, window, method, snow_in)"
        " VALUES (?, 'loon', '1d', ?, 1.0)",
        [(run_id, m) for m in methods],
    )


def two_seasons(conn: sqlite3.Connection) -> None:
    """Loon, 16 snow days a season: 10:1 in 2024-25, 20:1 in the held-out 2025-26."""
    for start, obs in ((date(2025, 1, 5), 2.4), (date(2026, 1, 5), 4.8)):
        for i in range(16):
            d = start + timedelta(days=i)
            add_hours(conn, d, "loon", snow={"gfs_global": 0.07}, temp=10)
            add_report(conn, "loon", d, obs)
    conn.commit()


# --- seasons -----------------------------------------------------------------------------------


def test_held_out_season_is_the_newest_complete_one() -> None:
    assert method.held_out_season(AS_OF) == (date(2025, 11, 1), date(2026, 4, 30))
    assert method.held_out_season(date(2026, 5, 1)) == (date(2025, 11, 1), date(2026, 4, 30))
    assert method.held_out_season(date(2026, 4, 30)) == (date(2024, 11, 1), date(2025, 4, 30))
    assert method.current_season(AS_OF) == (date(2026, 11, 1), date(2027, 4, 30))
    assert method.current_season(date(2027, 2, 1)) == (date(2026, 11, 1), date(2027, 4, 30))


# --- the rule ----------------------------------------------------------------------------------


def test_a_method_needs_a_margin_of_five_hundredths() -> None:
    assert method.decide({"raw_mean": 1.0, "resort_ratio": 0.95}) == ("resort_ratio", set())
    assert method.decide({"raw_mean": 1.0, "resort_ratio": 0.951}) == ("raw_mean", set())
    assert method.decide({"raw_mean": 1.0, "resort_ratio": 0.993}) == ("raw_mean", set())


def test_the_lowest_candidate_wins_and_a_tie_keeps_the_mean() -> None:
    maes = {"raw_mean": 2.0, "resort_ratio": 1.5, "fine_ratio": 1.2}
    assert method.decide(maes) == ("fine_ratio", set())
    # The lowest misses the margin: the mean stays, even though another beats it.
    assert method.decide({"raw_mean": 1.0, "a": 0.97, "b": 0.99}) == ("raw_mean", set())
    assert method.decide({"raw_mean": 2.0, "a": 1.5, "b": 1.5}) == ("raw_mean", set())


def test_corrected_is_shown_beside_never_as_the_headline() -> None:
    assert method.decide({"raw_mean": 2.0, "resort_ratio": 1.8, "corrected": 1.0}) == (
        "resort_ratio",
        {"corrected"},
    )
    assert method.decide({"raw_mean": 2.0, "corrected": 1.97}) == ("raw_mean", set())


# --- held-out season ---------------------------------------------------------------------------


def test_choose_scores_the_held_out_season(conn: sqlite3.Connection) -> None:
    two_seasons(conn)
    stored(conn, "raw_mean", "resort_ratio")
    rows = {(r.mountain, r.method): r for r in method.choose(conn, MOUNTAINS, AS_OF)}
    ratio_row = rows[("loon", "resort_ratio")]
    raw_row = rows[("loon", "raw_mean")]
    # Fit 10:1 on 2024-25: 2.4 in vs 4.8 observed; raw mean 1.68 (7:1).
    assert (ratio_row.n, ratio_row.mae_in, ratio_row.raw_mean_mae_in) == (16, 2.4, 3.12)
    assert (ratio_row.test_from, ratio_row.test_to) == (date(2025, 11, 1), date(2026, 4, 30))
    assert ratio_row.chosen and not raw_row.chosen
    # Every mountain gets a row; one without test days keeps the mean.
    assert {m.key for m in MOUNTAINS} == {k[0] for k in rows}
    assert rows[("killington", "raw_mean")].chosen and rows[("killington", "raw_mean")].n == 0


def test_candidates_are_the_methods_report_build_stores(conn: sqlite3.Connection) -> None:
    two_seasons(conn)
    rows = method.choose(conn, MOUNTAINS, AS_OF)
    # Nothing stored yet: `six_mean` is set for day 1 whether or not it has a score.
    assert {r.method for r in rows} == {"raw_mean", "six_mean"}
    stored(conn, "raw_mean", "resort_ratio", "corrected")
    loon = {r.method for r in method.choose(conn, MOUNTAINS, AS_OF) if r.mountain == "loon"}
    assert loon == {"raw_mean", "resort_ratio", "corrected", "six_mean"}


# --- live days ---------------------------------------------------------------------------------


def live_days(conn: sqlite3.Connection, count: int, *, edition: str = "0700") -> None:
    """Loon's live days this season: the mean misses by 2 in, resort_ratio by 1 in."""
    for i in range(count):
        d = date(2026, 11, 2) + timedelta(days=i)
        add_verification(conn, d, "loon", "raw_mean", 2.0, 4.0, edition=edition)
        add_verification(conn, d, "loon", "resort_ratio", 5.0, 4.0, edition=edition)
    conn.commit()


def test_twenty_live_snow_days_replace_the_held_out_season(conn: sqlite3.Connection) -> None:
    two_seasons(conn)
    stored(conn, "raw_mean", "resort_ratio")
    live_days(conn, 25, edition="backfill")  # backfilled days are not live
    live_days(conn, 19)
    rows = {r.method: r for r in method.choose(conn, MOUNTAINS, AS_OF) if r.mountain == "loon"}
    assert rows["resort_ratio"].test_from == date(2025, 11, 1)
    live_days(conn, 20)
    rows = {r.method: r for r in method.choose(conn, MOUNTAINS, AS_OF) if r.mountain == "loon"}
    r = rows["resort_ratio"]
    assert (r.test_from, r.test_to, r.n) == (date(2026, 11, 2), date(2026, 11, 21), 20)
    assert (r.mae_in, r.raw_mean_mae_in, r.chosen) == (1.0, 2.0, True)


def test_live_days_need_every_candidate_and_snow(conn: sqlite3.Connection) -> None:
    stored(conn, "raw_mean", "resort_ratio")
    live_days(conn, 20)
    day = date(2026, 11, 25)
    add_verification(conn, day, "loon", "raw_mean", 0.0, 0.0)  # dry
    add_verification(conn, day, "loon", "resort_ratio", 0.1, 0.0)
    add_verification(conn, day + timedelta(days=1), "loon", "raw_mean", 3.0, 4.0)  # one method
    span = method.current_season(AS_OF)
    days, errors = method.live_errors(conn, "loon", {"raw_mean", "resort_ratio"}, span)
    assert len(days) == 20 and set(errors) == {"raw_mean", "resort_ratio"}


def test_a_days_editions_are_averaged(conn: sqlite3.Connection) -> None:
    d = date(2026, 11, 2)
    add_verification(conn, d, "loon", "raw_mean", 2.0, 4.0, edition="0700")
    add_verification(conn, d, "loon", "raw_mean", 3.0, 4.0, edition="0815")
    days, errors = method.live_errors(conn, "loon", {"raw_mean"}, method.current_season(AS_OF))
    assert days == [d] and errors["raw_mean"] == {d: 1.5}


# --- store, load, jobs, CLI --------------------------------------------------------------------


def test_store_replaces_the_table_and_load_reads_the_choice(conn: sqlite3.Connection) -> None:
    rows = [
        method.GateRow("loon", "raw_mean", None, None, 3, 1.0, 1.0, False),
        method.GateRow("loon", "resort_ratio", None, None, 3, 0.5, 1.0, True),
        method.GateRow("loon", "corrected", None, None, 3, 0.6, 1.0, True),
        method.GateRow("pico", "raw_mean", None, None, 3, 1.0, 1.0, True),
    ]
    now = datetime(2026, 11, 27, 7, tzinfo=UTC)
    method.store(conn, [method.GateRow("old", "raw_mean", None, None, 0, None, None, True)], now)
    assert method.store(conn, rows, now) == 4
    choice = method.load(conn)
    assert choice.headline == {"loon": "resort_ratio", "pico": "raw_mean"}
    assert choice.uses("resort_ratio") == ["loon"] and choice.shows("corrected") == ["loon"]


def test_skill_learn_rewrites_method_gate(tmp_path: Path) -> None:
    cfg = config.load({"HAZELST_DB": str(tmp_path / "h.db")})
    conn = db.connect(cfg.settings.db_path)
    db.migrate(conn)
    db.sync_mountains(conn, cfg.mountains)
    two_seasons(conn)
    stored(conn, "raw_mean", "resort_ratio")
    conn.commit()
    summary = jobs.run_job(cfg, "skill-learn", AS_OF)
    assert summary["method_gate"]["loon"] == "resort_ratio"
    assert summary["method_gate"]["pico"] == "raw_mean"
    assert summary["day1"] == "six_mean"
    n = conn.execute("SELECT count(DISTINCT mountain) FROM method_gate").fetchone()[0]
    assert n == len(cfg.mountains)


def test_cli_method_choose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "h.db"
    monkeypatch.setenv("HAZELST_DB", str(path))
    conn = db.connect(path)
    db.migrate(conn)
    db.sync_mountains(conn, MOUNTAINS)
    two_seasons(conn)
    stored(conn, "raw_mean", "resort_ratio")
    conn.commit()
    assert cli.main(["method", "choose", "--date", AS_OF.isoformat(), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "loon" in out and "dry run" in out
    lines = out.splitlines()
    header = next(line for line in lines if line.startswith("mountain"))
    assert header.split()[-1] == "role" and "chosen" not in header
    loon = {line.split()[1]: line.split()[7:] for line in lines if line.startswith("loon ")}
    assert loon["raw_mean"] == [] and loon["resort_ratio"] == ["headline"]
    assert "loon           six_mean" in out
    assert conn.execute("SELECT count(*) FROM method_gate").fetchone()[0] == 0
    assert cli.main(["method", "choose", "--date", AS_OF.isoformat()]) == 0
    chosen = conn.execute("SELECT method FROM method_gate WHERE mountain = 'loon' AND chosen = 1")
    assert {r[0] for r in chosen} == {"resort_ratio", "six_mean"}


def test_cli_schedule_prints_every_slot(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["schedule"]) == 0
    out = json.loads(capsys.readouterr().out)
    slots = {s["slot"]: s["steps"] for s in out["slots"]}
    assert slots["report-rebuild"] == ["report-build"]
    assert len(slots) == 11


# --- finer models (J29) ----------------------------------------------------------------------


def test_day_1_is_the_six_model_average_at_all_eight_whatever_scores_best() -> None:
    maes = {"raw_mean": 2.0, "resort_ratio": 1.5, "corrected": 1.4, "six_mean": 1.9}
    better = {m: 1.0 for m in ratio.FINE_METHODS if m != "six_mean"}
    assert len(MOUNTAINS) == 8
    for m in MOUNTAINS:
        for extra in [better, *({name: 1.0} for name in better)]:  # all of them, then each alone
            roles = {r.method: r.role for r in held_2025_26(m.key, maes | extra).values()}
            assert {k: v for k, v in roles.items() if v} == {
                "resort_ratio": "headline",
                "corrected": "beneath",
                "six_mean": "day1",
            }
    # Days 2-5 keep the global rule: Pico's resort-fitted method misses the margin.
    pico = held_2025_26("pico", {"raw_mean": 2.0, "resort_ratio": 1.97, "six_mean": 1.0})
    assert {k: r.role for k, r in pico.items() if r.chosen} == {
        "raw_mean": "headline",
        "six_mean": "day1",
    }
    # Without a score (every finer model thin, or no data) it stays set, with n = 0.
    unscored = held_2025_26("loon", {"raw_mean": 2.0, "resort_ratio": 1.5, "hrdps_ratio": 1.0})
    row = unscored["six_mean"]
    assert (row.n, row.mae_in, row.raw_mean_mae_in, row.role) == (0, None, None, "day1")
    assert [
        method.role(m) for m in ("resort_ratio", "corrected", "six_mean", "nbm_raw", "raw_mean")
    ] == ["headline", "beneath", "day1", "day1", "headline"]


def test_no_candidate_scored_on_short_lead_data_is_set_for_day_1() -> None:
    short_lead = {ratio.fine_method(m) for m in historical_forecast.MODELS} | {ratio.FINE_RATIO}
    assert short_lead == {"ifs9_ratio", "aifs_ratio", "fine_ratio"}
    assert method.DAY1_METHOD == "six_mean" and method.DAY1_METHOD not in short_lead
    assert not set(ratio.SIX_FINE) & set(historical_forecast.MODELS)
    assert set(ratio.SIX_FINE) == {"ncep_hrrr_conus", "gem_hrdps_continental", "ncep_nbm_conus"}


def held_2025_26(mountain: str, maes: dict[str, float]) -> dict[str, method.GateRow]:
    """The gate rows of a mountain whose 2 held-out days miss by each method's MAE."""
    days = (date(2026, 1, 5), date(2026, 1, 6))
    rows = method._rows(
        mountain,
        {m: dict.fromkeys(days, v) for m, v in maes.items()},
        (date(2025, 11, 1), date(2026, 4, 30)),
    )
    return {r.method: r for r in rows}


# method_gate on frank, 2026-11-29T00:03Z (held-out 2025-26), with a `six_mean` score added.
SUGARBUSH_MAES = {
    "raw_mean": 1.612, "resort_ratio": 1.273, "corrected": 1.324, "ifs9_ratio": 1.151,
    "fine_ratio": 1.179, "hrdps_ratio": 1.194, "nbm_raw": 1.244, "hrrr_ratio": 1.314,
    "nbm_ratio": 1.317, "aifs_ratio": 1.382, "six_mean": 1.24,
}  # fmt: skip
LOON_MAES = {
    "raw_mean": 1.563, "resort_ratio": 1.51, "corrected": 1.599, "nbm_raw": 1.374,
    "nbm_ratio": 1.387, "ifs9_ratio": 1.4, "fine_ratio": 1.407, "aifs_ratio": 1.418,
    "hrdps_ratio": 1.473, "hrrr_ratio": 1.537, "six_mean": 1.45,
}  # fmt: skip


def test_every_candidate_keeps_its_scores_beside_the_six_model_average(
    conn: sqlite3.Connection,
) -> None:
    sugarbush = held_2025_26("sugarbush", SUGARBUSH_MAES)
    assert {m: r.mae_in for m, r in sugarbush.items()} == SUGARBUSH_MAES
    assert {m: r.role for m, r in sugarbush.items() if r.chosen} == {
        "resort_ratio": "headline",
        "corrected": "beneath",
        "six_mean": "day1",
    }
    loon = held_2025_26("loon", LOON_MAES)
    assert {m: r.role for m, r in loon.items() if r.chosen} == {
        "resort_ratio": "headline",
        "six_mean": "day1",
    }
    with db.transaction(conn):
        method.store(
            conn, [*sugarbush.values(), *loon.values()], datetime(2026, 11, 29, tzinfo=UTC)
        )
    choice = method.load(conn)
    assert choice.day1 == {"loon": "six_mean", "sugarbush": "six_mean"}
    assert choice.headline == {"loon": "resort_ratio", "sugarbush": "resort_ratio"}
    assert choice.shows("corrected") == ["sugarbush"]


def test_twenty_live_days_do_not_choose_another_fine_candidate(conn: sqlite3.Connection) -> None:
    stored(conn, "raw_mean", "resort_ratio")
    for i in range(20):
        d = date(2026, 11, 1) + timedelta(days=i)
        for mountain in ("sugarbush", "loon"):
            for name, forecast in (
                ("raw_mean", 2.0), ("resort_ratio", 3.0), ("nbm_raw", 3.5), ("hrdps_ratio", 4.0),
            ):  # fmt: skip
                add_verification(conn, d, mountain, name, forecast, 4.0)
    conn.commit()
    cells = [
        ratio.RatioRow(m, model, ratio.ALL_BANDS, ratio.BOTH_SIDES, 10.0, 20, "2026-11-25")
        for m in ("sugarbush", "loon")
        for model in ("ncep_nbm_conus", "gem_hrdps_continental")
    ]
    with db.transaction(conn):
        ratio.store(conn, cells)  # enough fit days: neither model is thin
    rows = [r for r in method.choose(conn, MOUNTAINS, AS_OF) if r.n == 20]
    assert {r.mountain for r in rows if r.method == "hrdps_ratio" and r.mae_in == 0} == {
        "sugarbush",
        "loon",
    }
    chosen = {(r.mountain, r.method): r.role for r in rows if r.chosen}
    assert chosen == {
        ("sugarbush", "resort_ratio"): "headline",
        ("loon", "resort_ratio"): "headline",
    }
    # No live day has `six_mean` yet: every day still counts, and it stays set for day 1.
    unscored = [r for r in method.choose(conn, MOUNTAINS, AS_OF) if r.method == "six_mean"]
    assert len(unscored) == 8 and all(r.chosen and r.n == 0 for r in unscored)


def test_live_days_from_before_the_six_model_average_still_count(
    conn: sqlite3.Connection,
) -> None:
    stored(conn, "raw_mean", "resort_ratio", "six_mean")
    for i in range(20):
        d = date(2026, 11, 2) + timedelta(days=i)
        for mountain in ("pico", "loon"):
            add_verification(conn, d, mountain, "raw_mean", 2.0, 4.0)
            add_verification(conn, d, mountain, "resort_ratio", 5.0, 4.0)
            if i >= 15:  # stored from here on; NBM was stale at Loon on the last day
                six = 3.0 if i % 2 else 3.5
                if not (mountain == "loon" and i == 19):
                    add_verification(conn, d, mountain, "six_mean", six, 4.0)
                    add_verification(conn, d, mountain, "nbm_ratio", six, 4.0)
    conn.commit()
    with db.transaction(conn):
        ratio.store(
            conn,
            [
                ratio.RatioRow(m, "ncep_nbm_conus", "", "", 10.0, 20, "2026-11-25")
                for m in ("pico", "loon")
            ],
        )
    rows = {(r.mountain, r.method): r for r in method.choose(conn, MOUNTAINS, AS_OF)}
    for mountain, n, mae in (("pico", 5, 0.8), ("loon", 4, 0.75)):
        assert rows[(mountain, "raw_mean")].n == rows[(mountain, "resort_ratio")].n == 20
        assert rows[(mountain, "resort_ratio")].role == "headline"
        six_row = rows[(mountain, "six_mean")]
        assert (six_row.n, six_row.mae_in, six_row.role) == (n, mae, "day1")
        assert six_row.raw_mean_mae_in == 2.0  # on the same days
    assert {m for m, name in rows if name == "six_mean" and rows[(m, name)].chosen} == {
        m.key for m in MOUNTAINS
    }


def fine_seasons(conn: sqlite3.Connection) -> None:
    """Loon as `two_seasons`; HRRR forecasts twice GFS's snow water, NBM 0.1 in/h."""
    for start, obs in ((date(2025, 1, 5), 2.4), (date(2026, 1, 5), 4.8)):
        for i in range(16):
            d = start + timedelta(days=i)
            add_hours(conn, d, "loon", snow={"gfs_global": 0.07}, temp=10)
            add_hours(conn, d, "loon", snow={"ncep_hrrr_conus": 0.14}, temp=10)
            add_report(conn, "loon", d, obs)
    # NBM only in the held-out season: no fit days, so `nbm_raw` and `nbm_ratio` are thin.
    for i in range(16):
        add_hours(conn, date(2026, 1, 5) + timedelta(days=i), "loon",
                  snow={"ncep_nbm_conus": 0.2}, temp=10)  # fmt: skip
    conn.commit()


def test_choose_scores_fine_candidates_and_leaves_thin_ones_out(conn: sqlite3.Connection) -> None:
    fine_seasons(conn)
    stored(conn, "raw_mean")  # resort_ratio never stored: raw_mean is the only global method
    rows = {r.method: r for r in method.choose(conn, MOUNTAINS, AS_OF) if r.mountain == "loon"}
    # nbm_raw would score 4.8 in (no error), but NBM has no fit days through 2025-04-30.
    assert "nbm_raw" not in rows and "nbm_ratio" not in rows and "ifs9_ratio" not in rows
    assert rows["hrrr_ratio"].mae_in == 2.4  # 5:1 fitted on 2024-25 vs 20:1 observed
    assert not rows["hrrr_ratio"].chosen and rows["raw_mean"].chosen
    # GFS and HRRR at 5:1 each; NBM is thin, so it is not in the average.
    assert (rows["six_mean"].mae_in, rows["six_mean"].role) == (2.4, "day1")
    assert (rows["hrrr_ratio"].role, rows["raw_mean"].role) == ("", "headline")
    with db.transaction(conn):
        method.store(conn, rows.values(), datetime(2026, 11, 27, tzinfo=UTC))
    choice = method.load(conn)
    assert choice.day1 == {"loon": "six_mean"}
    assert choice.headline == {"loon": "raw_mean"}
