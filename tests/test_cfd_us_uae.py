import io
from datetime import date

import pytest
from openpyxl import Workbook

from regtracker.sheets import build_tabs
from regtracker.sources.cfd_us_uae import CMA, UAEOnshoreCFDSource, UAEProfileCFDSource, USRetailForexSource


def test_us_workbook_keeps_rfeds_and_only_fcms_with_reported_retail_forex():
    workbook = Workbook()
    table = workbook.active
    table.append(["No.", "Futures Commission Merchant / Retail Foreign Exchange Dealer", "Registered As ",
                  "DSRO", "As of\nDate", "Total Amount of Retail Forex Obligation"])
    month_end = date(2026, 9, 30)
    table.append([1, "Example Forex Inc", "FCM RFED", "NFA", month_end, 0])
    table.append([2, "Example Broker LLC", "FCM BD", "CME", month_end, 500])
    table.append([3, "Futures Only LLC", "FCM", "NFA", month_end, 0])
    table.append([None, "Totals", None, None, None, 500])
    buf = io.BytesIO()
    workbook.save(buf)
    rows = USRetailForexSource().parse(buf.getvalue(), "https://www.cftc.gov/report.xlsx")
    assert [row.name for row in rows] == ["Example Forex Inc", "Example Broker LLC"]
    assert rows[0].licence_type.startswith("Retail Foreign Exchange Dealer")
    assert rows[1].licence_type.startswith("Futures Commission Merchant")
    assert all("CFD" not in row.licence_type and row.status_date == "2026-09-30" for row in rows)
    assert len(build_tabs([row.to_dict() for row in rows], [], {})["United States (CFD)"]) == 3


def test_uae_cma_filter_record_uses_business_reference_and_status():
    source = UAEOnshoreCFDSource()
    row = source._record("Example UAE Broker", "Example UAE Broker\nStatus\nActive\nView Details",
                         "/en/open-data/licensed-companies?q=CP-0001234")
    assert row.active and row.reference == "CP-0001234"
    assert row.register_url == CMA + "?q=CP-0001234"
    assert len(build_tabs([row.to_dict()], [], {})["United Arab Emirates (CFD)"]) == 2


def test_dfsa_keeps_arranger_separate_from_dealer():
    source = UAEProfileCFDSource("DFSA")
    firm = (
        '<div id="firms">'
        '<p class="small grey">Name</p><p>Dubai Broker Ltd</p>'
        '<p class="small grey">DFSA Reference Number:</p><p>F012345</p>'
        '<p class="small grey">Date of Licence</p><p>12-Mar-2025</p>'
        '<p>Carrying on authorised Financial Services with or for Retail Clients</p>'
        '<p>Arranging Deals in Investments</p><div id="individuals">'
    )
    profile = {"reference": "F012345", "url": "https://www.dfsa.ae/firm",
               "activity": "Arranging Deals in Investments", "product": "https://example.test/disclosure"}
    record = source.parse(firm, profile)
    assert record.active and record.extra["business_type"] == "CFD arranger"
    assert record.licence_type == "Arranging Deals in Investments – retail clients"
    withdrawn_firm = firm.replace('<div id="individuals">',
                                  '<p class="small grey">Date of Withdrawal</p><p>1-Dec-2026</p>')
    assert not source.parse(withdrawn_firm, profile).active
    with pytest.raises(ValueError, match="recorded activity"):
        source.parse(firm, {**profile, "activity": "Dealing in Investments as Principal"})


def test_fsra_requires_current_cfd_dealing_activity():
    source = UAEProfileCFDSource("FSRA")

    def cells(*values):
        return "<adgm-table-row>" + "".join(f"<adgm-table-cell>{v}</adgm-table-cell>" for v in values) + "</adgm-table-row>"

    heading = cells("FSP Number", "123456") + cells("Status", "Active")
    arranging = cells("Arranging Deals in Investments", "Contracts for differences etc.", "1 Dec 2026", "")
    dealing = cells("Dealing in Investments as Principal (Matched)", "Contracts for differences etc.", "1 Dec 2026", "")
    profile = {"reference": "123456", "name": "Abu Dhabi Broker Ltd", "url": "https://www.adgm.com/firm"}
    assert source.parse(heading + arranging + dealing, profile).licence_type == (
        "CFDs – Dealing in Investments as Principal (Matched)"
    )
    with pytest.raises(ValueError, match="No current CFD dealing"):
        source.parse(heading + arranging + dealing.replace("></adgm-table-cell>", ">2 Dec 2026</adgm-table-cell>"), profile)

    conditions = ('<div class="conditionsContainer"><ul>'
                  '<li>Dealing in Investments as Principal is limited to acting only as a Matched Principal</li>'
                  '<li>Permission concerning OTC Derivatives being offered to Retail Clients</li></ul></div>')
    assert source.parse(heading + conditions, profile).licence_type == (
        "OTC derivatives for retail clients – matched principal (FSRA FSP conditions)"
    )
    with pytest.raises(ValueError, match="No current CFD dealing"):
        source.parse(heading + conditions.replace("as Principal", "as Agent"), profile)
    with pytest.raises(ValueError, match="No current CFD dealing"):
        source.parse(heading + arranging + conditions, profile)
