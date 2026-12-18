"""Join a private, curated list at Sheet publication only. No contact data in snapshots."""
import base64
import datetime as dt
import gzip
import json
import logging
import os
from pathlib import Path
import re
import unicodedata

from .flags import Flagger

TITLE = "Affiliate decision-makers"
FIELDS = ["Contact status", "Decision-maker", "Role", "Personal LinkedIn", "Role source",
          "Affiliate evidence", "Evidence type", "Research date"]
PERSON = re.compile(r"https://(?:[a-z]{2,3}\.)?linkedin\.com/in/([a-z0-9%_.~-]+)/?", re.I)
COMPANY = re.compile(r"https://(?:[a-z]{2,3}\.)?linkedin\.com/company/[a-z0-9%_.~-]+/?", re.I)
FRESH_DAYS = 90


def key(text):
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text or "").casefold()))


def names(contact):
    return [contact["company"], *filter(None, contact.get("aliases", "").split("|"))]


def load_contacts():
    # The optional input is a base64-encoded gzipped JSON list, never a public data file.
    raw = os.environ.get("AFFILIATE_CONTACTS", "").strip()
    if not raw:
        return []
    try:
        contacts = json.loads(gzip.decompress(base64.b64decode(raw, validate=True)))
        firms, profiles = set(), set()
        for person in contacts:
            match = PERSON.fullmatch(person["profile"])
            if (not match or match[1].casefold() in profiles
                    or len(person["name"].strip().split()) < 2 or not person["role"].strip()
                    or not person["basis"].strip()
                    or not all(re.fullmatch(r"https://[^\s]+", person[f]) for f in ("role_source", "evidence"))
                    or dt.date.fromisoformat(person["date"]) > dt.date.today()):
                raise ValueError
            profiles.add(match[1].casefold())
            aliases = set(map(key, names(person)))
            if "" in aliases or aliases & firms:
                raise ValueError
            firms.update(aliases)
        return contacts
    except Exception:
        raise ValueError("Check private affiliate input for invalid or duplicate contacts") from None


def append_contacts(tabs, records, contacts):
    """Match only explicit names and aliases. Never copy private input to record dictionaries."""
    main = "Affiliates (all countries)"
    if main not in tabs:
        return
    index = {key(n): p["company"] for p in contacts for n in names(p)}
    flags, linked, company_links, markets = {}, {}, {}, {}
    flagger = Flagger(Path("data")) if contacts else None
    for p in contacts:
        for name in names(p):
            hit = flagger.flag(name)
            if hit:
                flags[p["company"]] = hit
                break

    for r in records:
        extra = r.get("extra") or {}
        org = key(r["name"])
        ids = {index[key(n)] for n in (r["name"], extra.get("brand"), extra.get("trading_name"))
               if key(n) in index}
        linked.setdefault(org, set()).update(ids)
        url = r.get("linkedin", "")
        if COMPANY.fullmatch(url or ""):
            company_links[org] = url
        if r.get("flag"):
            flags[org] = (r["flag"], r.get("flag_reason", ""))
    for org, ids in linked.items():
        if org in flags:
            for firm in ids:
                flags[firm] = flags[org]

    details = {}
    for p in contacts:
        firm = p["company"]
        age = (dt.date.today() - dt.date.fromisoformat(p["date"])).days
        status = ("Recheck role" if age > FRESH_DAYS else
                  "Publisher" if p["basis"] == "Affiliate business" else
                  "Referral disclosure" if p["basis"] == "Paid referrals" else "Review")
        details[firm] = [status, p["name"], p["role"], p["profile"], p["role_source"],
                         p["evidence"], p["basis"], p["date"]]
    for title, rows in tabs.items():
        if title != main and not title.endswith("(Affiliates)"):
            continue
        # Country tabs originally share a header object.
        rows[0] = rows[0] + ["Company LinkedIn", *FIELDS]
        for row in rows[1:]:
            org = key(row[2])
            ids = linked.get(org, set())
            firm = next(iter(ids)) if len(ids) == 1 else None
            hit = flags.get(firm) or flags.get(org)
            if hit:
                row[4:6] = hit
            if firm:
                markets.setdefault(firm, set()).add(row[0])
            fields = details.get(firm, ["Research needed"] + [""] * (len(FIELDS) - 1))
            if row[4]:
                fields = ["Withheld"] + [""] * (len(FIELDS) - 1)
            row.extend([company_links.get(org, ""), *fields])
    if not contacts:
        return
    rows = [["Firm name", "Tracker markets", "Brands / aliases", *FIELDS]]
    for p in sorted(contacts, key=lambda x: (details[x["company"]][0], key(x["company"]))):
        firm = p["company"]
        if firm not in flags:
            rows.append([firm, ", ".join(sorted(markets.get(firm, []))) or "Check jurisdiction",
                         p.get("aliases", "").replace("|", ", "), *details[firm]])
    tabs[TITLE] = rows
    logging.info("Affiliate decision-makers: %d unique profiles after exclusions, %d matched firms",
                 len(rows) - 1, len(set(markets) - set(flags)))
