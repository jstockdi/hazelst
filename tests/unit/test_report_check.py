"""report-check rules, with regression fixtures from the 2026-11-25 sample run.

`draft-first.json` carries the three precip-type errors of the sample run's
first narrative (finding 8): Killington, Cranmore, and Sunday River described
as rain or mix where `precip_type` was ice. `draft-checked.json` is the
corrected narrative and must pass every rule.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from hazelst import report_check
from hazelst.agents.prompts import role_prompt
from hazelst.agents.schemas import ReportDraft
from hazelst.digest import ReportDigest
from hazelst.report_check import check, precip_words

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "report" / "2026-11-25"


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / name).read_text())
    return data


def digest(**patch: Any) -> ReportDigest:
    data = load("digest.json")
    data.update(patch)
    return ReportDigest.model_validate(data)


def draft(name: str = "draft-checked.json", **mountains: str) -> ReportDraft:
    data = load(name)
    data["mountains"].update(mountains)
    return ReportDraft.model_validate(data)


def with_draft(**fields: Any) -> ReportDraft:
    data = load("draft-checked.json") | fields
    return ReportDraft.model_validate(data)


def edit_mountain(data: dict[str, Any], key: str, **fields: Any) -> dict[str, Any]:
    for m in data["mountains"]:
        if m["key"] == key:
            m.update(fields)
    return data


def rules(errors: list[report_check.CheckError]) -> list[str]:
    return [e.rule for e in errors]


# --- sample-run regression ------------------------------------------------------------


def test_checked_narrative_passes() -> None:
    assert check(draft(), digest()) == []


def test_first_draft_fails_the_three_precip_type_errors() -> None:
    errors = check(draft("draft-first.json"), digest())
    assert rules(errors) == ["precip_type"] * 3
    text = "\n".join(map(str, errors))
    for name in ("Killington", "Cranmore", "Sunday River"):
        assert name in text
    assert all("precip_type is ice" in e.message for e in errors)


@pytest.mark.parametrize(
    ("key", "text", "word"),
    [
        (
            "killington",
            "Dry through Thursday midday, then rain overnight that turns the summit"
            " to slush Friday.",
            "rain",
        ),
        ("cranmore", "A wintry mix Thursday night even on the low summit.", "wintry mix"),
        ("sunday_river", "Rain Thursday night that lingers into Friday.", "Rain"),
    ],
)
def test_each_sample_run_error_fails_alone(key: str, text: str, word: str) -> None:
    (error,) = check(draft(**{key: text}), digest())
    assert error.rule == "precip_type"
    assert repr(word) in error.message


def test_published_stratton_wording_also_fails() -> None:
    # The published sample narrative still said "wintry mix" for Stratton Thursday (ice).
    text = "A wintry mix starts late Thursday morning (NWS Albany)."
    (error,) = check(draft(stratton=text), digest())
    assert "Stratton Thu 26" in error.message


# --- precip-type words ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("freezing rain Thursday night", [("ice", "freezing rain")]),
        ("rain to the top Friday", [("rain", "rain")]),
        ("snow showers Saturday", [("snow", "snow showers")]),
        ("a wintry mix of sleet", [("mix", "wintry mix"), ("mix", "sleet")]),
        ("glaze and icy trails", [("ice", "glaze"), ("ice", "icy")]),
        ("almost no snow", []),
        ("not a drop of rain", []),
        ("dry until afternoon", []),
        ("dry through Thursday midday", []),
        ("dry Saturday", [("dry", "dry")]),
        ("rain at the base, snow up top", [("rain", "rain"), ("snow", "snow")]),
    ],
)
def test_precip_words(text: str, expected: list[tuple[str, str]]) -> None:
    assert precip_words(text) == expected


def test_mix_day_accepts_snow_and_rain_words() -> None:
    # Killington Saturday is `mix`.
    text = "Snow Saturday, with rain mixed in at times."
    assert check(draft(killington=text), digest()) == []


def test_snow_word_on_ice_day_fails() -> None:
    (error,) = check(draft(sugarloaf="Snow Thursday night."), digest())
    assert error.rule == "precip_type"


def test_precip_word_in_storm_section_checks_named_mountains() -> None:
    data = load("draft-checked.json")
    data["storm"] = "Friday brings rain to Sugarloaf."
    (error,) = check(ReportDraft.model_validate(data), digest())
    assert error.rule == "precip_type" and "Sugarloaf Fri 27" in error.message


def test_regional_precip_words_are_not_checked() -> None:
    data = load("draft-checked.json")
    data["storm"] = "Rain everywhere Friday."
    assert check(ReportDraft.model_validate(data), digest()) == []


def test_clause_without_mountain_follows_its_sentence() -> None:
    # From a live report-write draft: "it" is Killington (Saturday mix), not the best bet.
    why = (
        "Saturday is Sugarloaf's one day of plain snow at the summit. Killington gets more"
        " on Saturday, 0.9″, but it falls as a mix."
    )
    bet = {"mountain": "sugarloaf", "day": "2026-11-28", "why": why}
    assert check(with_draft(best_bet=bet), digest()) == []


def test_sunday_river_name_is_not_a_day() -> None:
    # "Sunday" inside "Sunday River" must not tie the clause to Sunday (dry).
    text = "Sunday River holds ice Thursday night."
    assert check(draft(sunday_river=text), digest()) == []


# --- mountains -------------------------------------------------------------------------


def test_every_mountain_exactly_once() -> None:
    data = load("draft-checked.json")
    del data["mountains"]["pico"]
    data["mountains"]["stowe"] = "Not on the roster."
    errors = check(ReportDraft.model_validate(data), digest())
    assert [str(e) for e in errors] == [
        "mountains: missing entry for pico",
        "mountains: unknown mountain 'stowe'",
    ]


# --- snow numbers ------------------------------------------------------------------------


def test_snow_number_must_match_json() -> None:
    errors = check(draft(killington="About 6″ Saturday."), digest())
    assert rules(errors) == ["snow_number"]
    assert "Killington" in errors[0].message


def test_snow_number_within_tolerance_or_range_passes() -> None:
    # Killington Saturday 0.9″; 5d range 0–2″.
    assert check(draft(killington="About 1.3″ Saturday; models 0–2″."), digest()) == []


def test_regional_snow_number_checked_against_any_mountain() -> None:
    data = load("draft-checked.json")
    data["storm"] = "Up to 12 inches by the weekend."
    errors = check(ReportDraft.model_validate(data), digest())
    assert rules(errors) == ["snow_number"]


def test_ice_and_liquid_amounts_are_not_snow() -> None:
    text = "Up to 0.5″ of ice Thursday night and 3″ of liquid."
    errors = check(draft(sugarloaf=text), digest())
    assert "snow_number" not in rules(errors)


# --- best bet --------------------------------------------------------------------------


def test_best_bet_unknown_mountain_and_day() -> None:
    errors = check(
        with_draft(best_bet={"mountain": "stowe", "day": "2026-12-02", "why": "Powder."}),
        digest(),
    )
    assert [str(e) for e in errors] == [
        "best_bet: unknown mountain 'stowe'",
        "best_bet: 2026-12-02 is not a forecast day in the digest",
    ]


def test_best_bet_must_be_open() -> None:
    data = edit_mountain(load("digest.json"), "sunday_river", season_open="2026-11-28")
    not_open = draft(sunday_river="Opens Saturday. " + draft().mountains["sunday_river"])
    errors = check(not_open, ReportDigest.model_validate(data))
    assert [str(e) for e in errors] == [
        "best_bet: Sunday River opens 2026-11-28, after the best-bet day 2026-11-26"
    ]


# --- storm type ------------------------------------------------------------------------


def test_storm_type_needs_support() -> None:
    errors = check(
        with_draft(headline="An Alberta clipper brings ice to Killington Thursday"), digest()
    )
    assert [e.rule for e in errors] == ["storm_type"]
    assert "clipper" in errors[0].message


def test_storm_type_from_discussion_only() -> None:
    # The fixture's `coastal` comes from GYX; without that word and storm_type it fails.
    data = load("digest.json")
    for d in data["discussions"]:
        d["storm_words"] = [w for w in d["storm_words"] if w != "coastal"]
    for m in data["mountains"]:
        m["storm_type"] = None
    errors = check(draft(), ReportDigest.model_validate(data))
    assert rules(errors) == ["storm_type"]


@pytest.mark.parametrize(
    ("phrase", "storm_type"),
    [
        ("A St. Lawrence low brings rain", "st_lawrence"),
        ("A cutter brings rain", "st_lawrence"),
        ("A low that redevelops on the coast brings snow", "miller_b"),
        ("Lake-effect bands bring snow", "lake_effect"),
        ("An ice storm glazes the summits", "ice_storm"),
        ("Overrunning snow arrives", "overrunning"),
    ],
)
def test_new_storm_types_need_a_storm_that_names_them(phrase: str, storm_type: str) -> None:
    """J54: a type word fails until the digest's storms (or a discussion) name the type."""
    text = f"{phrase} Thursday."
    errors = check(with_draft(storm=draft().storm + " " + text), digest())
    assert rules(errors) == ["storm_type"]
    storm = {"start": "2026-11-26", "end": "2026-11-27", "storm_type": storm_type}
    assert check(with_draft(storm=draft().storm + " " + text), digest(storms=[storm])) == []


def test_snow_showers_that_redevelop_are_not_a_storm_type() -> None:
    text = draft().storm + " Snow showers redevelop on the summits Thursday."
    assert "storm_type" not in rules(check(with_draft(storm=text), digest()))


def test_upslope_needs_tag_or_discussion() -> None:
    text = "NW-flow upslope keeps it snowing on the summit Saturday."
    assert rules(check(draft(loon=text), digest())) == ["storm_type"]
    data = edit_mountain(load("digest.json"), "pico")
    data["mountains"][1]["days"][3]["tags"].append("nw_upslope")
    assert check(draft(loon=text), ReportDigest.model_validate(data)) == []


# --- cautions --------------------------------------------------------------------------


def test_active_alert_must_be_in_cautions() -> None:
    data = edit_mountain(
        load("digest.json"), "stratton", alerts=[{"event": "Winter Weather Advisory"}]
    )
    errors = check(draft(), ReportDigest.model_validate(data))
    assert [str(e) for e in errors] == [
        "cautions: active alert 'Winter Weather Advisory' is not in cautions"
    ]
    fixed = with_draft(
        cautions=[*load("draft-checked.json")["cautions"], "Winter Weather Advisory for Stratton."]
    )
    assert check(fixed, ReportDigest.model_validate(data)) == []


def test_wind_hold_likely_day_must_be_in_cautions() -> None:
    data = load("digest.json")
    loon = next(m for m in data["mountains"] if m["key"] == "loon")
    loon["days"][1]["tags"].append("wind_hold_likely")  # Thursday
    dig = ReportDigest.model_validate(data)
    ice_only = load("draft-checked.json")["cautions"][1:]
    errors = check(with_draft(cautions=ice_only), dig)
    assert [str(e) for e in errors] == [
        "cautions: wind hold likely at Loon Thursday is not in cautions"
    ]
    fixed = with_draft(
        cautions=["Wind holds likely at Loon Thursday afternoon (gusts near 48 mph)."]
    )
    assert check(fixed, dig) == []
    wrong_day = with_draft(cautions=["Wind holds likely at Loon Friday."])
    assert rules(check(wrong_day, dig)) == ["cautions"]


def test_errors_are_strings_for_revise() -> None:
    errors = check(draft("draft-first.json"), digest())
    assert all(str(e).startswith("precip_type: ") for e in errors)
    assert date(2026, 11, 26) in digest().days


# --- phrases and elevations (J33) --------------------------------------------------------
# Fixture days used below (digest.json, re-derived with per-elevation types):
#   Fri 27: Killington ice (base rain, freezing rain at the summit); Stratton rain
#           (freezing rain at the summit); Loon rain (no freezing rain).
#   Sat 28: Loon snow at the summit, rain at the base.


def with_storm(text: str) -> ReportDraft:
    return with_draft(storm=text)


def test_with_binds_each_type_to_its_own_mountains() -> None:
    # Run 181's sentence shape: the "with" phrase names its own mountains.
    text = (
        "Friday brings freezing rain to Killington, Pico, Sunday River, and Sugarloaf,"
        " with rain at Loon."
    )
    assert check(with_storm(text), digest()) == []


def test_with_split_stays_strict() -> None:
    errors = check(
        with_storm("Friday brings rain to Killington, with freezing rain at Loon."), digest()
    )
    assert [str(e) for e in errors] == [
        "precip_type: Killington Fri 27: storm says 'rain' (rain); precip_type is ice",
        "precip_type: Loon Fri 27: storm says 'freezing rain' (ice); precip_type is rain;"
        " freezing_rain_at is []",
    ]


def test_snow_number_after_with_may_follow_the_list_before_it() -> None:
    # "2.7″ at Killington with a 0.7–6.3″ range and 0.1–4.5″ at Pico" (run 8): the range
    # follows Killington. Killington's 5d range in the fixture is 0–2″.
    text = "Up to 1.5″ at Killington with a 0–2″ range, and 0.5″ at Pico."
    assert check(with_storm(text), digest()) == []


def test_list_items_bind_their_own_day() -> None:
    # Each word is checked on its own day, not on any day of the sentence.
    errors = check(draft(killington="Dry Thursday, freezing rain Saturday."), digest())
    assert [e.message.split(":")[0] for e in errors] == ["Killington Thu 26", "Killington Sat 28"]
    ok = "Freezing rain Thursday, a mix Saturday, and dry Wednesday."
    assert check(draft(killington=ok), digest()) == []


def test_and_splits_days_with_their_own_claims() -> None:
    errors = check(draft(loon="Light snow Saturday and freezing rain Friday."), digest())
    assert [str(e) for e in errors] == [
        "precip_type: Loon Fri 27: mountains.loon says 'freezing rain' (ice); precip_type is"
        " rain; freezing_rain_at is []"
    ]


def test_claim_matches_its_stated_elevation() -> None:
    assert check(draft(loon="Snow up top Saturday and rain at the base."), digest()) == []
    (error,) = check(draft(loon="Rain Saturday."), digest())
    assert error.message.endswith("precip_type is snow")
    (error,) = check(draft(loon="Snow at the base Saturday."), digest())
    assert "at the base; base_precip_type is rain" in error.message


def test_freezing_rain_holds_where_the_digest_has_it() -> None:
    # Run 147: summit rain with freezing-rain hours ("Freezing rain Monday at Sugarloaf").
    assert check(with_draft(cautions=["Freezing rain Friday at Stratton."]), digest()) == []
    assert check(draft(stratton="Freezing rain at the summit Friday."), digest()) == []
    (error,) = check(draft(stratton="Freezing rain at the base Friday."), digest())
    assert "at the base; base_precip_type is rain; freezing_rain_at is [summit]" in error.message
    (error,) = check(with_draft(cautions=["Freezing rain Friday at Loon."]), digest())
    assert error.message.endswith("freezing_rain_at is []")


# --- headline ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headline",
    [
        "Freezing rain Thursday at all eight; no new snow through Sunday",
        "No new snow through Sunday at any of the eight",
        "Up to 1″ for Killington Saturday; freezing rain Thursday",
    ],
)
def test_headline_in_alert_shape_passes(headline: str) -> None:
    assert check(with_draft(headline=headline), digest()) == []


def test_headline_rules() -> None:
    long = "Ski the cold, quiet Thanksgiving morning; a coastal storm brings ice Thursday night"
    assert [str(e) for e in check(with_draft(headline=long), digest())] == [
        "headline: 13 words; at most 12",
        'headline: names no resort (name them, or say "all eight")',
    ]
    (error,) = check(with_draft(headline="Freezing rain at Sugarloaf Tuesday"), digest())
    assert str(error) == "headline: 'Tuesday' is not a forecast day in the digest"
    # Amounts and precip words in the headline go through the same checks as the prose.
    errors = check(with_draft(headline="6″ for Killington Saturday; rain Thursday"), digest())
    assert [e.rule for e in errors] == ["snow_number", "precip_type"]


# --- mountain groups, "otherwise", optional best bet (J37) ------------------------------
# Fixture Sat 28: the four Vermont mountains mix (rain at the base), Loon and Sugarloaf
# snow, Cranmore and Sunday River dry. Thu 26: ice at every summit.


def test_group_names_its_members_for_precip_types() -> None:
    text = "Saturday: wet snow mixed with rain on the Vermont summits, rain at the bases."
    assert check(with_storm(text), digest()) == []
    (error,) = check(with_storm("Saturday brings snow to the Maine mountains."), digest())
    assert str(error) == (
        "precip_type: Sunday River Sat 28: storm says 'snow' (snow); precip_type is dry"
    )


def test_all_eight_is_every_mountain() -> None:
    assert check(with_storm("Freezing rain Thursday at all eight."), digest()) == []
    errors = check(with_storm("Rain Saturday at all eight."), digest())
    assert [e.message.split(":")[0] for e in errors] == [
        "Loon Sat 28",
        "Cranmore Sat 28",
        "Sunday River Sat 28",
        "Sugarloaf Sat 28",
    ]


def test_the_rest_is_every_mountain_not_yet_named_in_the_sentence() -> None:
    ok = "Saturday: snow at Loon and Sugarloaf, a mix at the Vermont mountains; the rest stay dry."
    assert check(with_storm(ok), digest()) == []
    errors = check(with_storm("Saturday: snow at Loon and Sugarloaf; the rest stay dry."), digest())
    assert [e.message.split(":")[0] for e in errors] == [
        "Killington Sat 28",
        "Pico Sat 28",
        "Sugarbush Sat 28",
        "Stratton Sat 28",
    ]
    # Named in an earlier sentence does not count: "the rest" is then all eight.
    errors = check(with_storm("Saturday: snow at Loon. The rest stay dry Saturday."), digest())
    assert "Loon Sat 28" in {e.message.split(":")[0] for e in errors}


def test_the_rest_of_the_week_is_not_a_group() -> None:
    names = report_check._Names(digest())
    assert names.mountains_in("quiet the rest of the week")[0] == []
    assert [m.key for m in names.mountains_in("the rest stay dry", names.digest.mountains[:6])[0]]


def test_group_snow_amount_must_fit_every_member() -> None:
    # A list passes when any mountain has the number; a group must fit each member.
    assert check(with_storm("Saturday: 0.8″ at Stratton and Loon."), digest()) == []
    (error,) = check(with_storm("Saturday: up to 1″ at the New Hampshire mountains."), digest())
    assert str(error) == (
        "snow_number: storm: '1″' is said of a group, but matches no snow value for Cranmore"
        " (name the mountains it fits)"
    )


def test_group_counts_for_a_wind_hold_caution() -> None:
    data = load("digest.json")
    loon = next(m for m in data["mountains"] if m["key"] == "loon")
    loon["days"][1]["tags"].append("wind_hold_likely")  # Thursday
    dig = ReportDigest.model_validate(data)
    caution = "Thursday: freezing rain, and wind holds likely on the New Hampshire mountains."
    assert check(with_draft(cautions=[caution]), dig) == []


def test_headline_group_is_not_a_resort_name() -> None:
    (error,) = check(
        with_draft(headline="Freezing rain Thursday on the Vermont mountains"), digest()
    )
    assert str(error) == 'headline: names no resort (name them, or say "all eight")'


def test_otherwise_covers_every_day_the_entry_has_not_named() -> None:
    ok = (
        "Saturday: 0.9″ of wet snow mixed with rain up top;"
        " freezing rain Thursday and Friday, dry otherwise."
    )
    assert check(draft(killington=ok), digest()) == []
    (error,) = check(draft(loon="Saturday: 0.7″ of snow up top; dry otherwise."), digest())
    assert str(error) == (
        "precip_type: Loon Thu 26/Fri 27: mountains.loon says 'dry' (dry); precip_type is ice/rain"
    )


def test_through_a_day_covers_the_days_up_to_it() -> None:
    assert check(draft(cranmore="Little snow through Sunday."), digest()) == []
    (error,) = check(draft(cranmore="A little snow Saturday."), digest())
    assert error.rule == "precip_type"
    (error,) = check(draft(cranmore="Snow through Thursday."), digest())
    assert error.message.startswith("Cranmore Wed 25/Thu 26:")


def test_best_bet_may_be_null() -> None:
    assert check(with_draft(best_bet=None), digest()) == []
    data = load("draft-checked.json")
    del data["best_bet"]
    with pytest.raises(ValueError, match="best_bet"):
        ReportDraft.model_validate(data)


# --- phrasing found in the J37 comparison runs --------------------------------------------
# Each was a false error on a correct draft; each test also keeps the strict direction.


def test_elevation_is_read_within_its_list_part() -> None:
    # "snow up top, rain at the base": the elevation word nearest by offset was "up top".
    assert check(draft(loon="Saturday: 0.7″ of snow up top, rain at the base."), digest()) == []
    errors = check(draft(loon="Saturday: rain up top, snow at the base."), digest())
    assert [e.message.split(" says ")[1].split(";")[0] for e in errors] == [
        "'rain' (rain) at the summit",
        "'snow' (snow) at the base",
    ]


def test_with_does_not_split_a_mix_claim() -> None:
    ok = "Saturday: snow at Loon, and snow mixes with rain at Killington."
    assert check(with_storm(ok), digest()) == []
    bad = "Saturday: snow at Loon, and wet snow mixed with rain at Cranmore."
    words = [e.message.split(" says ")[1].split(" ")[0] for e in check(with_storm(bad), digest())]
    assert words == ["'snow'", "'mixed'", "'rain'"]  # each about Cranmore (dry), none about Loon


def test_a_claimless_part_with_its_own_day_does_not_take_the_claim() -> None:
    # "..., and Tuesday's gusts could hold the lifts" moved the freezing rain to Tuesday.
    ok = (
        "Friday is rain, with freezing rain at the summit and gusts to 40 mph,"
        " and Sunday's gusts could slow the lifts."
    )
    assert check(draft(stratton=ok), digest()) == []
    bad = "Friday is rain, and Sunday brings freezing rain at the summit."
    (error,) = check(draft(stratton=bad), digest())
    assert error.message.startswith("Stratton Sun 29:")


def test_a_leading_claim_keeps_the_clause_context() -> None:
    after_today = (
        "Saturday: 0.9″ of wet snow mixed with rain up top, rain at the base,"
        " after freezing rain on the summit Friday."
    )
    assert check(draft(killington=after_today), digest()) == []
    assert check(draft(killington="Snow and rain mixed Saturday."), digest()) == []
    # After a comma the claim stays with the mountains before it, not the next ones.
    ok = "Friday glazes Killington up top with freezing rain, Loon gets rain."
    assert check(with_storm(ok), digest()) == []
    bad = "Friday glazes Loon up top with freezing rain, Killington gets rain."
    assert [e.message.split(":")[0] for e in check(with_storm(bad), digest())] == [
        "Loon Fri 27",
        "Loon Fri 27",
        "Killington Fri 27",
    ]


def test_is_the_day_fails_in_every_section() -> None:
    # Owner rule (J37): no "X is the day" anywhere, not only in the headline.
    assert rules(check(draft(loon="Today is the day here: snow up top Saturday."), digest())) == [
        "voice"
    ]
    (error,) = check(with_storm("Saturday's the day: snow at Loon."), digest())
    assert str(error) == (
        'voice: storm says "Saturday\'s the day"; never write "X is the day",'
        " say what the day brings"
    )
    bet = {"mountain": "loon", "day": "2026-11-28", "why": "Saturday is the day for Loon."}
    assert rules(check(with_draft(best_bet=bet), digest())) == ["voice"]
    assert check(draft(loon="Saturday: snow up top, the day's only snow."), digest()) == []


# --- storm v2: the setup, the doubt, the surface (J37) -----------------------------------
# A v2 storm often names no day, so a day-less claim must still be checked.


def test_a_claim_with_no_day_must_hold_on_some_forecast_day() -> None:
    assert check(with_storm("Loon gets snow up top."), digest()) == []
    (error,) = check(with_storm("Cranmore gets snow."), digest())
    assert str(error) == (
        "precip_type: Cranmore any day: storm says 'snow' (snow); precip_type is dry/ice/rain"
    )


def test_a_claim_at_the_end_of_a_mountain_list_covers_the_list() -> None:
    ok = "Only the upper mountain at Killington, Pico and Sugarbush gets wet snow mixed with rain."
    assert check(with_storm(ok), digest()) == []
    # Cranmore, first in the list, used to escape: the claim bound only to the last name.
    bad = "Only the upper mountain at Cranmore, Killington and Pico gets wet snow mixed with rain."
    errors = check(with_storm(bad), digest())
    assert {e.message.split(":")[0] for e in errors} == {"Cranmore any day"}
    assert [e.message.split(" says ")[1].split(" ")[0] for e in errors] == ["'snow'", "'mixed'"]


@pytest.mark.parametrize(
    "text", ["the snow line sits near 3,000 ft", "a rain-snow line at the summits", "snow levels"]
)
def test_the_snow_line_is_not_a_precip_claim(text: str) -> None:
    assert precip_words(text) == []


def test_snow_line_height_matches_the_freezing_level_or_a_discussion() -> None:
    # Killington Sat 28 freezing level 3,281 ft; BTV's discussion states 2000 and 2500 ft.
    assert (
        check(with_storm("The snow line sits near 3,000 ft at Killington Saturday."), digest())
        == []
    )
    assert check(with_storm("Snow levels drop to 2,500 ft."), digest()) == []
    (error,) = check(
        with_storm("The snow line sits near 6,000 ft at Killington Saturday."), digest()
    )
    assert str(error) == (
        "snow_line: storm: snow line '6,000 ft' is not within 700 ft of a freezing level for"
        " Sat 28 (freezing_level_ft 3,281–3,281 ft) or a height a discussion states"
    )
    # A height that is not about the snow line is not checked.
    assert (
        check(with_storm("Freezing rain Thursday on Cranmore's 2,000-ft summit."), digest()) == []
    )


# --- strictness: escapes found by mutating real drafts before shipping (J37) ---------------


@pytest.mark.parametrize(
    "text",
    [
        "Vermont's summits get snow Sunday.",
        "Sugarbush is dry Sunday; the rest of the mountains get snow Sunday.",
        "Stratton stays dry through Friday.",
        "Behind Friday's cold front, Saturday brings freezing rain to Killington.",
        "Killington is freezing rain Saturday, and nothing accumulates through Saturday.",
    ],
)
def test_false_claims_do_not_escape(text: str) -> None:
    assert "precip_type" in rules(check(with_storm(text), digest()))


def test_whole_day_and_partial_day_dry_spells() -> None:
    assert check(with_storm("Cranmore stays dry Saturday through Sunday."), digest()) == []
    assert check(draft(stratton="Dry through Thursday midday."), digest()) == []


# --- best case, high end, generous end (J38) -------------------------------------------------


CORPUS = FIXTURES.parent / "corpus"


def sugarbush_digest(**windows: dict[str, Any]) -> ReportDigest:
    """The 2026-11-28 7 AM digest with Sugarbush's 2:40 PM windows (run 239): 4.0″, every
    day-1 value from AIFS 0.0 to HRRR 5.8."""
    data = json.loads((CORPUS / "call-9.json").read_text())["digest"]
    base = {
        "1d": {
            "snow_in": 4.0, "lo_in": 0.0, "hi_in": 5.8, "confidence": "medium", "nws_in": 1.4,
            "nws_disagrees": True,
            "by_model": {
                "gfs_global": 1.0, "ecmwf_ifs025": 2.0, "gem_global": 0.6, "ecmwf_ifs": 4.0,
                "ncep_hrrr_conus": 5.8, "gem_hrdps_continental": 5.5, "ncep_nbm_conus": 2.4,
                "ecmwf_aifs025_single": 0.0,
            },
        },
        "3d": {"snow_in": 4.1, "lo_in": 0.1, "hi_in": 5.9, "confidence": "medium"},
        "5d": {"snow_in": 4.1, "lo_in": 0.1, "hi_in": 5.9, "confidence": "medium"},
    }  # fmt: skip
    for m in data["mountains"]:
        if m["key"] == "sugarbush":
            m["windows"] = {k: {**v, **windows.get(k, {})} for k, v in base.items()}
    return ReportDigest.model_validate(data)


def best_case(digest: ReportDigest, **fields: Any) -> list[str]:
    data = json.loads((CORPUS / "call-9.json").read_text())["output"]
    draft = ReportDraft.model_validate({**data, **fields})
    return [str(e) for e in report_check.check_best_case(draft, digest)]


def test_best_case_below_the_model_range_fails() -> None:
    storm = "Our 4″ at Sugarbush is the models' best case; NWS Burlington has about 1″."
    assert best_case(sugarbush_digest(), storm=storm) == [
        "best_case: storm: 'best case' is said of 4″, but a model or the range is more than"
        " 0.5″ higher at Sugarbush (models to 5.8″)"
    ]


@pytest.mark.parametrize(
    "storm",
    [
        "Our 4″ at Sugarbush is the high end.",
        "Our 4″ at Sugarbush sits at the generous end of the models.",
        "Our 4″ at Sugarbush, against NWS Burlington's 1″, is a best-case number.",
        "Best case, Sugarbush gets 4″ today.",
        "Sugarbush gets 4″ today; that is the models' best case.",
        "Sugarbush gets 4″ today. That is the models' best case.",
        "Today's number at Sugarbush is the models' best case.",
        "Sugarbush gets 3–4″ today, the high end of the models.",
        "Our 4″ through Sunday at Sugarbush is the high end.",  # the 3d window
        "Only the best case gives Killington and Sugarbush 4″.",
    ],
)
def test_best_case_wording_fails_when_a_model_is_higher(storm: str) -> None:
    (error,) = best_case(sugarbush_digest(), storm=storm)
    assert "Sugarbush (models to 5." in error


@pytest.mark.parametrize(
    "storm",
    [
        "The models run from nothing to nearly 6″ at Sugarbush, so our 4″ is far from settled.",
        "The models' best case at Sugarbush is nearly 6″.",
        "The high end at Sugarbush is 5.5″.",  # within half an inch of HRRR
        "Our 4″ at Sugarbush is not the best case.",
        "NWS Burlington has 1″ at Sugarbush and the models' high end is 6″.",
    ],
)
def test_best_case_wording_the_range_supports_passes(storm: str) -> None:
    assert best_case(sugarbush_digest(), storm=storm) == []


def test_best_case_reads_model_values_and_the_window_the_phrase_names() -> None:
    storm = "Our 4″ at Sugarbush is the models' best case."
    models = {"gfs_global": 1.0, "ecmwf_ifs": 4.0}
    top = {"hi_in": 4.5, "by_model": models}
    assert best_case(sugarbush_digest(**{"1d": top}), storm=storm) == []
    over = {"hi_in": 4.6, "by_model": models}
    assert best_case(sugarbush_digest(**{"1d": over}), storm=storm) != []
    model_over = {"hi_in": 4.0, "by_model": {**models, "ncep_hrrr_conus": 4.6}}
    assert best_case(sugarbush_digest(**{"1d": model_over}), storm=storm) != []
    # "through Monday" is the 3d window, whose top is 5.9″.
    through = "Our 4″ through Monday at Sugarbush is the models' best case."
    assert best_case(sugarbush_digest(**{"1d": top}), storm=through) != []


def test_best_case_is_checked_in_every_section_about_its_own_mountain() -> None:
    d = sugarbush_digest()
    text = "Today: 4″ of heavy, wet snow, the high end of the models."
    base = json.loads((CORPUS / "call-9.json").read_text())["output"]
    (error,) = best_case(d, mountains={**base["mountains"], "sugarbush": text})
    assert error.startswith("best_case: mountains.sugarbush")
    bet = {"mountain": "sugarbush", "day": "2026-11-28", "why": "4″ is the best case."}
    (error,) = best_case(d, best_bet=bet)
    assert error.startswith("best_case: best_bet")
    # Killington's 1d range tops out at 2.2″, so 2″ is its high end.
    killington = {**base["mountains"], "killington": "Today: 2″ at best case."}
    assert best_case(d, mountains=killington) == []


def test_best_case_with_no_mountain_must_hold_somewhere() -> None:
    d = sugarbush_digest()
    assert best_case(d, storm="6″ is the models' best case.") == []
    assert best_case(d, storm="Nobody sees more than the best case.") == []


def test_best_case_rule_runs_in_check() -> None:
    storm = "Our 4″ at Sugarbush is the models' best case."
    data = json.loads((CORPUS / "call-9.json").read_text())["output"]
    draft = ReportDraft.model_validate({**data, "storm": storm})
    assert "best_case" in rules(check(draft, sugarbush_digest()))


# --- closed mountains (J42) --------------------------------------------------------------------
# The 2026-11-28 7 AM digest (call 9) with that morning's open states: Killington, Sunday
# River, and Sugarloaf open, the other five closed.

NOV_28_OPEN = {"killington": 7, "sunday_river": 3, "sugarloaf": 4}


def nov_28(**states: dict[str, Any]) -> ReportDigest:
    data = json.loads((CORPUS / "call-9.json").read_text())["digest"]
    for m in data["mountains"]:
        trails = NOV_28_OPEN.get(m["key"], 0)
        m["open_state"], m["trails_open"] = "open" if trails else "closed", trails
        m.update(states.get(m["key"], {}))
    return ReportDigest.model_validate(data)


def nov_28_draft(**fields: Any) -> ReportDraft:
    match = re.search(r"```json\n(.*?)\n```", role_prompt("report-write"), re.S)
    assert match is not None
    return ReportDraft.model_validate({**json.loads(match.group(1)), **fields})


def nov_28_entries(**entries: str) -> dict[str, str]:
    return {**nov_28_draft().mountains, **entries}


def bet(mountain: str, day: str = "2026-11-28") -> dict[str, str]:
    return {"mountain": mountain, "day": day, "why": "Worth the drive."}


def errors_for(digest: ReportDigest | None = None, **fields: Any) -> list[str]:
    return [str(e) for e in check(nov_28_draft(**fields), digest or nov_28())]


def test_published_nov_28_report_fails_on_closed_sugarbush() -> None:
    data = json.loads((CORPUS / "call-9.json").read_text())["output"]
    errors = [str(e) for e in check(ReportDraft.model_validate(data), nov_28())]
    assert errors == [
        "headline: offers snow at Sugarbush, which is closed; lead with the open mountains",
        *(
            f"mountains: {name} is closed, but its entry does not say it is not open"
            for name in ("Pico", "Sugarbush", "Stratton", "Loon", "Cranmore")
        ),
        "best_bet: Sugarbush is closed (its own report shows 0 trails open);"
        " pick an open mountain or null",
    ]


def test_best_bet_is_never_a_closed_mountain() -> None:
    assert errors_for(best_bet=bet("killington")) == []
    assert errors_for(best_bet=None) == []
    (error,) = errors_for(best_bet=bet("sugarbush"))
    assert error.startswith("best_bet: Sugarbush is closed")
    unknown = nov_28(sugarbush={"open_state": "unknown"})
    assert errors_for(unknown, best_bet=bet("sugarbush")) == []


def test_a_later_opening_day_allows_the_bet_from_that_day() -> None:
    opens = nov_28(sugarbush={"season_open": "2026-12-01"})
    assert errors_for(opens, best_bet=bet("sugarbush", "2026-12-01")) == []
    assert errors_for(opens, best_bet=bet("sugarbush", "2026-11-30")) == [
        "best_bet: Sugarbush opens 2026-12-01, after the best-bet day 2026-11-30"
    ]


@pytest.mark.parametrize(
    "headline",
    [
        "3.5″ for Sugarbush today; rain Monday at all eight",
        "1.2″ for Killington today, 3.5″ at Sugarbush; rain Monday",
        "1″ for Killington, Pico and Stratton today; rain Monday",
        "Wet snow for Sugarbush today; rain Monday at all eight",
        "3.5″ today; rain Monday at all eight",  # no mountain of that snow is open
        "Sugarbush today: 3.5″ up top",
    ],
)
def test_headline_never_offers_a_closed_mountains_snow(headline: str) -> None:
    (error,) = [e for e in errors_for(headline=headline) if e.startswith("headline: ")]
    assert "closed" in error and "lead with the open mountains" in error


@pytest.mark.parametrize(
    "headline",
    [
        "1.2″ for Killington today; rain Monday at all eight",
        "Little new snow at the open mountains; rain Monday at all eight",
        "No new snow at the open mountains through Wednesday",
        "Rain Monday at Sugarbush, Killington and Pico",  # a hazard, not an offer
        "No new snow at Sugarbush Sunday; rain Monday at all eight",
    ],
)
def test_headline_with_open_mountains_passes(headline: str) -> None:
    assert errors_for(headline=headline) == []


def test_headline_may_offer_snow_where_the_mountain_opens_or_is_unknown() -> None:
    headline = "3.5″ for Sugarbush today; rain Monday at all eight"
    assert errors_for(nov_28(sugarbush={"open_state": "unknown"}), headline=headline) == []
    storm = "6″ for all eight today"
    (error,) = [e for e in errors_for(headline=storm) if e.startswith("headline: ")]
    assert "Pico, Sugarbush, Stratton, Loon, Cranmore" in error


def test_the_open_mountains_names_the_open_ones() -> None:
    assert errors_for(storm="Monday rains on the open mountains.") == []
    errors = errors_for(storm="Sunday: freezing rain at the open mountains.")
    assert [e.split(" Sun 29")[0] for e in errors] == [
        "precip_type: Sunday River",
        "precip_type: Sugarloaf",
    ]
    # With no open mountain known, the words name no resort.
    data = json.loads((CORPUS / "call-9.json").read_text())
    unknown = ReportDigest.model_validate(data["digest"])
    draft = nov_28_draft(headline="No new snow at the open mountains")
    assert rules(check(draft, unknown)) == ["headline"]


@pytest.mark.parametrize(
    "text",
    [
        "Not open yet. Today: 3.5″ of wet snow up top.",
        "It isn't open yet. Monday is rain.",
        "Still closed. Monday is rain.",
        "Opens December 11. Monday is rain.",
        "Yet to open. Monday is rain.",
        "Not open yet, rain Monday.",
    ],
)
def test_a_closed_mountains_entry_says_so(text: str) -> None:
    assert errors_for(mountains=nov_28_entries(sugarbush=text)) == []
    assert errors_for(mountains=nov_28_entries(sugarbush="Monday is rain.")) == [
        "mountains: Sugarbush is closed, but its entry does not say it is not open"
    ]


def test_an_entry_for_an_open_or_unknown_mountain_need_not_say_so() -> None:
    text = "Saturday is snow mixed with rain. Monday is rain."
    assert errors_for(mountains=nov_28_entries(killington=text)) == []
    unknown = nov_28(sugarbush={"open_state": "unknown"})
    assert errors_for(unknown, mountains=nov_28_entries(sugarbush=text)) == []


@pytest.mark.parametrize("lead", ["Not open yet,", "Not yet open,", "No trails open,"])
def test_not_open_does_not_deny_the_weather_after_it(lead: str) -> None:
    (error,) = errors_for(mountains=nov_28_entries(sugarbush=f"{lead} snow Monday. Closed."))
    assert error.startswith("precip_type: Sugarbush Mon 30")


# --- mixed days ------------------------------------------------------------------------


def mixed_loon() -> ReportDigest:
    """Loon's Monday as 2026-12-16 was: rain turning to 3.2 in of snow."""
    data = nov_28(loon={"open_state": "open", "trails_open": 5}).model_dump(mode="json")
    loon = next(m for m in data["mountains"] if m["key"] == "loon")
    monday = next(d for d in loon["days"] if d["date"] == "2026-11-30")
    monday.update(precip_type="mix", snow_in=3.2, precip_in=0.49)
    return ReportDigest.model_validate(data)


def mixed_errors(text: str) -> list[str]:
    found = errors_for(mixed_loon(), mountains=nov_28_entries(loon=text))
    return [e for e in found if "Loon" in e and e.startswith(("mixed_snow", "precip_type"))]


@pytest.mark.parametrize(
    "text",
    ["Monday is rain.", "No new snow to ride: Monday is rain turning colder.", "Rain for days."],
)
def test_an_entry_that_leaves_out_a_mixed_days_snow_fails(text: str) -> None:
    (error,) = [e for e in mixed_errors(text) if e.startswith("mixed_snow")]
    assert error.startswith("mixed_snow: Loon Mon 30") and "3.2″" in error


@pytest.mark.parametrize(
    "text",
    ["Monday: rain turning to 3.2″ of snow.", "Monday is rain at first, then snow up top."],
)
def test_an_entry_with_a_mixed_days_rain_and_snow_passes(text: str) -> None:
    assert mixed_errors(text) == []


# --- weather ---------------------------------------------------------------------------------
# The 2026-11-28 digest with a sky per day: cloudy Saturday through Monday, sunny Tuesday,
# partly sunny Wednesday, at every mountain.

NOV_28_SKY = ["cloudy", "cloudy", "cloudy", "sunny", "partly_sunny"]


def nov_28_sky() -> ReportDigest:
    data = nov_28().model_dump(mode="json")
    for m in data["mountains"]:
        for day, sky in zip(m["days"], NOV_28_SKY, strict=True):
            day["sky"] = sky
    return ReportDigest.model_validate(data)


def weather_errors(**entries: str) -> list[str]:
    return [
        str(e)
        for e in check(nov_28_draft(mountains=nov_28_entries(**entries)), nov_28_sky())
        if e.rule == "weather"
    ]


def test_prompt_example_passes_with_skies() -> None:
    assert errors_for(nov_28_sky()) == []


@pytest.mark.parametrize(
    "text",
    [
        "Sunny Tuesday, gray today.",
        "Partly sunny Wednesday, overcast through Monday.",
        "Mostly cloudy Wednesday, clear Tuesday.",
        "Some sun Wednesday and a bluebird Tuesday.",
        "NWS Gray keeps the clouds through Monday.",
        "No sun through Monday.",
    ],
)
def test_sky_words_that_fit_pass(text: str) -> None:
    assert weather_errors(killington=text) == []


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("Sunny today.", "Sunny"),
        ("Cloudy Tuesday.", "Cloudy"),
        ("Gray today, gray Tuesday.", "gray"),
        ("Partly sunny Saturday.", "Partly sunny"),
    ],
)
def test_sky_words_that_contradict_the_day_fail(text: str, word: str) -> None:
    (error,) = weather_errors(killington=text)
    assert f"says {word!r}" in error and error.startswith("weather: Killington")


@pytest.mark.parametrize(
    ("text", "flagged"), [("Mixed sun Wednesday.", False), ("Mixed Wednesday.", True)]
)
def test_mixed_sun_is_not_a_precip_mix(text: str, flagged: bool) -> None:
    draft = nov_28_draft(mountains=nov_28_entries(killington=text))
    assert ("precip_type" in rules(check(draft, nov_28_sky()))) is flagged


def test_unknown_sky_is_not_checked() -> None:
    draft = nov_28_draft(mountains=nov_28_entries(killington="Sunny today."))
    assert "weather" not in rules(check(draft, nov_28()))


@pytest.mark.parametrize(
    "text",
    [
        "Summit highs 23–36°F.",  # Killington: highs 23-36, lows 16-27
        "Lows near 16°F Tuesday.",
        "A 30°F day today.",  # within 2°F of Saturday's high, 29
    ],
)
def test_temperatures_from_the_digest_pass(text: str) -> None:
    assert weather_errors(killington=text) == []


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("Summit highs 23–45°F.", "23–45°F"),
        ("Highs near 16°F Tuesday.", "16°F"),  # a low, not a high
        ("Lows near 36°F.", "36°F"),  # a high, not a low
        ("A frigid 5°F.", "5°F"),
    ],
)
def test_temperatures_not_in_the_digest_fail(text: str, number: str) -> None:
    (error,) = weather_errors(killington=text)
    assert repr(number) in error
