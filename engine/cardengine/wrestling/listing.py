from __future__ import annotations

import html
from typing import Any

from .reference import GRADE_IDS, GRADERS, UNGRADED_CONDITIONS, UNGRADED_LABELS

TITLE_LIMIT = 80


def _set_label(values: dict[str, Any]) -> str | None:
    card_set = values.get("set")
    maker = values.get("manufacturer")
    if card_set and maker and not str(card_set).lower().startswith(str(maker).lower()):
        return f"{maker} {card_set}"
    return card_set or maker


def build_title(values: dict[str, Any], condition: dict[str, Any]) -> str:
    tokens: list[tuple[str, int]] = []
    if values.get("year"):
        tokens.append((str(values["year"]), 90))
    label = _set_label(values)
    if label:
        tokens.append((label, 80))
    if values.get("wrestler"):
        tokens.append((str(values["wrestler"]), 100))
    if values.get("card_number"):
        tokens.append((f"#{values['card_number']}", 70))
    if values.get("parallel"):
        tokens.append((str(values["parallel"]), 75))
    if values.get("serial_number"):
        tokens.append((str(values["serial_number"]), 85))
    elif values.get("print_run"):
        tokens.append((f"/{values['print_run']}", 85))
    if values.get("rookie"):
        tokens.append(("RC", 72))
    if values.get("autograph"):
        tokens.append(("Auto", 88))
    if values.get("relic"):
        tokens.append(("Relic", 60))
    if condition.get("type") == "graded" and condition.get("grader") and condition.get("grade"):
        tokens.append((f"{condition['grader']} {condition['grade']}", 95))
    promotion = values.get("promotion")
    if promotion and not (label and promotion.lower() in label.lower()):
        tokens.append((str(promotion), 50))
    while tokens and len(" ".join(t for t, _ in tokens)) > TITLE_LIMIT:
        tokens.remove(min(tokens, key=lambda item: item[1]))
    title = " ".join(t for t, _ in tokens)
    return title[:TITLE_LIMIT].strip() or "Wrestling Trading Card"


def build_aspects(values: dict[str, Any], condition: dict[str, Any]) -> dict[str, list[str]]:
    aspects: dict[str, list[str]] = {
        "Sport": ["Wrestling"],
        "Type": ["Sports Trading Card"],
        "Original/Licensed Reprint": ["Original"],
        "Autographed": ["Yes" if values.get("autograph") else "No"],
        "Graded": ["Yes" if condition.get("type") == "graded" else "No"],
    }
    if values.get("wrestler"):
        aspects["Player/Athlete"] = [str(values["wrestler"])]
        aspects["Card Name"] = [str(values["wrestler"])]
    if values.get("manufacturer"):
        aspects["Manufacturer"] = [str(values["manufacturer"])]
    label = _set_label(values)
    if label:
        aspects["Set"] = [f"{values['year']} {label}" if values.get("year") else label]
    if values.get("year"):
        aspects["Season"] = [str(values["year"])]
        aspects["Year Manufactured"] = [str(values["year"])]
    if values.get("card_number"):
        aspects["Card Number"] = [str(values["card_number"])]
    if values.get("parallel"):
        aspects["Parallel/Variety"] = [str(values["parallel"])]
    if values.get("print_run"):
        aspects["Print Run"] = [str(values["print_run"])]
    if values.get("promotion"):
        aspects["League"] = [str(values["promotion"])]
    features = []
    if values.get("rookie"):
        features.append("Rookie")
    if values.get("serial_number") or values.get("print_run"):
        features.append("Serial Numbered")
    if values.get("relic"):
        features.append("Relic")
    if features:
        aspects["Features"] = features
    if condition.get("type") == "graded":
        if condition.get("grader"):
            aspects["Professional Grader"] = [str(condition["grader"])]
        if condition.get("grade"):
            aspects["Grade"] = [str(condition["grade"])]
        if condition.get("cert_number"):
            aspects["Certification Number"] = [str(condition["cert_number"])]
    return aspects


def ebay_condition(condition: dict[str, Any]) -> dict[str, Any]:
    """Inventory API condition + descriptors for trading-card categories (261328)."""
    if condition.get("type") == "graded":
        grader = str(condition.get("grader") or "OTHER").upper()
        grade = str(condition.get("grade") or "")
        if grade not in GRADE_IDS:
            raise ValueError(f"grade {grade!r} is not an eBay trading-card grade")
        descriptors: list[dict[str, Any]] = [
            {"name": "27501", "values": [GRADERS.get(grader, GRADERS["OTHER"])]},
            {"name": "27502", "values": [GRADE_IDS[grade]]},
        ]
        if condition.get("cert_number"):
            descriptors.append({"name": "27503", "additionalInfo": str(condition["cert_number"])[:30]})
        return {"condition": "LIKE_NEW", "conditionDescriptors": descriptors}
    card_condition = condition.get("card_condition") or "near_mint_or_better"
    if card_condition not in UNGRADED_CONDITIONS:
        raise ValueError(f"card condition {card_condition!r} is not an eBay ungraded value")
    return {
        "condition": "USED_VERY_GOOD",
        "conditionDescriptors": [{"name": "40001", "values": [UNGRADED_CONDITIONS[card_condition]]}],
    }


def condition_label(condition: dict[str, Any]) -> str:
    if condition.get("type") == "graded":
        return f"Graded {condition.get('grader', '')} {condition.get('grade', '')}".strip()
    return f"Ungraded - {UNGRADED_LABELS.get(condition.get('card_condition') or 'near_mint_or_better')}"


def build_description(title: str, values: dict[str, Any], condition: dict[str, Any], notes: str | None) -> str:
    rows = [
        ("Wrestler", values.get("wrestler")),
        ("Year", values.get("year")),
        ("Set", _set_label(values)),
        ("Card number", values.get("card_number")),
        ("Parallel", values.get("parallel")),
        ("Serial", values.get("serial_number")),
        ("Promotion", values.get("promotion")),
        ("Condition", condition_label(condition)),
    ]
    items = "".join(f"<li><b>{html.escape(k)}:</b> {html.escape(str(v))}</li>" for k, v in rows if v not in (None, ""))
    note = f"<p>{html.escape(notes)}</p>" if notes else ""
    return (
        f"<h2>{html.escape(title)}</h2><ul>{items}</ul>{note}"
        "<p>Photos show the actual card you will receive, front and back.</p>"
        "<p>Ships in a penny sleeve and top loader.</p>"
    )
