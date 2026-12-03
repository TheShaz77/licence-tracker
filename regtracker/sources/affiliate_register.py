"""Discover affiliate businesses from the Pennsylvania gaming vendor report."""
from __future__ import annotations

import io
import json
import re

from ..http import robots_allowed
from ..model import Record, norm_key
from ..store import load_snapshot

PGCB_REPORT = ("https://pgcb.pa.gov/files/licensure/Reports/"
               "Certified_Registered_Gaming_Service_Providers_Authorized_To_Work.pdf")
_REFERRAL = re.compile(r"\b(?:affiliate|referral|lead generation)\b", re.I)
_COMPENSATION = re.compile(r"\b(?:CPA|cost per acquisition|revenue[ -]shar(?:e|ing)|commissions?)\b", re.I)
_TOOL = re.compile(r"\b(?:affiliate (?:marketing )?(?:software|tools?)|tracking platform)\b", re.I)
_US_ADDRESS = re.compile(r"\b(?:AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|"
                         r"MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|"
                         r"WA|WV|WI|WY)\s+\d{5}(?:-\d{4})?\b")


def report_rows(pdf: bytes):
    """Group wrapped text by the report's name, credential and description columns."""
    import pdfplumber

    with pdfplumber.open(io.BytesIO(pdf)) as book:
        for page_number, page in enumerate(book.pages, 1):
            words = page.extract_words()
            header = next((w for w in words if w["text"] == "Description"), None)
            if header is None:
                continue
            headings = {w["text"]: w["x0"] for w in words if abs(w["top"] - header["top"]) < 2}
            if not {"Business", "City,", "Phone", "License", "Status", "Description"} <= headings.keys():
                continue
            start = headings["License"]
            end = headings["Status"]
            starts = [w for w in words if start - 2 <= w["x0"] < end - 2 and w["top"] > header["top"]
                      and w["text"] in {"Registered", "Certified"}]
            for i, marker in enumerate(starts):
                ceiling = starts[i + 1]["top"] - 2 if i + 1 < len(starts) else page.height - 44
                row = [w for w in words if marker["top"] - 2 <= w["top"] < ceiling]
                name = " ".join(w["text"] for w in row if headings["Business"] - 2 <= w["x0"] < headings["City,"] - 2)
                address = " ".join(w["text"] for w in row if headings["City,"] - 2 <= w["x0"] < headings["Phone"] - 2)
                description = " ".join(w["text"] for w in row if w["x0"] >= headings["Description"] - 2)
                if name and description:
                    yield name, description, marker["text"], page_number, bool(_US_ADDRESS.search(address))


def pgcb_affiliates(ctx, source: str) -> dict[str, Record]:
    """Publish paid-referral matches and save weaker matches for evidence review."""
    try:
        if not robots_allowed(ctx.session, PGCB_REPORT):
            raise RuntimeError("report disallowed by robots.txt")
        response = ctx.session.get(PGCB_REPORT, timeout=(15, 45))
        response.raise_for_status()
        rows = list(report_rows(response.content))
        if not rows:
            raise RuntimeError("vendor table could not be identified")
    except Exception as exc:
        ctx.source_warnings.append(f"Pennsylvania affiliate discovery unavailable: {exc}")
        return {key: Record(**{k: v for k, v in row.items() if k in Record.__dataclass_fields__})
                for key, row in load_snapshot(ctx.data_dir, source).items()
                if (row.get("extra") or {}).get("affiliate_feed") == "pgcb"}

    records, candidates = {}, {}
    for title, description, credential, page, us_address in rows:
        if not _REFERRAL.search(description) or _TOOL.search(description):
            continue
        name, _, brand = title.partition(" DBA:")
        name = name.rstrip(" ,")
        ident = norm_key(name)
        if not ident:
            continue
        link = f"{PGCB_REPORT}#page={page}"
        model = _COMPENSATION.search(description)
        if not model or not us_address:
            candidates.setdefault(ident, {"name": name, "reported_activity": description, "source": link})
            continue
        key = f"{source}:{ident}:US"
        records[key] = Record(
            key=key, source=source, name=name, jurisdiction="US", regulator="Pennsylvania Gaming Control Board",
            licence_type=f"Pennsylvania gaming service provider ({credential.lower()})",
            active=True, register_url=link, status_detail="Listed in the Pennsylvania published vendor report",
            extra={"vertical": "Affiliates", "igaming_category": "Affiliate", "affiliate_feed": "pgcb",
                   "jurisdiction_basis": "Published business address",
                   "brand": brand.strip(), "trading_name": brand.strip(), "compensation": model.group(),
                   "role_evidence": description, "role_evidence_link": link},
        )
    queue = ctx.data_dir / "debug" / "pa_affiliate_candidates.json"
    queue.parent.mkdir(parents=True, exist_ok=True)
    queue.write_text(json.dumps([row for key, row in candidates.items() if f"{source}:{key}:US" not in records],
                                ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ctx.log.info("Pennsylvania affiliate evidence: %d paid-referral matches, %d potential entries for review",
                 len(records), sum(f"{source}:{key}:US" not in records for key in candidates))
    return records
