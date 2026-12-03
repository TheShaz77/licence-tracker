"""Australia: AUSTRAC's public Virtual Asset Service Provider Register.

AUSTRAC's public search returns a maximum of 200 results for a query, while
the register is larger than that. The register permits its normal UI sorting
fields and ascending/descending order. Taking the available pages at each
ordering produces a broad de-duplicated set without bypassing the public interface.
"""
from __future__ import annotations

import time

from ..model import Record
from .base import Context, Source, SourceNotReady

BASE = "https://online.apps.austrac.gov.au/vaspr/remitters/"
REGISTER = "https://online.apps.austrac.gov.au/vaspr/"
ORDER_FIELDS = ("legalName", "address", "acn", "abn", "tradingNames")
HEADERS = {
    "Accept": "application/json, text/plain, text/csv, */*",
    "User-Agent": "licence-tracker/1.0 (public-register monitor)",
}


class _AUSTRACRegisterSource(Source):
    """Shared reader for AUSTRAC's VASP and Remittance Sector Registers."""

    vaspr_search = True
    licence_type = ""
    status_label = "Registered"

    def fetch(self, ctx: Context) -> list:
        cfg = ctx.source_config(self.name)
        fields = tuple(cfg.get("order_fields") or ORDER_FIELDS)
        per_page = 20  # AUSTRAC's public endpoint rejects larger pages.
        max_pages = int(cfg.get("max_pages", 10))
        rows, failures = {}, []
        # %5F is the register's accepted three-character wildcard search. It
        # is how the public UI can retrieve the complete searchable register.
        for field in fields:
            for direction in (1, -1):
                for page in range(max_pages):
                    url = (f"{BASE}?searchTerm=%5F%5F%5F&page={page}&orderBy={field}"
                           f"&pageSize={per_page}&direction={direction}&vasprSearch={str(self.vaspr_search).lower()}")
                    try:
                        response = ctx.session.get(url, headers=HEADERS, timeout=(15, 60))
                        response.raise_for_status()
                        data = ((response.json().get("content") or {}).get("data") or [])
                    except Exception as exc:
                        failures.append(f"{field}/{direction}/p{page}: {exc}")
                        break
                    if not data:
                        break
                    for item in data:
                        ident = str(item.get("id") or "").strip()
                        name = str(item.get("legalName") or "").strip()
                        if ident and name:
                            rows[ident] = item
                    if len(data) < per_page:
                        break
                    time.sleep(0.25)
        if not rows:
            raise SourceNotReady(f"{self.label} returned no entries")
        if failures:
            ctx.source_warnings.append(f"{self.label}: " + "; ".join(failures[:3]))
        records = []
        for ident, item in rows.items():
            name = str(item.get("legalName") or "").strip()
            trading = "; ".join(str(v).strip() for v in (item.get("tradingNames") or []) if str(v).strip())
            address = str(item.get("address") or "").strip()
            acn = str(item.get("acn") or "").strip()
            abn = str(item.get("abn") or "").strip()
            conditions = item.get("conditions")
            records.append(Record(
                key=f"{self.name}:{ident}", source=self.name, jurisdiction="AU", regulator="AUSTRAC",
                name=name, licence_type=self.licence_type, active=True,
                status_detail="Registration conditions apply" if conditions else self.status_label,
                reference=acn or abn or ident, register_url=REGISTER,
                extra={"address": address, "trading_name": trading, f"{self.name}_id": ident},
            ))
        ctx.log.info("%s: %d unique providers from %d search orderings", self.label, len(records), len(fields) * 2)
        return records


class AUSTRACVASPSource(_AUSTRACRegisterSource):
    name = "au_vasp"
    label = "Australia AUSTRAC virtual asset service providers"
    fingerprint = "au-vap-register-v1"
    licence_type = "Virtual asset service provider registration (AUSTRAC)"


class AUSTRACRemittanceSource(_AUSTRACRegisterSource):
    name = "au_remittance"
    label = "Australia AUSTRAC remittance service providers"
    fingerprint = "au-remittance-sector-register-v1"
    vaspr_search = False
    licence_type = "Remittance service provider registration (AUSTRAC)"
