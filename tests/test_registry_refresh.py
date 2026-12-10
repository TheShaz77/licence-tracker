import logging
from unittest.mock import Mock

import pytest
import requests

from regtracker.sources.base import Context
from regtracker.sources.national import NationalSource


def context(tmp_path):
    return Context({}, Mock(), "2026-12-10", tmp_path, set(), logging.getLogger())


def table(name):
    return f"<table><tr><th>Company</th></tr><tr><td>{name}</td></tr></table>"


def test_paginated_register_with_repeated_companies_and_later_new_firm(monkeypatch, tmp_path):
    monkeypatch.setattr("regtracker.http.robots_allowed", lambda *args: True)
    spec = {"url": "https://example.org/{page}", "paginate": {"marker": "<td>([^<]+)"},
            "format": "html_table", "licence_type": "Finance"}
    source = NationalSource("EG", {"files": [spec]})
    pages = [f'<span class="page-numbers current">{n}</span><a class="page-numbers">4</a>'
             + table("Alpha" if n < 4 else "Beta") for n in range(1, 5)]
    read = Mock(side_effect=[page.encode() for page in pages])
    monkeypatch.setattr(source, "_get", read)
    rows, info, err, _ = source._paginate(context(tmp_path), spec, "FRA", {})
    assert err is None and info["pages"] == 4
    assert [row.name for row in rows] == ["Alpha", "Beta"]
    read.side_effect = [pages[0].encode(), requests.Timeout("timed out")]
    rows, _, err, _ = source._paginate(context(tmp_path), spec, "FRA", {})
    assert rows == [] and "page 2" in str(err)


@pytest.mark.parametrize("mode", ["render", "no key", "denied", "challenge", "HTTP 403", "static", "provider error"])
def test_firecrawl_registry_read(monkeypatch, tmp_path, mode):
    monkeypatch.setenv("FIRECRAWL_API_KEY", "test-only")
    if mode == "no key":
        monkeypatch.delenv("FIRECRAWL_API_KEY")
    monkeypatch.setattr("regtracker.http.robots_allowed",
                        lambda session, url, agent=None: not (agent and mode == "denied"))
    url = "https://example.org/register"
    spec = {"url": url, "format": "html_table", "licence_type": "Finance"}
    source = NationalSource("EG", {"files": [spec]})
    shell = '<div id="root"></div><script src="app.js"></script>'
    raw = shell + ("Access denied" if mode == "challenge" else table("Alpha") if mode == "static" else "")
    get = Mock(return_value=raw.encode())
    if mode == "HTTP 403":
        get.side_effect = requests.HTTPError("403 Forbidden")
    monkeypatch.setattr(source, "_get", get)
    render = Mock()
    render.return_value.json.return_value = {"success": True, "data": {"rawHtml": table("Alpha"),
                                               "metadata": {"statusCode": 200, "url": url}}}
    if mode == "provider error":
        render.return_value.raise_for_status.side_effect = requests.HTTPError("402")
    monkeypatch.setattr(requests, "post", render)
    from regtracker.sources.base import SourceNotReady
    if mode in {"render", "static"}:
        assert [r.name for r in source.fetch(context(tmp_path))] == ["Alpha"]
    else:
        with pytest.raises(SourceNotReady):
            source.fetch(context(tmp_path))
    assert render.call_count == int(mode in {"render", "provider error"})
