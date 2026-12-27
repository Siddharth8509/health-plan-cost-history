"""Turns the vendor's free text about costs into numbers.

    "In-Network: $40 / Out-of-Network: Not Covered"          -> $40 per visit; outside the network nothing
    "In-Network: 30% after deductible / ..."                 -> full price first, then 30%
    "In-Network: first 3 visit(s) $25 then 30% after deductible / ..."
    "In-Network: $250 plus 30% after deductible / ..."

Plain Python on purpose. There are far fewer different texts than rows, so the job reads each text once, and
every rule can be tested without Spark. A text that isn't understood gives `is_not_applicable`, never a guess. One
word that we don't know is enough: "$300 per day" is not a price per visit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_NUMBER = r"(\d+(?:\.\d+)?)"
_FIRST_VISITS = re.compile(rf"first (\d+) visit\(?s?\)?\s*(?:\$\s*{_NUMBER}|{_NUMBER}%)\s*(?:then|,)\s*(.*)")
_LIMIT = re.compile(r"\|\s*limit:?\s*(\d+)")
_DOLLARS = re.compile(rf"\$\s*{_NUMBER}")
_PERCENT = re.compile(rf"{_NUMBER}\s*%")
_UNKNOWN = ("", "unknown", "not applicable", "n/a")
_FREE = ("no charge", "unlimited", "included in medical")
_AFTER = "after deductible"
# What may stand next to the amounts without changing what they mean.
_HARMLESS = re.compile(r"\b(?:plus|copays?|copayment|coinsurance|per visit|per stay)\b|-")


@dataclass(frozen=True)
class Share:
    """What the member pays for one visit, prescription or stay."""

    share_type: str  # $ copay, % coinsurance, PLUS both, FREE, NC not covered, NA not understood
    is_covered: bool | None
    is_not_applicable: bool
    copay_before_deduct: float | None  # empty: the member pays the full price until the deductible is met
    copay_after_deduct: float | None
    coinsurance: float | None  # percent, 0 to 100
    first_visits: int | None = None  # this many visits have a price of their own
    first_visits_copay: float | None = None


NOT_COVERED = Share("NC", False, False, None, None, None)
NOT_UNDERSTOOD = Share("NA", None, True, None, None, None)


def split_networks(text: str | None) -> tuple[str, str]:
    """The part for doctors in the plan's network, and the part for all others."""
    lowered = _LIMIT.split((text or "").lower())[0]
    inside = re.search(r"in-network:\s*(.*?)\s*(?:/\s*(?:in-network-tier-2|out-of-network):|$)", lowered)
    outside = re.search(r"out-of-network:\s*(.*?)\s*(?:/|$)", lowered)
    return (inside[1] if inside else "", outside[1] if outside else "")


def visit_limit(text: str | None) -> int | None:
    """Visits per year that the plan pays for, from "| limit: 30 visit(s) per Benefit Period"."""
    found = _LIMIT.search((text or "").lower())
    return int(found[1]) if found else None


def parse_share(text: str) -> Share:
    """One side of a benefit text, for example "$40 after deductible"."""
    t = re.sub(r"\s+", " ", text.lower().replace(",", "")).strip()
    if t in _UNKNOWN:
        return NOT_UNDERSTOOD
    if "not covered" in t:
        return NOT_COVERED
    if t.removesuffix(_AFTER).strip() in _FREE:
        return Share("FREE", True, False, None if t.endswith(_AFTER) else 0.0, 0.0, 0.0)

    if first := _FIRST_VISITS.match(t):
        rest = parse_share(first[4])
        if rest.is_not_applicable or first[2] is None:
            return NOT_UNDERSTOOD
        return Share(
            rest.share_type, rest.is_covered, False, rest.copay_before_deduct, rest.copay_after_deduct,
            rest.coinsurance, int(first[1]), float(first[2]),
        )  # fmt: skip

    left = _HARMLESS.sub(" ", _PERCENT.sub(" ", _DOLLARS.sub(" ", t.replace(_AFTER, " "))))
    if left.strip():
        return NOT_UNDERSTOOD

    dollars = [float(v) for v in _DOLLARS.findall(t)]
    percents = [float(v) for v in _PERCENT.findall(t)]
    if not dollars and not percents:
        return NOT_UNDERSTOOD
    if "plus" in t:
        copay, coinsurance = float(sum(dollars)), float(sum(percents))
        kind = "PLUS"
    elif dollars and percents:
        return NOT_UNDERSTOOD
    else:
        # A range such as "$20 - $50" counts as its highest value, so nobody is promised too little.
        copay, coinsurance = max(dollars, default=0.0), max(percents, default=0.0)
        kind = "%" if percents else "$" if copay else "FREE"
    after_deductible = _AFTER in t
    # Without the words "after deductible" a copay counts from the first visit. A percentage always needs the
    # full price as its base, so before the deductible is met there is nothing to take a percentage of.
    before = None if after_deductible or coinsurance else copay
    return Share(kind, True, False, before, copay, coinsurance)


def parse_amount(text: str | None) -> float | None:
    """The in-network amount of a yearly limit, from "In-Network: $2,000 / Out-of-Network: $4,000"."""
    inside, _ = split_networks(text)
    found = _DOLLARS.search(inside.replace(",", ""))
    return float(found[1]) if found else None


def is_shared_with_medical(text: str | None) -> bool:
    """Drugs have no limit of their own: they count towards the medical one."""
    return "included in medical" in split_networks(text)[0]
