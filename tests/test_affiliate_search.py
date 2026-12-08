import json
import logging
import socket
from unittest.mock import Mock

import requests

import pytest

from regtracker.sources.affiliate_public_http import PublicPublisherClient, _public_ip
from regtracker.sources.affiliate_publishers import assess_publisher, commission_trigger, market_evidence
from regtracker.sources.affiliate_search import (
    AFFPAPA, PORTALS, PORTAL_QUEUE, affpapa_page, discover_portal_leads, kva_publisher, qmra_publishers,
)
from regtracker.sources.affiliate_web import (
    discover_web, load_state, research_targets, result_leads, search_tabs, search_tasks, targets,
)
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
    session.get.return_value.json.return_value = {"account": {"plan_usage": 0, "plan_limit": 1000, "paygo_usage": None}}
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


def test_tavily_monthly_credit_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "test-key")
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
    settings = {"markets": {"CA": "en"}, "queries_per_run": 3}
    session = Mock()
    ctx = Context({}, session, "2026-12-31", tmp_path, set(), logging.getLogger("affiliate-test"))
    account = {"plan_usage": 999, "plan_limit": 1500, "paygo_usage": 0}
    session.get.return_value.json.return_value = {"account": account}
    session.post.side_effect = requests.Timeout()
    discover_web(ctx, settings)
    discover_web(ctx, settings)
    assert session.post.call_count == 1
    assert load_state(tmp_path)["tavily_budget"]["reserved"] == 1000
    assert session.post.call_args.kwargs["json"]["search_depth"] == "basic"
    ctx.today = "2027-01-01"
    account["plan_usage"] = 0
    session.post.side_effect = None
    session.post.return_value.json.return_value = {"results": []}
    discover_web(ctx, settings)
    assert session.post.call_count == 4
    assert load_state(tmp_path)["tavily_budget"]["reserved"] == 3
    del account["plan_usage"]
    discover_web(ctx, settings)
    assert session.post.call_count == 4


def test_public_publisher_discovery_uses_market_hints_and_keeps_complete_queue(tmp_path, monkeypatch):
    from regtracker.sources import affiliate_search

    first = '<link rel="next" href="/portals/page/2/" />'
    first += ('<div class="row"><h3><a href="/portals/example/">Example Sports Media</a></h3>'
              '<div class="tags"><a href="/market/united-kingdom/">United Kingdom</a>'
              '<a href="/market/sweden/">Sweden</a></div>'
              '<span class="igi-site-plain">example.co.uk</span></div>')
    second = ('<div class="row"><h3><a href="/portals/news/">Example News</a></h3>'
              '<div class="tags"><a href="/market/international/">International</a></div>'
              '<a class="igi-site-link" href="https://example.net/">example.net</a></div>'
              '<div class="row"><h3><a href="/affiliate-programs/operator/">Operator</a></h3></div>')
    session = Mock()
    session.get.side_effect = [Mock(status_code=200, content=first.encode()),
                               Mock(status_code=200, content=second.encode())]
    monkeypatch.setattr(affiliate_search, "robots_allowed", lambda *_: True)
    monkeypatch.setattr(affiliate_search, "RateLimiter", lambda *_: Mock())
    ctx = Context({}, session, "2026-12-08", tmp_path, {"SE"}, logging.getLogger("affiliate-test"),
                  allowed_jurisdictions={"GB", "SE"})
    discover_portal_leads(ctx)
    path = tmp_path / "debug" / PORTAL_QUEUE
    assert [row["name"] for row in json.loads(path.read_text())] == ["Example Sports Media", "Example News"]
    assert session.get.call_args.args[0] == PORTALS + "page/2/"
    settings = {"markets": {"GB": "en", "SE": "sv"}}
    tabs = search_tabs(ctx, [], settings)
    assert tabs["Affiliate search coverage"][1][0] == "United Kingdom"
    assert tabs["Affiliate search coverage"][1][7] == 1
    assert [row[0] for row in tabs["Affiliate leads"][1:]] == ["United Kingdom", "Market to verify"]
    qualified = [{"name": "Existing name", "jurisdiction": "GB", "website": "https://www.example.co.uk/",
                  "extra": {"vertical": "Affiliates"}}]
    assert len(search_tabs(ctx, qualified, settings)["Affiliate leads"]) == 2
    baseline = path.read_bytes()
    session.get.side_effect = [Mock(status_code=200, content=first.encode()), Mock(status_code=503)]
    discover_portal_leads(ctx)
    assert path.read_bytes() == baseline and ctx.source_warnings


def test_offshore_market_research_and_reading_later_web_result_pages(tmp_path, monkeypatch):
    settings = {"markets": {"GB": "en", "KM": "fr"}, "queries_per_run": 1,
                "expand_existing_markets": True, "search_all_markets": True}
    assert "KM" in research_targets(settings, {"GB"}, {"PA"})
    assert "PA" not in research_targets(settings, {"GB"}, {"PA"})
    assert set(targets(settings, {"GB"}, {"PA"})) == {"GB"}
    jobs = search_tasks({"KM": "fr"}, deep=True)
    assert any("Comoros" in query and "casino" in query for _, _, _, query, _ in jobs)
    assert any(site == "instagram.com" for *_, site in jobs)
    session = Mock()
    session.get.return_value.json.return_value = {"web": {"results": [
        {"url": f"https://publisher{i}.test/", "title": "Sportsbook comparison",
         "description": "We earn a commission when readers sign up with a sportsbook."} for i in range(20)
    ]}}
    ctx = Context({}, session, "2026-12-08", tmp_path, {"PA"}, logging.getLogger("affiliate-test"),
                  allowed_jurisdictions={"GB"})
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "test-key")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    discover_web(ctx, settings)
    assert load_state(tmp_path)["result_pages"]["GB:0"] == 1
    assert load_state(tmp_path)["markets"]["GB"]["publisher1.test"]["score"] == 3
    assert session.get.call_args.kwargs["params"]["offset"] == 0


def test_direct_disclosure_requires_paid_gambling_referrals_and_market_evidence(monkeypatch):
    from regtracker.sources import affiliate_publishers

    url = "https://publisher.test/"
    disclosure = url + "advertiser-disclosure"
    home = '<p>We review operators for Irish players.</p><a href="/advertiser-disclosure">Advertiser disclosure</a>'
    proof = "<p>We may earn a commission when readers register at a casino using our referral links.</p>"
    assert commission_trigger(proof)
    assert not commission_trigger(proof.replace("register", "click"))
    assert not commission_trigger("<p>Join our affiliate program to earn a commission.</p>" + proof)
    assert not market_evidence("<p>We do not accept US residents.</p>", "US")
    site = Mock()
    site.read.side_effect = lambda page: (page, {url: home, disclosure: proof}[page])
    monkeypatch.setattr(affiliate_publishers, "PublicPublisherClient", lambda _: site)
    row = {"host": "publisher.test", "urls": [url], "hints": {"GB"}, "certificates": {}}
    result = assess_publisher(row, {"GB", "IE"}, "2026-12-08")
    assert result["role_url"] == disclosure
    assert set(result["markets"]) == {"IE"}
    assert result["markets"]["IE"]["url"] == url
    assert result["markets"]["IE"]["basis"] == "Publisher-stated target market"
    assert not market_evidence("<p>New Jersey players use this service.</p>", "JE")
    assert market_evidence('<a href="/">USA - New Jersey</a>', "US")
    assert not market_evidence("<li>US Players: Not Accepted</li>", "US")
    assert not market_evidence("<p>For Ontario users, visit BetGuard and ConnexOntario.</p>", "CA")
    assert not affiliate_publishers.audience_markets("<p>UK residents have certain rights.</p>", {"GB"}, "https://site.test/privacy/")
    assert market_evidence("<h1>Best New Jersey Sports Betting Sites</h1>", "US")
    assert commission_trigger("<p>We receive a commission from sportsbooks.</p>"
                              "<p>Readers register through our links at a partner casino.</p>")
    assert not commission_trigger("<p>We receive a flat fee for placements.</p>"
                                  "<p>Readers register through our links at a partner casino.</p>")
    assert not commission_trigger("<p>We earn no commission when you register through our casino links.</p>")


def test_publisher_transport_rejects_private_addresses_and_offsite_redirects(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: [(0, 0, 0, "", ("127.0.0.1", 443))])
    with pytest.raises(ValueError, match="public addresses"):
        _public_ip("publisher.test")
    with pytest.raises(ValueError, match="public HTTPS"):
        PublicPublisherClient("https://publisher.test:444/")
    client = PublicPublisherClient("https://publisher.test/")
    with pytest.raises(ValueError, match="off-site"):
        client._request("https://internal.test/robots.txt", 1)


def test_public_ranked_publisher_directory_and_market_certificate():
    listing = "https://dash2.affpapa.com/profile/04e1b64d-a702-4932-9638-8eb05357a02e"
    markup = (f'<article class="dir_card"><a href="{listing}">Publisher</a>'
              '<img src="/images/flags/ca.svg">'
              '<a class="site_link" href="https://publisher.test/">publisher.test</a></article>'
              '<link rel="next" href="/best-igaming-affiliates/pages/2/">')
    rows, following = affpapa_page(markup, AFFPAPA)
    assert rows[0]["markets"] == ["CA"] and rows[0]["website"] == "https://publisher.test/"
    assert following == AFFPAPA + "pages/2/"
    cert = "https://qmra.eu/publisher-a-trusted-qmra-website-for-the-canadian-ontario-market/"
    markup = ('<a href="https://publisher.test/"><img src="publisher.svg"></a>'
              f'<a href="{cert}">View QMRA Certificate</a>')
    assert qmra_publishers(markup, "https://qmra.eu/members/affiliates/")[cert]["markets"] == ["CA"]


def test_saved_leads_replay_without_paid_search(tmp_path, monkeypatch):
    from regtracker.sources import affiliate_publishers as publishers
    from regtracker.sources.affiliate_web import save_state

    config = {"markets": {"GG": "en", "US": "en", "IE": "en", "PA": "es"},
              "search_all_markets": True, "publisher_checks_per_run": 1}
    ctx = Context({}, Mock(), "2026-12-08", tmp_path, {"PA"}, logging.getLogger("test"),
                  allowed_jurisdictions={"GG", "US"})
    url = "https://review.test/"
    leads = {"review.test": {"score": 1, "title": "Publisher", "url": url, "query": "casino reviews"},
             "register.test": {"score": 3, "title": "Register", "url": "https://register.test/register",
                               "query": "casino reviews"}}
    save_state(tmp_path, {"markets": {"GG": leads}, "tavily_budget": {"month": "2026-12", "reserved": 30}})
    monkeypatch.setenv("TAVILY_API_KEY", "unused")
    discover_web(ctx, config)
    assert not ctx.session.method_calls
    markup = ('<p>We earn commission from casinos.</p><p>Players register through our links.</p>'
              '<p>We review sites for US players.</p><p>We serve Irish players.</p><p>Readers in Panama.</p>')
    site = Mock()
    site.read.return_value = (url, markup)
    monkeypatch.setattr(publishers, "PublicPublisherClient", lambda _: site)
    rows = publishers.verified_publishers(ctx, config, {}, "test")
    assert list(rows) == ["test:publisher:review.test:US"]
    state = load_state(tmp_path)
    assert state["tavily_budget"]["reserved"] == 30
    assert list(state["research_evidence"]) == ["test:publisher:review.test:IE"]
    assert state["saved_publisher_replay"] == ctx.today
    assert set(state["publisher_assessments"]["review.test"]["markets"]) == {"US", "IE"}
    reviews = {row[1]: row[3] for row in search_tabs(ctx, [], config)["Affiliate leads"][1:]}
    assert "Search market unconfirmed" in reviews["Publisher"]
    assert reviews["Register"] == "Manual review required"
