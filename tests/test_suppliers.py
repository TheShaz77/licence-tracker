from types import SimpleNamespace

import pytest

from regtracker import suppliers as s


class Flags:
    def flag(self, name):
        return {"Block": ("DO NOT TOUCH", "parent"), "Alpha": ("COMPETITOR", "competitor")}.get(name)


def table(*rows):
    source = s.private_rows([s.INPUT, *rows])
    return s.build(source, Flags(), {"JP", "RU"}, {"GB", "MT", "JP", "RU"})


def test_separate_categories_and_dnt():
    row = ["Alpha", "United Kingdom", "Games Software", "Poker", "https://alpha.example", "Block"]
    tabs = table(row, row, ["ALPHA", "GB", "Platform Providers|Affiliate Marketing", "", "alpha.example"])
    assert len(tabs[s.MASTER]) == 2
    for cat in ("Games Software", "Platform Providers", "Affiliate Marketing"):
        assert len(tabs[s.PREFIX + cat]) == 2
        assert tabs[s.PREFIX + cat][1][4:6] == ["DO NOT TOUCH", "parent"]
    assert tabs[s.PREFIX+"Platform Providers"][1][3] == ""
    assert "Affiliates (all countries)" not in tabs


def test_country_and_category_checks():
    tabs = table(["A", "Japan", "Advertising"], ["B", "RU", "Portals"], ["C", "DE", "Marketing"],
                 ["D", "GB", "unrecognised", "", "example.com"], ["E", "", "Security & Fraud"],
                 ["F", "MT", "MIS, IT and Communications", "", "example.org"])
    assert tabs[s.INDEX][3][1] == 3
    assert {r[1] for r in tabs[s.REVIEW][1:]} == {"D", "E"}
    assert [r[1] for r in tabs[s.MASTER][1:]] == ["F"]


def test_private_source_and_repeat_runs(tmp_path):
    ctx = SimpleNamespace(data_dir=tmp_path, excluded_countries=set(), allowed_jurisdictions={"GB"})
    values = [["Supplier", "Country code", "Categories", "Website"], ["Private Ltd", "UK", "Marketing", "x.example"]]
    sh = SimpleNamespace(values_get=lambda title: {"values": values})
    tabs = s.supplier_tabs(sh, {s.INPUT_TAB: 1, s.PREFIX+"Advertising": 2}, ctx,
                           {"Test": {"uk|regulator|private ltd": {"backgroundColor": {"red": 1}}}})
    assert s.INPUT_TAB not in tabs
    assert tabs[s.PREFIX+"Marketing"][1][4] == "DO NOT TOUCH"
    assert tabs[s.PREFIX+"Advertising"] == [s.HEADER]
    assert all(s.private_tab(title) for title in tabs)
    assert s.supplier_tabs(None, {}, ctx, {})[s.INPUT_TAB] == [s.INPUT]


def test_reject_broken_export():
    with pytest.raises(ValueError):
        s.private_rows([["Company", "Category"]])
    with pytest.raises(ValueError):
        s.private_rows([s.INPUT, ["", "GB", "Games Software"]])


def test_all_configured_prohibitions():
    import yaml
    from pathlib import Path
    blocked = set(yaml.safe_load(Path("config.yaml").read_text())["excluded_countries"])
    rows = s.private_rows([s.INPUT] + [[code, code, "Portals"] for code in sorted(blocked)])
    tabs = s.build(rows, Flags(), blocked, None)
    assert len(tabs[s.MASTER]) == len(tabs[s.REVIEW]) == 1
    assert tabs[s.INDEX][3][1] == len(blocked)
    assert not any(table(["A", label, "Marketing"])[s.REVIEW][1:] for label in ["Russia", "Japan"])


def test_targeted_publish_never_rewrites_tracker_or_input(tmp_path):
    from regtracker import sheets
    import logging

    class Sheet:
        def __init__(self):
            self.saved = {s.INPUT_TAB: [s.INPUT, ["Example Inc", "GB", "Marketing", "", "example.org"]]}
            self.written = set()

        def worksheets(self):
            return [SimpleNamespace(title=t, id=i, row_count=300, col_count=10)
                    for i, t in enumerate(["FI (all countries)", "Malta (iGaming)", s.INPUT_TAB])]

        def fetch_sheet_metadata(self, params):
            return {"sheets": []}

        def values_get(self, title):
            return {"values": [r for r in self.saved[title.split("'")[1]] if any(r)]}

        def batch_update(self, body):
            replies = []
            for i, req in enumerate(body["requests"]):
                assert "deleteSheet" not in req
                if "updateSheetProperties" in req:
                    props = req["updateSheetProperties"]["properties"]
                    assert props["sheetId"] >= 10 and "index" not in props
                replies.append({"addSheet": {"properties": {"sheetId": 10+i}}})
            return {"replies": replies}

        def values_batch_update(self, body):
            for write in body["data"]:
                title = write["range"].split("'")[1]
                assert title != s.INPUT_TAB and s.private_tab(title)
                self.saved[title] = write["values"]
                self.written.add(title)

    sh = Sheet()
    ctx = SimpleNamespace(data_dir=tmp_path, excluded_countries=set(), allowed_jurisdictions={"GB"})
    sheets.publish([], [], {}, logging.getLogger("test"), sh=sh, supplier_context=ctx, suppliers_only=True)
    assert sh.saved[s.MASTER][1][1] == "Example Inc"
    assert s.PREFIX+"Marketing" in sh.written
