from __future__ import annotations

import pytest

from cardengine.comps import build_queries, charm_price, drop_outliers, relevant, summarize
from cardengine.wrestling.listing import TITLE_LIMIT, build_aspects, build_title, ebay_condition
from cardengine.wrestling.parse import Line, parse_card


def lines(*texts: str, heights: list[float] | None = None) -> list[Line]:
    heights = heights or [20.0] * len(texts)
    return [Line(t, 0.95, h, i * 30.0) for i, (t, h) in enumerate(zip(texts, heights, strict=True))]


def test_parses_modern_prizm_rookie_front_and_back():
    front = lines("PRIZM", "ROMAN REIGNS", "WWE", heights=[18, 44, 14])
    back = lines("12", "© 2023 Panini America, Inc.", "Roman Reigns is the Tribal Chief", "SILVER PRIZM", "RC")
    values = parse_card(front, back).to_json()["values"]
    assert values["wrestler"] == "Roman Reigns"
    assert values["year"] == 2023
    assert values["manufacturer"] == "Panini"
    assert values["set"] == "Prizm WWE"
    assert values["parallel"] == "Silver Prizm"
    assert values["promotion"] == "WWE"
    assert values["rookie"] is True
    assert values["card_number"] == "12"


def test_fuzzy_matches_ocr_typos_and_aliases():
    parsed = parse_card(lines("STONE C0LD STEVE AUSTlN", heights=[40]))
    assert parsed.value("wrestler") == "Stone Cold Steve Austin"
    assert parse_card(lines("Macho Man Randy Savage")).value("wrestler") == "Randy Savage"
    assert parse_card(lines("DEAN AMBROSE")).value("wrestler") == "Jon Moxley"


def test_short_ring_names_need_a_whole_line():
    assert parse_card(lines("CUTTING EDGE OF THE RING")).value("wrestler") != "Edge"
    assert parse_card(lines("EDGE", heights=[40])).value("wrestler") == "Edge"


def test_serial_number_autograph_and_relic():
    parsed = parse_card(lines("2022 TOPPS CHROME WWE", "BIANCA BELAIR", "AUTOGRAPH", "MAT RELIC", "23/50", "#RA-BB")).to_json()["values"]
    assert parsed["serial_number"] == "23/50"
    assert parsed["print_run"] == 50
    assert parsed["autograph"] is True
    assert parsed["relic"] is True
    assert parsed["card_number"] == "RA-BB"
    assert parsed["set"] == "Topps Chrome WWE"
    assert parsed["year"] == 2022


def test_dates_are_not_serial_numbers():
    parsed = parse_card(lines("JOHN CENA", "Born 4/23/1977"))
    assert parsed.value("serial_number") is None


def test_graded_slab_label():
    parsed = parse_card(lines("2021 PANINI SELECT WWE", "RHEA RIPLEY", "PSA", "GEM MT 10", "78451236"))
    assert parsed.value("grader") == "PSA"
    assert parsed.value("grade") == "10"
    assert parsed.value("cert_number") == "78451236"


def test_unknown_wrestler_falls_back_to_largest_name_line_with_low_confidence():
    parsed = parse_card(lines("TOPPS", "JORDAN ZEPHYR", heights=[12, 40]))
    assert parsed.value("wrestler") == "Jordan Zephyr"
    assert parsed.fields["wrestler"].confidence < 0.5


def test_title_fits_80_and_keeps_name():
    values = {
        "year": 2023,
        "manufacturer": "Panini",
        "set": "Prizm WWE",
        "wrestler": "Stone Cold Steve Austin",
        "card_number": "150",
        "parallel": "Gold Cracked Ice",
        "serial_number": "7/10",
        "rookie": True,
        "autograph": True,
        "relic": True,
        "promotion": "WWF",
    }
    title = build_title(values, {"type": "graded", "grader": "PSA", "grade": "10"})
    assert len(title) <= TITLE_LIMIT
    assert "Stone Cold Steve Austin" in title and "PSA 10" in title and "7/10" in title
    assert title.startswith("2023 Panini Prizm WWE")


def test_aspects_for_sports_card_singles():
    aspects = build_aspects(
        {"wrestler": "Cody Rhodes", "year": 2024, "manufacturer": "Topps", "set": "Topps Chrome WWE", "print_run": 99}, {"type": "ungraded"}
    )
    assert aspects["Sport"] == ["Wrestling"]
    assert aspects["Player/Athlete"] == ["Cody Rhodes"]
    assert aspects["Set"] == ["2024 Topps Chrome WWE"]
    assert aspects["Graded"] == ["No"]
    assert "Serial Numbered" in aspects["Features"]


def test_ebay_condition_descriptors_match_trading_card_ids():
    assert ebay_condition({"type": "ungraded", "card_condition": "excellent"}) == {
        "condition": "USED_VERY_GOOD",
        "conditionDescriptors": [{"name": "40001", "values": ["400011"]}],
    }
    graded = ebay_condition({"type": "graded", "grader": "BGS", "grade": "9.5", "cert_number": "0012345678"})
    assert graded["condition"] == "LIKE_NEW"
    assert graded["conditionDescriptors"] == [
        {"name": "27501", "values": ["275013"]},
        {"name": "27502", "values": ["275021"]},
        {"name": "27503", "additionalInfo": "0012345678"},
    ]
    with pytest.raises(ValueError):
        ebay_condition({"type": "graded", "grader": "PSA", "grade": "11"})


def test_comp_queries_relax_from_strict_to_loose():
    queries = build_queries({"year": 2023, "set": "Prizm WWE", "wrestler": "Roman Reigns", "card_number": "12", "parallel": "Silver Prizm"})
    assert queries[0] == "2023 Prizm WWE Roman Reigns #12 Silver Prizm"
    assert queries[-1] == "2023 Roman Reigns wrestling card"
    assert len(set(queries)) == len(queries)


def test_comp_relevance_rejects_lots_slabs_and_wrong_years():
    values = {"wrestler": "Roman Reigns", "year": 2023}
    ungraded = {"type": "ungraded"}
    assert relevant("2023 Panini Prizm WWE Roman Reigns #12", values, ungraded)
    assert not relevant("2023 Prizm WWE Roman Reigns PSA 10", values, ungraded)
    assert not relevant("Roman Reigns lot of 5 cards 2023", values, ungraded)
    assert not relevant("2022 Prizm Roman Reigns", values, ungraded)
    assert not relevant("2023 Prizm Seth Rollins", values, ungraded)
    assert relevant("2023 Prizm Roman Reigns PSA 10 Gem", values, {"type": "graded", "grader": "PSA", "grade": "10"})


def test_summary_prefers_sold_median_and_charm_prices():
    comps = [{"source": "ebay_sold", "price": p, "shipping": 0} for p in (10, 12, 14, 15, 200)]
    comps += [{"source": "ebay_active", "price": p, "shipping": 1} for p in (20, 22, 25)]
    comps = drop_outliers(comps)
    assert [c["included"] for c in comps[:5]] == [True, True, True, True, False]
    summary = summarize(comps)
    assert summary["sold"]["median"] == 13.0
    assert summary["suggested_price"] == 12.99
    assert summary["basis"] == "median of sold comparables"
    assert charm_price(12.99) == 12.99
    assert charm_price(0.4) == 0.99


def test_ocr_without_spaces_and_zero_for_o_still_identifies_the_card():
    lines = [
        Line("2024T0PPS", 0.95, 30, 10),
        Line("CHROMEWWE", 0.95, 30, 50),
        Line("CODYRHODES", 0.95, 60, 500),
        Line("NO.45", 0.9, 25, 620),
    ]
    fields = parse_card(lines).to_json()["values"]
    assert fields["wrestler"] == "Cody Rhodes"
    assert fields["manufacturer"] == "Topps"
    assert fields["set"] == "Topps Chrome WWE"
    assert fields["promotion"] == "WWE"
    assert fields["year"] == 2024
    assert fields["card_number"] == "45"


def test_compact_matching_does_not_invent_brands_inside_words():
    fields = parse_card([Line("STEVE AUSTIN", 0.95, 60, 500), Line("THE TEXAS RATTLESNAKE", 0.9, 25, 560)]).to_json()["values"]
    assert "manufacturer" not in fields and "set" not in fields


@pytest.mark.parametrize("text", ["N0.12 RC", "NO.12RC", "NO. 12", "#12"])
def test_card_number_survives_common_ocr_slips(text):
    fields = parse_card([Line("ROMAN REIGNS", 0.95, 60, 500), Line(text, 0.9, 25, 620)]).to_json()["values"]
    assert fields["card_number"] == "12"
