"""Category views of supplier leads; never generate licences, alerts or affiliate decisions.

Supplier import is an optional, private worksheet. Paste an authorised export with
the columns in INPUT, one supplier/category per row. Separate multiple categories
and aliases with | or ;. Country is an ISO-2 code or country name. Source is a URL.
Blank countries and unrecognised classifications are held for review. The initial
sample is company research, not a complete directory export.
"""
from collections import defaultdict
import csv
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit

from .countries import COUNTRY_NAMES
from .flags import DNC, Flagger

INPUT_TAB = "Supplier import"
INDEX = "Supplier categories"
MASTER = "iGaming suppliers"
REVIEW = "Supplier review"
INPUT = ["Company", "Country", "Category", "Subcategory", "Website", "Aliases", "Source"]
HEADER = ["Country", "Firm name", "Category", "Subcategory", "Do not touch / competitor",
          "Flag reason", "Website", "Other names", "Evidence", "Origin", "Review"]
CATEGORIES = (
    "Advertising", "Affiliate Marketing", "Associations", "Business Administration",
    "Finance and Accounting", "Games Software", "Legal Services", "Marketing",
    "MIS, IT and Communications", "Miscellaneous", "Payment Solutions", "Platform Providers",
    "Portals", "Publications", "Security and Fraud", "Trade Shows and Conferences",
    "Turnkey Solution Providers",
)
PREFIX = "Suppliers - "


def key(value):
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", value).casefold().replace("&", " and ")))


def split(value):
    return [s.strip() for s in re.split(r"[;|\n]", value) if s.strip()]


def private_rows(values):
    if not values:
        return []
    headers = {key(v): i for i, v in enumerate(values[0])}
    aliases = {"Company": ("Supplier", "Company name", "Supplier name", "Firm name"),
               "Category": ("Categories", "Product category"), "Country": ("Jurisdiction", "Country code"),
               "Source": ("Profile URL", "Directory URL"), "Aliases": ("Trading name",)}
    cols = {name: next((headers[key(v)] for v in (name, *aliases.get(name, ())) if key(v) in headers), None)
            for name in INPUT}
    if any(cols[h] is None for h in INPUT[:3]):
        raise ValueError("Supplier import requires Company, Country and Category columns")
    result = []
    for i, row in enumerate(values[1:], 2):
        if not any(str(s).strip() for s in row):
            continue
        item = {name: str(row[j]).strip() if j is not None and j < len(row) else "" for name, j in cols.items()}
        if not key(item["Company"]):
            raise ValueError(f"Supplier import row {i} needs a company name")
        result.append({**item, "Origin": "Supplier import"})
    return result


# The core country table omits some jurisdictions that are prohibited.
COUNTRIES = {key(v): k for k, v in COUNTRY_NAMES.items()}
COUNTRIES.update({
    "uk": "GB", "usa": "US", "united states of america": "US",
    "afghanistan": "AF", "belarus": "BY", "cuba": "CU", "russia": "RU", "russian federation": "RU",
    "north korea": "KP", "democratic republic of the congo": "CD", "democratic republic of congo": "CD",
    "democratic people s republic of congo": "CD", "myanmar": "MM", "burma": "MM", "iran": "IR",
    "palestine": "PS", "syria": "SY", "venezuela": "VE", "morrocco": "MA",
})


def country(value):
    return COUNTRIES.get(key(value), value.upper() if value.upper() in COUNTRY_NAMES else "")


def private_tab(title):
    return title in (INPUT_TAB, INDEX, MASTER, REVIEW) or title.startswith(PREFIX)


def build(rows, flagger, excluded, allowed, manual=()):
    categories = {key(c): c for c in CATEGORIES}
    categories.update({"game software": "Games Software", "payments": "Payment Solutions"})
    groups = defaultdict(list)
    blocked = set()
    for row in rows:
        code = country(row["Country"])
        if row["Country"].upper() in excluded or code in excluded or (code and allowed is not None and code not in allowed):
            blocked.add((code, key(row["Company"])))
            continue
        groups[code or key(row["Country"]), key(row["Company"])].append(row)
    by_cat = defaultdict(list)
    master, review = [HEADER], [HEADER]
    for (code, _), items in sorted(groups.items()):
        company = items[0]["Company"]
        names = {s for r in items for s in [r["Company"], *split(r["Aliases"])]}
        def joined(field):
            return " | ".join(sorted({r[field] for r in items if r[field]}))
        sites = {r["Website"] for r in items if r["Website"]}
        try:
            hosts = {urlsplit(s if "://" in s else "//" + s).hostname for s in sites}
        except ValueError:
            hosts = {None}
        probes = names | {h.removeprefix("www.") for h in hosts if h}
        hits = [hit for name in sorted(probes) if (hit := flagger.flag(name))]
        if any(key(n) in manual for n in names):
            hits.insert(0, (DNC, "Manually marked in tracker"))
        flag, reason = next((h for h in hits if h[0] == DNC), hits[0] if hits else ("", ""))
        details = defaultdict(set)
        unknown = set()
        for r in items:
            for label in split(r["Category"]) or ["Missing category"]:
                category = categories.get(key(label))
                if not category:
                    unknown.add(label)
                else:
                    details[category].update(split(r["Subcategory"]))
        notes = []
        if code not in COUNTRY_NAMES:
            notes.append("Check country")
        if unknown:
            notes.append("Check category: " + ", ".join(sorted(unknown)))
        if not sites and not joined("Source"):
            notes.append("Missing evidence")
        if None in hosts:
            notes.append("Check website")
        if len({h.removeprefix("www.") for h in hosts if h}) > 1:
            notes.append("Check conflicting websites")
        row = [COUNTRY_NAMES.get(code, joined("Country")), company, " | ".join(sorted(details)),
               joined("Subcategory"), flag, reason, joined("Website"), " | ".join(sorted(names - {company})),
               joined("Source"), joined("Origin"), " / ".join(notes)]
        if notes:
            review.append(row)
            continue
        master.append(row)
        for cat, subs in details.items():
            by_cat[cat].append(row[:2] + [cat, " | ".join(sorted(subs))] + row[4:])
    index = [["Category or view", "Companies", "Flagged", "Coverage"]]
    tabs = {INDEX: index, MASTER: master, REVIEW: review}
    def count(title, data, note):
        index.append([title, len(data), sum(bool(r[4]) for r in data), note])
    count(MASTER, master[1:], "Distinct company names per country. Supplier activity does not establish a licence.")
    count(REVIEW, review[1:], "Do not contact until reviewed. Not included in category totals.")
    index.append(["Outside country policy", len(blocked), "", "Omitted from supplier views"])
    index.append(["Imported rows", sum(r["Origin"] == INPUT_TAB for r in rows), "",
                  "Featured and news examples are a partial sample. Category totals overlap."])
    for cat in CATEGORIES:
        data = by_cat[cat]
        count(cat, data, PREFIX + cat if data else "No matching records loaded")
        if data:
            tabs[PREFIX + cat] = [HEADER, *data]
    return tabs


def supplier_tabs(sh, existing, ctx, marks):
    values = sh.values_get("'" + INPUT_TAB + "'").get("values", []) if INPUT_TAB in existing else []
    with Path(__file__).with_name("supplier_seed.csv").open(encoding="utf-8-sig", newline="") as f:
        seed = list(csv.DictReader(f))
    manual = {key(k.split("|")[-1]) for title, rows in marks.items()
              if title != INPUT_TAB for k, fmt in rows.items()
              if fmt.get("textFormat", {}).get("strikethrough") or
              fmt.get("backgroundColor", {}).get("red", 0) > .8 and
              fmt.get("backgroundColor", {}).get("green", 0) < .8}
    tabs = build(seed + private_rows(values), Flagger(ctx.data_dir), ctx.excluded_countries,
                 ctx.allowed_jurisdictions, manual)
    for cat in CATEGORIES:
        if PREFIX + cat in existing:
            tabs.setdefault(PREFIX + cat, [HEADER])
    if INPUT_TAB not in existing:
        tabs[INPUT_TAB] = [INPUT]
    return tabs
