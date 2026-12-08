"""Verified affiliate disclosures and curated iGaming service-provider evidence."""
from __future__ import annotations

import csv

from ..model import Record, norm_key
from .affiliate_search import (
    certified_kva, discover_affpapa_leads, discover_directory_leads, discover_portal_leads, publisher_host,
)
from .base import Context, Source
from .national import country_code


class AcceptanceAffiliatesSource(Source):
    name = "igm_acceptance_affiliates"
    label = "iGaming affiliate and B2B business evidence"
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
        policy = ctx.data_dir / str(cfg.get("file") or "manual/igaming_affiliates.csv")
        public = ctx.data_dir / str(cfg.get("business_file") or "manual/igaming_businesses.csv")
        records = self._read(public, policy_list=False) if public.exists() else {}
        for filename in cfg.get("affiliate_files", []):
            records.update(self._read(ctx.data_dir / filename, policy_list=False, affiliates_only=True))
        if cfg.get("pgcb_discovery") and "US" not in ctx.excluded_countries and (
            ctx.allowed_jurisdictions is None or "US" in ctx.allowed_jurisdictions
        ):
            from .affiliate_register import pgcb_affiliates
            for key, reported in pgcb_affiliates(ctx, self.name).items():
                existing = records.setdefault(key, reported)
                existing.licence_type = reported.licence_type
                existing.register_url = reported.register_url
        for key, decision in self._read(policy, policy_list=True).items():
            if key in records and decision.extra["igaming_category"] == records[key].extra["igaming_category"]:
                records[key].extra["acceptance_status"] = decision.extra["acceptance_status"]
            else:
                records[key] = decision
        if cfg.get("directory_discovery"):
            directories = discover_directory_leads(ctx)
            discover_portal_leads(ctx)
            if cfg.get("web_search", {}).get("publisher_checks_per_run"):
                discover_affpapa_leads(ctx)
            if "NL" not in ctx.excluded_countries and (
                    ctx.allowed_jurisdictions is None or "NL" in ctx.allowed_jurisdictions):
                published = {publisher_host(r.website) for r in records.values() if r.jurisdiction == "NL"}
                for key, row in certified_kva(ctx, directories.get("kva", []), self.name).items():
                    policy_key = f"{self.name}:{norm_key(row.name)}:NL"
                    if publisher_host(row.website) not in published and policy_key not in records:
                        records[key] = row
        if cfg.get("web_search"):
            from .affiliate_web import discover_web
            discover_web(ctx, cfg["web_search"])
            if cfg["web_search"].get("publisher_checks_per_run"):
                from .affiliate_publishers import verified_publishers
                records.update(verified_publishers(ctx, cfg["web_search"], records, self.name))
        ctx.log.info("%s: %d entries", self.label, len(records))
        return list(records.values())

    def _read(self, path, *, policy_list: bool, affiliates_only: bool = False) -> dict:
        records = {}
        with path.open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames or "Firm name" not in reader.fieldnames:
                raise ValueError(f"{path.name}: missing Firm name header")
            for number, row in enumerate(reader, start=2):
                if not any(str(value or "").strip() for value in row.values()):
                    continue
                name = self._value(row, "Firm name", "Name", "Company")
                jurisdiction = country_code(self._value(row, "Jurisdiction", "Country"))
                role = self._value(row, "Category") or ("Affiliate" if policy_list or affiliates_only else "")
                evidence = self._value(row, "Role evidence", "Affiliate evidence", "Evidence")
                evidence_url = self._value(row, "Role evidence link", "Evidence URL")
                compensation = self._value(row, "Compensation model")
                brand = self._value(row, "Trading name / channel")
                if (None in row or not norm_key(name) or not jurisdiction or not evidence
                        or role not in {"Affiliate", "Service Provider"}
                        or (affiliates_only and (role != "Affiliate" or not compensation))
                        or (not policy_list and not evidence_url.startswith("https://"))):
                    raise ValueError(f"{path.name}:{number}: invalid name, jurisdiction, category or role evidence")
                key = f"{self.name}:{norm_key(name)}:{jurisdiction}"
                if key in records:
                    raise ValueError(f"{path.name}:{number}: duplicate firm and jurisdiction")
                records[key] = Record(
                    key=key, source=self.name, jurisdiction=jurisdiction, regulator="", name=name,
                    licence_type="No gambling licence recorded", active=True,
                    status_detail="Business activity documented",
                    website=self._value(row, "Website", "URL"),
                    extra={"vertical": "Affiliates" if role == "Affiliate" else "iGaming",
                           "igaming_category": role, "compensation": compensation,
                           "brand": brand, "trading_name": brand,
                           "jurisdiction_basis": self._value(row, "Jurisdiction basis"),
                           "acceptance_status": self._value(row, "Customer acceptance status",
                                                            "Acceptance status", "Policy status") if policy_list else "",
                           "role_evidence": evidence, "role_evidence_link": evidence_url,
                           "igaming_register_key": self._value(row, "Register record key"),
                           "igaming_evidence_only": True},
                )
        return records


def apply_business_roles(records: list[dict]) -> list[dict]:
    """Route verified affiliates separately and keep matched register permissions visible."""
    register = [r for r in records if r.get("source") != AcceptanceAffiliatesSource.name]
    by_key = {}
    by_name = {}
    for row in register:
        if (row.get("extra") or {}).get("vertical") == "iGaming":
            by_key[row.get("key")] = row
            by_name.setdefault((row["jurisdiction"], norm_key(row["name"])), []).append(row)
    for evidence in records:
        if evidence.get("source") != AcceptanceAffiliatesSource.name:
            continue
        extra = evidence.get("extra") or {}
        identity = (evidence["jurisdiction"], norm_key(evidence["name"]))
        key = extra.get("igaming_register_key")
        matches = ([by_key[key]] if key in by_key else []) if key else by_name.get(identity, [])
        matches = [row for row in matches if (row["jurisdiction"], norm_key(row["name"])) == identity]
        if extra.get("igaming_category") == "Affiliate":
            evidence = {**evidence, "extra": {**extra, "vertical": "Affiliates"}}
            if matches:
                permissions = sorted({r["licence_type"] for r in matches if r.get("licence_type")})
                if permissions:
                    evidence["licence_type"] = " + ".join(permissions)
                evidence["register_url"] = next((r["register_url"] for r in matches if r.get("register_url")), "")
            register.append(evidence)
            continue
        if not matches:
            if not key:
                register.append(evidence)
            continue
        for row in matches:
            for field in ("igaming_category", "acceptance_status", "role_evidence", "role_evidence_link"):
                value = extra.get(field)
                if value:
                    row.setdefault("extra", {})[field] = value
            if not row.get("website"):
                row["website"] = evidence.get("website", "")
    return register
