"""Referential-integrity checks for the hand-maintained reference tables."""

from collections import Counter

from eurodata.reference.blocs import BLOCS, MEMBERSHIPS
from eurodata.reference.borders import BORDERS
from eurodata.reference.countries import COUNTRIES

ISO3 = {c["iso3"] for c in COUNTRIES}
BLOC_CODES = {b["code"] for b in BLOCS}


def test_country_codes_are_well_formed_and_unique():
    for c in COUNTRIES:
        assert len(c["iso2"]) == 2 and c["iso2"].isupper() and c["iso2"].isalpha(), c
        assert len(c["iso3"]) == 3 and c["iso3"].isupper() and c["iso3"].isalpha(), c
        assert c["name"].strip(), c
    assert len({c["iso2"] for c in COUNTRIES}) == len(COUNTRIES)
    assert len(ISO3) == len(COUNTRIES)
    assert len({c["name"] for c in COUNTRIES}) == len(COUNTRIES)


def test_borders_reference_known_countries():
    unknown = {code for pair in BORDERS for code in pair} - ISO3
    assert not unknown, f"borders mention countries missing from COUNTRIES: {sorted(unknown)}"


def test_borders_have_no_self_loops_or_duplicate_pairs():
    assert all(a != b for a, b in BORDERS)
    # a border is undirected and must be stored once: (A, B) and (B, A) are the same pair
    canonical = Counter(frozenset(pair) for pair in BORDERS)
    duplicated = [sorted(pair) for pair, n in canonical.items() if n > 1]
    assert not duplicated, f"pairs listed more than once: {duplicated}"


def test_memberships_reference_known_countries_and_blocs():
    assert {m[0] for m in MEMBERSHIPS} <= ISO3
    assert {m[1] for m in MEMBERSHIPS} <= BLOC_CODES


def test_every_bloc_has_members_and_unique_code():
    assert len(BLOC_CODES) == len(BLOCS)
    used = {m[1] for m in MEMBERSHIPS}
    assert BLOC_CODES <= used, f"blocs without members: {sorted(BLOC_CODES - used)}"


def test_membership_years_are_plausible_and_ordered():
    for iso3, bloc, since, until in MEMBERSHIPS:
        assert 1945 <= since <= 2030, (iso3, bloc, since)
        if until is not None:
            assert until >= since, (iso3, bloc, since, until)
