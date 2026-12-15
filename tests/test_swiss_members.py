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
