import base64
import gzip
import json

import pytest

from regtracker import affiliate_contacts as ac
from regtracker.sheets import build_tabs


def fixture(monkeypatch, *others):
    item = {"name": "Example Person", "company": "Example Press", "aliases": "Example Bets",
            "profile": "https://www.linkedin.com/in/example-person", "role": "Founder",
            "evidence": "https://example.org/about", "role_source": "https://example.org/team",
            "basis": "Paid referrals", "date": "2025-01-01"}
    contacts = [item, *[{**item, **x} for x in others]]
    data = base64.b64encode(gzip.compress(json.dumps(contacts).encode())).decode()
    monkeypatch.setenv("AFFILIATE_CONTACTS", data)
    return {"name": "Example Bets", "jurisdiction": "GB", "active": True, "extra": {"vertical": "Affiliates"}}


def test_affiliate_join_keeps_search_links_out_of_people(monkeypatch):
    r = fixture(monkeypatch)
    other = {**r, "name": "Example Bets Plus", "linkedin": "https://www.linkedin.com/company/example-plus"}
    tabs = build_tabs([r, other, {**r, "jurisdiction": "US"}], [], {})
    assert len(tabs[ac.TITLE]) == 2
    assert "Example Person" not in str(r)
    header, first, second = tabs["United Kingdom (Affiliates)"]
    assert len(header) == len(first) == len(second)
    assert first[header.index("Company LinkedIn")] == ""
    assert first[header.index("Decision-maker")] == "Example Person"
    assert first[header.index("Contact status")] == "Recheck role"
    assert second[header.index("Company LinkedIn")] == other["linkedin"]
    assert second[header.index("Personal LinkedIn")] == ""


def test_affiliate_dnt_propagates_across_brands(monkeypatch):
    r = fixture(monkeypatch)
    tabs = build_tabs([r, {**r, "name": "Example Press", "flag": "DO NOT TOUCH"}], [], {})
    assert len(tabs[ac.TITLE]) == 1
    assert "Example Person" not in str(tabs)
    assert all(x[4] == "DO NOT TOUCH" for x in tabs["Affiliates (all countries)"][1:])


@pytest.mark.parametrize("bad", [{}, {"profile": "https://www.linkedin.com/company/business"},
                                  {"company": "Other", "aliases": "", "profile": "https://linkedin.com/in/example-person/"},
                                  {"company": "New", "aliases": "Example bets", "profile": "https://linkedin.com/in/new"}])
def test_duplicate_and_invalid_contacts(monkeypatch, bad):
    fixture(monkeypatch, bad)
    with pytest.raises(ValueError):
        ac.load_contacts()
