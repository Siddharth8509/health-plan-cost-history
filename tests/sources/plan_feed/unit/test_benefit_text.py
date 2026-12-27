from __future__ import annotations

import pytest

from src.sources.plan_feed.benefit_text import (
    NOT_COVERED,
    NOT_UNDERSTOOD,
    Share,
    is_shared_with_medical,
    parse_amount,
    parse_share,
    split_networks,
    visit_limit,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$40", Share("$", True, False, 40, 40, 0)),
        ("$1,250.50 after deductible", Share("$", True, False, None, 1250.5, 0)),
        ("30% after deductible", Share("%", True, False, None, 0, 30)),
        ("30%", Share("%", True, False, None, 0, 30)),
        ("$0", Share("FREE", True, False, 0, 0, 0)),
        ("$0 after deductible", Share("FREE", True, False, None, 0, 0)),
        ("No Charge", Share("FREE", True, False, 0, 0, 0)),
        ("No charge after deductible", Share("FREE", True, False, None, 0, 0)),
        ("$40 copay per visit", Share("$", True, False, 40, 40, 0)),
        ("$250 plus 30% after deductible", Share("PLUS", True, False, None, 250, 30)),
        ("$20 - $50", Share("$", True, False, 50, 50, 0)),
        ("20% - 30% after deductible", Share("%", True, False, None, 0, 30)),
        ("first 3 visit(s) $25 then 30% after deductible", Share("%", True, False, None, 0, 30, 3, 25)),
        ("first 3 visit(s) $0 then $0 after deductible", Share("FREE", True, False, None, 0, 0, 3, 0)),
        ("Not Covered", NOT_COVERED),
        ("", NOT_UNDERSTOOD),
        ("Unknown", NOT_UNDERSTOOD),
        ("$40 or 20%", NOT_UNDERSTOOD),
        ("50% up to $1,000", NOT_UNDERSTOOD),
        ("see brochure", NOT_UNDERSTOOD),
        # A price for something else than a visit. Reading only the amount would promise too little.
        ("$300 per day", NOT_UNDERSTOOD),
        ("$300 per day after deductible", NOT_UNDERSTOOD),
        ("$40 for the first 2 family members", NOT_UNDERSTOOD),
        ("30% of the allowed amount above $500", NOT_UNDERSTOOD),
        ("first 3 visit(s) $25 then $300 per day", NOT_UNDERSTOOD),
    ],
)
def test_parse_share(text: str, expected: Share) -> None:
    assert parse_share(text) == expected


def test_both_networks_are_split_and_the_limit_is_left_out() -> None:
    text = "In-Network: $30 / Out-of-Network: 50% after deductible | limit: 20 visit(s) per Benefit Period"
    assert split_networks(text) == ("$30", "50% after deductible")
    assert visit_limit(text) == 20


def test_a_missing_side_is_empty() -> None:
    assert split_networks("In-Network: $30") == ("$30", "")
    assert split_networks("Out-of-Network: $30") == ("", "$30")
    assert split_networks(None) == ("", "")
    assert visit_limit("In-Network: $30") is None


def test_a_second_network_tier_does_not_leak_into_the_first() -> None:
    text = "In-Network: $30 / In-Network-Tier-2: $60 / Out-of-Network: Not Covered"
    assert split_networks(text) == ("$30", "not covered")


def test_yearly_limits() -> None:
    assert parse_amount("In-Network: $2,000 / Out-of-Network: $4,000") == 2000
    assert parse_amount("In-Network: Included in Medical / Out-of-Network: Included in Medical") is None
    assert parse_amount("In-Network: Not Covered / Out-of-Network: $4,000") is None
    assert parse_amount(None) is None
    assert is_shared_with_medical("In-Network: Included in Medical / Out-of-Network: Included in Medical")
    assert not is_shared_with_medical("In-Network: $500 / Out-of-Network: Included in Medical")
