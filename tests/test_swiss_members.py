from unittest.mock import Mock

from regtracker.model import segments_of
from regtracker.sources import swiss_sro


def test_capped_result_is_not_a_negative_membership(monkeypatch):
    ctx = Mock()
    ctx.session.post.return_value.json.return_value = {"Searchstring": "Trust", "Items": [], "Count": 92}
    monkeypatch.setattr("time.sleep", lambda _: None)
    assert swiss_sro.finma_results(ctx, "Trust") == ([], True)


def test_digital_business_activity_is_specific_to_the_legal_entity():
    def row(name):
        return {"source": "ch_sro", "jurisdiction": "CH", "regulator": "VQF", "name": name}
    digital, conventional, unknown = map(row, ["Relai AG", "Montezy GmbH", "Relai Holding AG"])
    swiss_sro.apply([digital, conventional, unknown], {})
    assert segments_of(digital) == ("Digital Assets",)
    assert digital["ch_sro"] == "VQF" and "https://" in digital["services"]
    assert segments_of(conventional) == segments_of(unknown) == ("FI",)


def test_ombudsman_directory_filters_by_address_and_legal_form():
    def entry(name, address):
        return (f'<span class="wpg-tooltip-term-title">{name}</span></h3>'
                f'<div class="wpg-tooltip-content"><p>{address}</p></div>')
    page = (entry("A &amp; B AG", "CH-6300 Zug") + entry("Example Ltd", "London")
            + entry("Sample Person", "CH-8000 Zürich"))
    assert swiss_sro.ofd_names(page.encode()) == ["A & B AG"]


def test_vqf_directory_requires_the_same_legal_entity_and_resumes(tmp_path, monkeypatch):
    ctx = Mock(data_dir=tmp_path, today="2026-12-15")
    monkeypatch.setattr(swiss_sro, "robots_allowed", lambda *args: True)
    monkeypatch.setattr(swiss_sro, "ifz_names", lambda content: ["Alpha Finance AG", "Other AG"])
    monkeypatch.setattr(swiss_sro, "ofd_names", lambda content: ["Alpha Finance AG"])
    monkeypatch.setattr(swiss_sro, "geneva_names", lambda ctx: [])
    lookup = Mock(return_value=([{"name": "Alpha Finance Holding AG", "sro": "VQF"},
                                 {"name": "Alpha Finance AG", "sro": "PolyReg"}], False))
    monkeypatch.setattr(swiss_sro, "finma_results", lookup)
    cache = {}
    swiss_sro.discover_vqf(ctx, cache, "2026-10-15", 1)
    lookup.assert_called_once_with(ctx, "Alpha Finance")
    assert not cache
    lookup.return_value = ([{"name": "Other AG", "sro": "VQF", "city": "Zug"}], False)
    swiss_sro.discover_vqf(ctx, cache, "2026-10-15", 1)
    assert cache["otherag"]["matched_name"] == "Other AG"
    assert lookup.call_count == 2


def test_directory_publishes_finma_legal_name_when_a_suffix_differs(tmp_path, monkeypatch):
    ctx = Mock(data_dir=tmp_path, today="2026-12-15")
    monkeypatch.setattr(swiss_sro, "robots_allowed", lambda *args: True)
    monkeypatch.setattr(swiss_sro, "ifz_names", lambda _: [])
    monkeypatch.setattr(swiss_sro, "ofd_names", lambda _: ["Sample Finance Ltd."])
    monkeypatch.setattr(swiss_sro, "geneva_names", lambda _: [])
    rows = [{"name": "Sample Finance AG", "sro": "VQF", "city": "Zug"},
            {"name": "Sample Finance Holding AG", "sro": "VQF", "city": "Zug"}]
    monkeypatch.setattr(swiss_sro, "finma_results", lambda *args: (rows, False))
    cache = {}
    swiss_sro.discover_vqf(ctx, cache, "2026-10-15", None)
    assert list(cache) == ["samplefinanceag"]
    assert cache["samplefinanceag"]["name"] == "Sample Finance AG"


def test_geneva_reads_each_page_and_prioritises_intermediaries(monkeypatch):
    ctx = Mock()
    monkeypatch.setattr(swiss_sro, "robots_allowed", lambda *args: True)
    def response(name, code, oid, more):
        resp = Mock()
        resp.json.return_value = {"features": [{"attributes": {
            "RAISON_SOCIALE": name, "CODE_NOGA": code, "OBJECTID": oid}}], "exceededTransferLimit": more}
        return resp
    ctx.session.get.side_effect = [response("One SA", "649901", 5, True),
                                   response("Two SA", "641912", 7, False)]
    assert swiss_sro.geneva_names(ctx) == ["Two SA", "One SA"]
    assert [c.kwargs["params"]["resultOffset"] for c in ctx.session.get.call_args_list] == [0, 1]


def test_registered_activity_distinguishes_crypto_services_from_software():
    assert swiss_sro.digital_purpose("Kauf und Verkauf von Kryptowährungen für Dritte.")
    assert swiss_sro.digital_purpose("Courtage en actifs numériques pour le compte de tiers.")
    assert not swiss_sro.digital_purpose("Software für den Handel mit Kryptowährungen.")
    assert not swiss_sro.digital_purpose("Entwicklung der Blockchain. Handel mit Edelmetallen.")
    row = {"name": "Example AG", "source": "ch_sro", "jurisdiction": "CH", "regulator": "VQF"}
    swiss_sro.apply([row], {"exampleag": {"name": row["name"], "matched_name": row["name"], "sro": "VQF",
                                          "registered_digital_service": True,
                                          "purpose_url": "https://register.ld.admin.ch/zefix/company/1234"}})
    assert segments_of(row) == ("Digital Assets",)
    assert "registered business purpose" in row["services"]
