import json
import logging
from unittest.mock import Mock

import requests

from regtracker.sources.affiliate_search import kva_publisher
from regtracker.sources.affiliate_web import discover_web, load_state, result_leads, search_tabs, search_tasks, targets
from regtracker.sources.base import Context


def test_kva_requires_named_publisher_with_matching_domain():
    html = ('<h2>Example Casino Reviews</h2>'
            '<p>Ben je doorgestuurd vanaf <b>example.nl</b>?</p>'
            '<p>Deze website is een officieel gecertificeerd lid.</p>'
            '<a href="https://www.example.nl/"><img alt="Publisher"></a>')
    assert kva_publisher(html) == ("Example Casino Reviews", "https://www.example.nl/")
    assert kva_publisher(html.replace("www.example.nl", "other.nl")) is None
    assert kva_publisher(html.replace("gecertificeerd lid", "toekomstig lid")) is None


def test_search_starts_across_permitted_markets_and_excludes_program_recruitment():
    selected = targets({"markets": {"NL": "nl", "BR": "pt", "GB": "en", "AU": "en"}},
                       {"NL", "BR", "GB"}, {"GB"})
    tasks = search_tasks(selected)
    assert [(code, family) for code, family, _, _, _ in tasks[:4]] == [
        ("NL", 0), ("BR", 0), ("NL", 1), ("BR", 1),
    ]
    assert "commissie" in tasks[0][3] and "comissão" in tasks[1][3]
    leads = result_leads([
        {"url": "https://www.example.nl/disclosure", "title": "Publisher",
         "content": "We earn commission when players register with a casino via our links."},
        {"url": "https://example.nl/about", "title": "Casino reviews", "content": "About us"},
        {"url": "https://bookmaker.example/affiliates", "title": "Sportsbook",
         "content": "Join our affiliate program. Earn commission on casino referrals."},
        {"url": "https://www.youtube.com/channel/abc", "title": "Betting tipster"},
        {"url": "https://www.youtube.com/channel/def", "title": "Betting tipster"},
    ])
    assert len(leads) == 3
    assert leads["example.nl"]["url"].endswith("/disclosure")
    assert leads["example.nl"]["score"] == 3


def test_search_keeps_progress_and_open_leads_without_promoting_them(tmp_path, monkeypatch):
    settings = {"markets": {"NL": "nl", "CA": "en"}, "queries_per_run": 1}
    response = Mock()
    response.json.return_value = {"results": [
        {"url": "https://example.nl/disclosure", "title": "Independent comparison",
         "content": "We earn commission when players register with a casino from our links."},
    ]}
    session = Mock()
    session.post.return_value = response
    ctx = Context({}, session, "2026-12-04", tmp_path, set(), logging.getLogger("affiliate-test"),
                  now="2026-12-04 10:00")
    monkeypatch.setenv("TAVILY_API_KEY", "test-key")
    discover_web(ctx, settings)
    session.post.side_effect = requests.Timeout()
    discover_web(ctx, settings)
    assert "Canada" in session.post.call_args.kwargs["json"]["query"]
    state = load_state(tmp_path)
    assert state["provider"] == "Search unavailable (Timeout)"
    assert list(state["queries"]) == ["NL:0"]
    (tmp_path / "debug").mkdir()
    (tmp_path / "debug" / "pa_affiliate_candidates.json").write_text(json.dumps([
        {"name": "Example referral", "source": "https://example.gov/report.pdf#page=2"},
    ]))
    tabs = search_tabs(ctx, [], settings)
    assert tabs["Affiliate search coverage"][2][1:4] == [0, 1, 1]
    assert tabs["Affiliate leads"][1][2] == "https://example.nl/disclosure"
