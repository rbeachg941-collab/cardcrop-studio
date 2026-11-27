from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from rapidfuzz import fuzz

from .reference import (
    GRADERS,
    MANUFACTURERS,
    PARALLEL_COLORS,
    PARALLEL_FINISHES,
    PROMOTIONS,
    SETS,
    WRESTLERS,
)


@dataclass
class Line:
    text: str
    confidence: float = 1.0
    height: float = 0.0
    top: float = 0.0


@dataclass
class Field:
    value: Any
    confidence: float
    evidence: str | None = None


@dataclass
class CardFields:
    fields: dict[str, Field] = field(default_factory=dict)

    def set(self, name: str, value: Any, confidence: float, evidence: str | None = None) -> None:
        current = self.fields.get(name)
        if current is None or confidence > current.confidence:
            self.fields[name] = Field(value, round(confidence, 3), evidence)

    def value(self, name: str) -> Any:
        found = self.fields.get(name)
        return found.value if found else None

    def to_json(self) -> dict[str, Any]:
        return {
            "values": {k: v.value for k, v in self.fields.items()},
            "confidence": {k: v.confidence for k, v in self.fields.items()},
            "evidence": {k: v.evidence for k, v in self.fields.items() if v.evidence},
        }


def _norm(text: str) -> str:
    text = text.upper().replace("’", "'").replace("‘", "'")
    text = re.sub(r"[^A-Z0-9'&./#\- ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _contains_phrase(haystack: str, phrase: str) -> bool:
    return re.search(rf"(?<![A-Z0-9]){re.escape(phrase)}(?![A-Z0-9])", haystack) is not None


_CONFUSABLE = str.maketrans({"0": "O", "1": "I", "5": "S"})


def _letters(text: str) -> str:
    return re.sub(r"[^A-Z]", "", text.upper().translate(_CONFUSABLE))


def _match_strength(joined: str, line_letters: list[str], key: str) -> float:
    """1.0 for an exact phrase; lower when OCR dropped spaces or read O as 0 ("2024T0PPS", "SELECTWWE")."""
    if _contains_phrase(joined, key):
        return 1.0
    compact = _letters(key)
    if len(compact) >= 5:
        return 0.85 if any(compact in letters for letters in line_letters) else 0.0
    if len(compact) >= 3 and any(
        len(letters) > len(compact) and (letters.startswith(compact) or letters.endswith(compact)) for letters in line_letters
    ):
        return 0.7
    return 0.0


_WRESTLER_KEYS: list[tuple[str, str]] = []
for _canonical, _aliases in WRESTLERS.items():
    for _name in [_canonical, *_aliases]:
        _WRESTLER_KEYS.append((_norm(_name), _canonical))

_STOPWORDS = {
    *(_norm(k) for k in PROMOTIONS),
    *(_norm(a) for aliases in PROMOTIONS.values() for a in aliases),
    *(_norm(a) for aliases in MANUFACTURERS.values() for a in aliases),
    *(_norm(k) for _, _, keys in SETS for k in keys),
    "ROOKIE",
    "RC",
    "AUTOGRAPH",
    "AUTHENTIC",
    "RELIC",
    "CERTIFIED",
    "LEGENDS",
    "SUPERSTAR",
    "CHAMPION",
}


def match_wrestler(lines: list[Line]) -> Field | None:
    tallest = max((line.height for line in lines), default=1.0) or 1.0
    best: Field | None = None
    for line in lines:
        text = _norm(line.text)
        if len(text) < 3:
            continue
        size = line.height / tallest
        for key, canonical in _WRESTLER_KEYS:
            if len(key) < 3:
                continue
            # Short ring names (Kane, Edge, Pac) are ordinary words; require the whole line.
            exact = text == key if len(key) <= 5 else _contains_phrase(text, key)
            if exact:
                score = 100.0
            elif len(text) <= len(key) + 6:
                score = fuzz.ratio(text, key)
            elif len(key) >= 8:
                score = fuzz.partial_ratio(key, text)
            else:
                continue
            if score < 86:
                continue
            confidence = (score / 100) * (0.75 + 0.25 * size) * min(1.0, 0.6 + line.confidence * 0.4)
            if best is None or confidence > best.confidence:
                best = Field(canonical, confidence, line.text)
    return best


def guess_name(lines: list[Line]) -> Field | None:
    """When the roster has no match, the largest plain-word line is usually the name."""
    ranked = sorted(lines, key=lambda line: line.height, reverse=True)
    for line in ranked[:6]:
        text = _norm(line.text)
        words = text.split()
        if not 1 <= len(words) <= 4 or not re.fullmatch(r"[A-Z'.\- ]+", text):
            continue
        if text in _STOPWORDS or any(w in _STOPWORDS for w in words if len(w) > 3):
            continue
        if len(text) < 4:
            continue
        return Field(text.title(), 0.35, line.text)
    return None


YEAR_RE = re.compile(r"(?<!\d)(19[5-9]\d|20[0-4]\d)(?!\d)")
COPYRIGHT_RE = re.compile(r"(?:©|\(C\)|COPYRIGHT|\bC\b)\s*(19[5-9]\d|20[0-4]\d)")
SERIAL_RE = re.compile(r"(?<![\d/.])(\d{1,4})\s?/\s?(\d{1,4})(?![\d/.])")
CARD_NO_RE = re.compile(r"(?:^|[\s(])(?:N[O0]\.?|#)\s?([A-Z]{0,4}-?\d{1,4}[A-Z]?)(?:RC)?\b")
CODE_RE = re.compile(r"(?<![A-Z0-9-])([A-Z]{1,4}-[A-Z]{1,5}\d{0,3}|[A-Z]{1,4}-\d{1,4})(?![A-Z0-9-])")
GRADE_RE = re.compile(
    r"\b(GEM\s?MT|GEM\s?MINT|PRISTINE|BLACK\s?LABEL|MINT\+?|NM-MT\+?|NM\+?|EX-MT\+?|EX\+?|VG-EX\+?|VG\+?|GOOD|FAIR|POOR|AUTHENTIC)\s*(10|9\.5|9|8\.5|8|7\.5|7|6\.5|6|5\.5|5|4\.5|4|3\.5|3|2\.5|2|1\.5|1)?\b"
)
CERT_RE = re.compile(r"(?<!\d)(\d{7,10})(?!\d)")
NON_CODES = {"X-FRACTOR", "TIE-DYE", "NM-MT", "EX-MT", "VG-EX", "T-SHIRT"}


def _years(texts: Iterable[str]) -> Field | None:
    copyright_years = Counter()
    plain_years = Counter()
    for text in texts:
        for match in COPYRIGHT_RE.finditer(text):
            copyright_years[match.group(1)] += 1
        for match in YEAR_RE.finditer(text):
            plain_years[match.group(1)] += 1
    if copyright_years:
        year, _ = copyright_years.most_common(1)[0]
        return Field(int(year), 0.85, f"© {year}")
    if plain_years:
        year, count = plain_years.most_common(1)[0]
        return Field(int(year), 0.5 + min(0.2, 0.1 * (count - 1)), year)
    return None


def parse_card(front: list[Line], back: list[Line] | None = None) -> CardFields:
    back = back or []
    lines = front + back
    upper = [_norm(line.text) for line in lines]
    joined = " | ".join(upper)
    line_letters = [_letters(text) for text in upper]
    result = CardFields()

    wrestler = match_wrestler(front) or match_wrestler(back)
    if wrestler is None:
        wrestler = guess_name(front)
    if wrestler is not None:
        result.set("wrestler", wrestler.value, wrestler.confidence, wrestler.evidence)

    for canonical, keys in PROMOTIONS.items():
        strengths = [_match_strength(joined, line_letters, key) for key in keys]
        hits = [value for value in strengths if value]
        if hits:
            result.set("promotion", canonical, min(0.95, 0.6 + 0.15 * len(hits)) * max(hits), canonical)

    for canonical, keys in MANUFACTURERS.items():
        strength = max(_match_strength(joined, line_letters, key) for key in keys)
        if strength:
            result.set("manufacturer", canonical, 0.85 * strength, canonical)

    for name, maker, keys in SETS:
        for key in keys:
            strength = _match_strength(joined, line_letters, key)
            if strength:
                specificity = len(key) / 20
                confidence = strength * min(0.9, 0.45 + specificity + (0.15 if result.value("manufacturer") == maker else 0))
                result.set("set", name, confidence, key)
                if result.value("manufacturer") is None:
                    result.set("manufacturer", maker, confidence * 0.8, key)
                break

    year = _years(upper)
    if year is not None:
        result.set("year", year.value, year.confidence, year.evidence)

    for text in upper:
        if "/" in text and re.search(r"\d{1,2}/\d{1,2}/\d{2,4}", text):
            continue
        for match in SERIAL_RE.finditer(text):
            number, run = int(match.group(1)), int(match.group(2))
            if 1 <= number <= run <= 5000 and run not in {1950, 2000} and not (run >= 1900 and number < 13):
                result.set("serial_number", f"{number}/{run}", 0.75, match.group(0))
                result.set("print_run", run, 0.75, match.group(0))

    for text in upper:
        match = CARD_NO_RE.search(text)
        if match:
            result.set("card_number", match.group(1), 0.85, match.group(0).strip())
    if result.value("card_number") is None:
        for text in upper:
            for match in CODE_RE.finditer(text):
                code = match.group(1)
                if code not in NON_CODES and not SERIAL_RE.fullmatch(code):
                    result.set("card_number", code, 0.55, code)
    if result.value("card_number") is None and back:
        for line in sorted(back, key=lambda line: line.top)[:4]:
            text = _norm(line.text)
            if re.fullmatch(r"\d{1,3}", text):
                result.set("card_number", text, 0.45, text)
                break

    parallel = None
    for finish in PARALLEL_FINISHES:
        for text in upper:
            if not _contains_phrase(text, finish):
                continue
            color = next((c for c in PARALLEL_COLORS if _contains_phrase(text, c)), None)
            label = f"{color.title()} {finish.title()}" if color else finish.title()
            if finish == "PRIZM" and color is None:
                continue
            parallel = Field(label, 0.6 if color else 0.5, text)
            break
        if parallel:
            break
    if parallel:
        result.set("parallel", parallel.value, parallel.confidence, parallel.evidence)

    if any(re.search(r"(?<![A-Z])RC(?![A-Z])", t) or "ROOKIE" in t for t in upper):
        result.set("rookie", True, 0.8, "RC")
    if any(re.search(r"AUTOGRAPH|\bAUTO\b|SIGNATURES?\b|CERTIFIED AUTO", t) for t in upper):
        result.set("autograph", True, 0.8, "autograph")
    relic = next((t for t in upper if re.search(r"RELIC|MEMORABILIA|SWATCH|\bPATCH\b|MAT\s+RELIC|EVENT[- ]WORN|SHIRT", t)), None)
    if relic:
        result.set("relic", True, 0.75, relic)

    grader = next((g for g in GRADERS if g != "OTHER" and any(_contains_phrase(t, g) for t in upper)), None)
    if grader:
        grade = None
        for text in upper:
            match = GRADE_RE.search(text)
            if match and match.group(2):
                grade = match.group(2)
                break
            if match and "AUTHENTIC" in match.group(1):
                grade = "Authentic"
        if grade:
            result.set("grader", "BGS" if grader == "BECKETT" else grader, 0.8, grader)
            result.set("grade", grade, 0.75, grade)
            for text in upper:
                cert = CERT_RE.search(text)
                if cert:
                    result.set("cert_number", cert.group(1), 0.7, cert.group(1))
                    break
    return result
