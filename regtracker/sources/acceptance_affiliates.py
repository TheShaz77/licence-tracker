"""Manual iGaming affiliate list maintained under the customer-acceptance policy.

This is intentionally separate from regulator registers.  A row means the
firm has been assessed as an affiliate that refers players to operators for
commission; it must not be presented as evidence of a gambling licence.
"""
from __future__ import annotations

import csv

from ..model import Record, norm_key
from .base import Context, Source
from .national import country_code


class AcceptanceAffiliatesSource(Source):
    name = "igm_acceptance_affiliates"
    label = "iGaming customer-acceptance affiliates (manual list)"
    removal_is_event = False
    suppress_change_alerts = True
    fingerprint = "igaming-acceptance-affiliates-v1"

    @staticmethod
    def _value(row: dict, *names: str) -> str:
        values = {norm_key(k): str(v or "").strip() for k, v in row.items()}
        for name in names:
            value = values.get(norm_key(name), "")
            if value:
                return value
        return ""

    def fetch(self, ctx: Context) -> list:
        cfg = ctx.source_config(self.name)
        path = ctx.data_dir / str(cfg.get("file") or "manual/igaming_affiliates.csv")
        if not path.exists():
            raise RuntimeError(f"Customer-acceptance affiliate list is missing: data/{path.relative_to(ctx.data_dir)}")

        records, rejected = [], []
        with path.open(newline="", encoding="utf-8-sig") as fh:
            for number, row in enumerate(csv.DictReader(fh), start=2):
                name = self._value(row, "Firm name", "Name", "Company")
                jurisdiction = country_code(self._value(row, "Jurisdiction", "Country"))
                if not name and not jurisdiction:
                    continue  # empty line
                if not name or not jurisdiction:
                    rejected.append(f"line {number}: needs Firm name and Jurisdiction")
                    continue
                evidence = self._value(row, "Affiliate evidence", "Evidence")
                if not evidence:
                    rejected.append(f"line {number}: needs Affiliate evidence")
                    continue
                policy_status = self._value(row, "Customer acceptance status", "Acceptance status", "Policy status")
                reference = self._value(row, "Reference", "Policy reference") or f"CAP-AFF-{norm_key(name)[:48]}"
                notes = self._value(row, "Notes")
                records.append(Record(
                    key=f"{self.name}:{norm_key(name)}:{jurisdiction}", source=self.name,
                    jurisdiction=jurisdiction, regulator="Customer acceptance policy (manual)", name=name,
                    licence_type="Affiliate referral business — no gambling licence recorded (customer acceptance policy)",
                    active=True,
                    status_detail="Customer acceptance policy" + (f": {policy_status}" if policy_status else ""),
                    reference=reference, website=self._value(row, "Website", "URL"),
                    extra={"vertical": "iGaming", "igaming_category": "Affiliate",
                           "acceptance_status": policy_status or "Listed in customer acceptance policy",
                           "affiliate_evidence": evidence, "notes": notes},
                ))
        if rejected:
            ctx.source_warnings.append(f"{self.label}: skipped " + "; ".join(rejected[:5]))
        ctx.log.info("%s: %d policy affiliates", self.label, len(records))
        return records
