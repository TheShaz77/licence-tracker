"""Swiss AML membership from FINMA's public search and SRO directories."""
from __future__ import annotations

import datetime as dt
import json
import re

from ..http import robots_allowed
from ..model import Record
from .base import Context, Source, SourceNotReady
from .national import match_name

SEARCH_URL = "https://www.finma.ch/fr/autorisation/organisme-d-autoregulation-oar/recherche-de-membres-oar/"
SROS = [  # (pattern seen in results, display name)
    (r"\bVQF\b", "VQF"), (r"PolyReg", "PolyReg"), (r"\bARIF\b", "ARIF"), (r"SO-?FIT", "SO-FIT"),
    (r"\bAOOS\b", "AOOS"), (r"SAV[- /]*SNV|FSA[- /]*FSN|Anwaltsverband|avocats", "SRO SAV/SNV"),
    (r"SRO[- /]?SVV|OAR[- /]?ASA|Versicherungsverband", "SRO-SVV"), (r"SVIG|Investmentgesellschaften", "SRO SVIG"),
    (r"Treuhand[ |]*Suisse|Fiduciaire Suisse", "SRO-Treuhand Suisse"), (r"Leasingverband|\bSLV\b", "SRO SLV"),
    (r"OAR-?G\b", "OAR-G"), (r"OAD[- /]*FCT|Fiduciari del Cantone Ticino", "OAD FCT"),
]
SWISS = re.compile(r"\b(switzerland|suisse|schweiz|svizzera|zurich|zürich|geneva|genève|zug|basel|lugano|bern|lausanne)\b", re.I)


def state_path(ctx):
    return ctx.data_dir / "state" / "ch_sro.json"


def load(ctx) -> dict:
    p = state_path(ctx)
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        return {}


def save(ctx, cache: dict):
    p = state_path(ctx)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cache, indent=0, sort_keys=True, ensure_ascii=False))


def watch_names(ctx) -> list:
    p = ctx.data_dir / "ch_sro_watch.txt"
    if not p.exists():
        return []
    return [l.split("#")[0].strip() for l in p.read_text(encoding="utf-8").splitlines() if l.split("#")[0].strip()]


def is_swiss(r: dict) -> bool:
    ex = r.get("extra") or {}
    if r.get("jurisdiction") == "CH":
        return True
    where = " ".join(str(ex.get(k, "")) for k in ("foreign_location", "address", "hq_state")) + " " + str(r.get("city", ""))
    return bool(SWISS.search(where))


def query_for(name: str) -> str:
    words = re.sub(r"[^\w\s&-]", " ", name).split()
    forms = {"ag", "sa", "gmbh", "sàrl", "sarl", "ltd", "llc", "inc", "limited", "plc", "s.a.", "kg"}
    words = [w for w in words if w.lower() not in forms]
    return " ".join(words[:3]) or name[:30]


def _sro_of(text: str) -> str:
    for pat, sro in SROS:
        if re.search(pat, text or "", re.I):
            return sro
    return ""


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def match_results(name: str, text: str, payloads: list) -> dict:
    """Find the firm in the search results (JSON the page loaded, else the
    page text) and the SRO shown next to it. {"sro": ""} when not found."""
    want = match_name(name)

    def same(other: str) -> bool:
        m = match_name(other)
        return bool(want) and (m == want or (len(want) >= 6 and len(m) >= 4 and (want in m or m in want)))

    for obj in _walk(payloads or []):
        vals = [str(v) for v in obj.values() if isinstance(v, (str, int))]
        if any(same(v) for v in vals):
            sro = _sro_of(" ".join(vals))
            if sro:
                return {"sro": sro, "matched_name": next(v for v in vals if same(v))}
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    for i, l in enumerate(lines):
        if same(l):
            sro = _sro_of(" ".join(lines[i + 1:i + 4]))
            if sro:
                return {"sro": sro, "matched_name": l}
    return {"sro": ""}


def search(page, query: str) -> str:
    box = page.locator("input[type=search], input[type=text]").first
    box.fill("")
    box.fill(query)
    box.press("Enter")
    page.wait_for_timeout(3500)
    return page.inner_text("body")


# Candidate activities come from the Swiss legal entity's own service disclosures.
# Membership is verified separately against FINMA or an SRO directory.
DA_ACTIVITY = {
    "Delta Neutral Digital Assets GmbH": ("Institutional crypto trading", "https://www.dnda.ai/"),
    "BlockRiver AG": ("Digital asset custody and settlement", "https://blockriver.com/"),
    "24crypto GmbH": ("Crypto exchange", "https://24crypto.ch/contact"),
    "Bitcoin Suisse AG": ("Crypto brokerage and custody", "https://files.bitcoinsuisse.com/assets/pdf/20220927_Allgemeine%20Gesch%C3%A4ftsbedingungen_DE.pdf"),
    "Relai AG": ("Bitcoin exchange", "https://relai.app/terms-and-conditions-ch/"),
    "DFX AG": ("Crypto exchange and payments", "https://dfx.swiss/"),
    "SCRYPT Digital Trading AG": ("Digital asset trading and custody", "https://scrypt.swiss/regulatory"),
    "Eti-Tech AG": ("Virtual asset services", "https://eti-tech.ch/en/registration"),
    "nbnq swiss ag": ("Digital asset exchange and custody", "https://nbnq.ch/en/legal/supervision"),
    "Zug Alfa AG": ("Digital asset custody", "https://p8swiss.com/legal/supervision/"),
    "Swiss Bitcoin Pay Sàrl": ("Bitcoin payments", "https://swiss-bitcoin-pay.ch/services"),
    "Mt Pelerin Group SA": ("Crypto exchange", "https://www.mtpelerin.com/terms-conditions"),
    "Bity SA": ("Crypto brokerage", "https://www.bity.com/en/broker/"),
}

# Named-business and industry searches return only the public results displayed by FINMA.
# A missing result in a capped industry search is never used as evidence of removal.
SECTOR_SEARCHES = ("Crypto", "Bitcoin", "Digital Asset", "Blockchain", "Payments",
                   "Remittance", "Leasing", "Investment", "Fiduciaire", "Treuhand", "Trust")
FORM_URL = "https://www.finma.ch/fr/api/search/getresult"


def _legal_name(name):
    import unicodedata
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower())


def finma_results(ctx, query):
    from ..http import crawl_delay
    import time
    time.sleep(max(0.5, crawl_delay(FORM_URL)))
    response = ctx.session.post(FORM_URL, data={"ds": "{B4210EAF-D45F-4B3C-955B-713295A0A0FE}",
                                "query": query, "Order": "1"}, timeout=(8, 25))
    response.raise_for_status()
    payload = response.json()
    items = payload.get("Items")
    if (str(payload.get("Searchstring", "")).casefold() != query.casefold()
            or not isinstance(items, list) or not isinstance(payload.get("Count"), int)
            or (not items and 0 < payload["Count"] <= 20)):
        raise ValueError(f"Unrecognised FINMA result for {query!r}")
    rows = []
    for item in items:
        name = (item.get("CompanyName") or "").strip()
        detail = item.get("Detail") or ""
        if "intermédiaire financier" not in detail.casefold():
            continue
        sro = _sro_of(detail)
        if not name or not sro:
            raise ValueError(f"Unrecognised FINMA membership for {name!r}")
        rows.append({"name": name, "sro": sro, "city": item.get("Domicile") or ""})
    return rows, max(len(items), payload["Count"]) >= 20


class CHSROSource(Source):
    name = "ch_sro"
    label = "Swiss financial intermediaries (FINMA SRO member search)"
    fingerprint = "ch-sro-v1"

    def fetch(self, ctx: Context) -> list:
        from ..store import load_snapshot
        if not all(robots_allowed(ctx.session, u) for u in (SEARCH_URL, FORM_URL)):
            raise SourceNotReady("FINMA member search is unavailable under robots.txt")
        cfg = ctx.source_config(self.name)
        cutoff = (dt.date.fromisoformat(ctx.today) - dt.timedelta(days=int(cfg.get("recheck_days", 60)))).isoformat()
        old = load(ctx)
        # Revalidate legacy fuzzy hits against FINMA's legal name before publishing them.
        cache = {k: v for k, v in old.items() if v.get("exact_finma_result")}
        candidates = dict.fromkeys([*DA_ACTIVITY, "Montezy GmbH", "Revolut Switzerland Payments AG",
                                    *watch_names(ctx), *(v["name"] for v in old.values() if v.get("name"))])
        for src in ("finma", "fincen", "fintrac", "boc", "mica", "cfd_ch"):
            for row in load_snapshot(ctx.data_dir, src).values():
                if row.get("active") and row.get("name") and is_swiss(row):
                    candidates.setdefault(row["name"])
        failures = []
        def lookup(query):
            rows, capped = finma_results(ctx, query)
            for hit in rows:
                cache[_legal_name(hit["name"])] = {**hit, "matched_name": hit["name"], "checked": ctx.today,
                                                   "exact_finma_result": True}
            return capped

        for term in SECTOR_SEARCHES:
            try:
                lookup(term)
            except Exception as e:
                failures.append(str(e))
                break
        due = sorted(candidates, key=lambda n: cache.get(_legal_name(n), {}).get("checked", ""))
        for name in [n for n in due if cache.get(_legal_name(n), {}).get("checked", "") <= cutoff][:int(cfg.get("lookups_per_run", 40))]:
            try:
                query = name.strip()
                capped = lookup(query)
                key = _legal_name(name)
                if cache.get(key, {}).get("checked") != ctx.today and not capped:
                    cache[key] = {"name": name, "sro": "", "checked": ctx.today, "exact_finma_result": True}
            except Exception as e:
                failures.append(str(e))
                break
        if failures:
            if not any(v.get("sro") for v in cache.values()):
                raise SourceNotReady(failures[0])
            ctx.source_warnings.append({"source": self.name, "message": failures[0]})
        if not any(v.get("sro") for v in cache.values()):
            raise SourceNotReady("No verified FINMA memberships returned")
        save(ctx, cache)
        listed = {(r.get("regulator", "").split(" (")[0], _legal_name(r["name"]))
                  for r in load_snapshot(ctx.data_dir, "ch_sro_lists").values() if r.get("active")}
        return [Record(key=f"ch_sro:{k}", source=self.name, jurisdiction="CH", regulator=c["sro"],
                       name=c["name"], city=c.get("city", ""), licence_type="SRO member (AML) – " + c["sro"],
                       active=True, status_detail=f"FINMA member search confirmed {c['sro']} on {c['checked']}",
                       register_url=SEARCH_URL)
                for k, c in cache.items() if c.get("sro") and (c["sro"], k) not in listed]


def load_cache(data_dir) -> dict:
    from pathlib import Path
    p = Path(data_dir) / "state" / "ch_sro.json"
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        return {}


def apply(records: list, cache: dict) -> int:
    """Fill the 'Swiss SRO' column on Swiss firms from the lookup cache."""
    activities = {_legal_name(name): detail for name, detail in DA_ACTIVITY.items()}
    n = 0
    for r in records:
        if not is_swiss(r) and r.get("source") != "ch_sro":
            continue
        name = r.get("name", "")
        c = cache.get(_legal_name(name)) or cache.get(match_name(name))
        if c and c.get("matched_name") and _legal_name(c["matched_name"]) != _legal_name(name):
            c = None
        if r.get("source") in {"ch_sro", "ch_sro_lists"}:
            r["ch_sro"] = r.get("regulator", "").split(" (")[0]
            if activity := activities.get(_legal_name(name)):
                r.setdefault("extra", {})["swiss_sro_segment"] = "Digital Assets"
                r["services"] = activity[0] + " | " + activity[1]
            elif not r.get("services"):
                r["services"] = "AML financial intermediary; specific activity unverified"
            n += 1
            continue
        if c and c.get("sro"):
            r["ch_sro"] = c["sro"]
            n += 1
    return n


# ---- SRO member lists published in full --------------------------------------------------------------
# Two SROs publish who their members are, through their own websites:
#   * ARIF (Geneva): its member list page is filled from the site's WordPress data ("membre" entries)
#   * SO-FIT (Geneva): its "Recherche affiliés / assujettis" page searches a list by name; there is no
#     download, so the list is read with a set of short generic searches whose results together cover it.
# Both sites' robots.txt allow this. Members are financial intermediaries supervised for anti-money-
# laundering by the SRO (payment, FX, crypto, trading, asset management and similar businesses).
ARIF_URL = "https://arif.ch/wp-json/wp/v2/membre"
ARIF_PAGE = "https://arif.ch/membres/liste-des-membres/"
SOFIT_URL = "https://so-fit.ch/wp-json/search"
SOFIT_PAGE = "https://so-fit.ch/recherche/"
SOFIT_QUERIES = [" sa", " ag", "sàrl", "sarl", "gmbh", "ltd", "inc", "llc", "s.a", "fin", "cap", "inv", "tra", "man",
                 "ass", "con", "ent", "ion", "ter", "ges", "int", "pro", "ver", "and", "ale", "ara", "ari", "oli",
                 "eri", "ana", "ine", "one", "ore", "ste", "ust", "ers", "ell", "ies", "ica", "ial", "art"]


def _get_json(ctx, url, params=None, tries=3):
    import time
    last = None
    for i in range(tries):
        try:
            r = ctx.session.get(url, params=params, timeout=60,
                                headers={"User-Agent": "Mozilla/5.0 (compatible; licence-tracker)"})
            r.raise_for_status()
            return r.json()
        except Exception as e:      # the SO-FIT server drops a connection now and then
            last = e
            time.sleep(3 * (i + 1))
    raise last


def arif_members(ctx) -> list:
    import html as _h
    out, page = [], 1
    while page < 30:
        d = _get_json(ctx, ARIF_URL, {"per_page": 100, "page": page, "_fields": "title,slug,modified"})
        if not d:
            break
        out += [_h.unescape(x["title"]["rendered"]).strip() for x in d if x.get("title", {}).get("rendered")]
        if len(d) < 100:
            break
        page += 1
    return out


def sofit_members(ctx) -> dict:
    import time
    found = {}
    for q in SOFIT_QUERIES:
        d = _get_json(ctx, SOFIT_URL, {"q": q})
        if isinstance(d, dict):
            found.update(d)
        time.sleep(1)
    return found


class CHSROListsSource(Source):
    """Members of Swiss AML self-regulatory organisations whose member lists are public (ARIF, SO-FIT)."""
    name = "ch_sro_lists"
    label = "Switzerland SRO members (ARIF, SO-FIT, SRO-SVV)"
    removal_is_event = True

    def fetch(self, ctx: Context) -> list:
        recs, problems = {}, []
        if robots_allowed(ctx.session, ARIF_URL):
            try:
                for name in arif_members(ctx):
                    k = match_name(name)
                    recs[f"ch_sro_lists:arif:{k}"] = Record(
                        key=f"ch_sro_lists:arif:{k}", source=self.name, jurisdiction="CH", regulator="ARIF (SRO)",
                        name=name, licence_type="Financial intermediary - AML SRO member (ARIF)", active=True,
                        status_detail="Listed on ARIF's member list", register_url=ARIF_PAGE)
            except Exception as e:
                problems.append(f"ARIF: {e}")
        else:
            problems.append("ARIF: disallowed by robots.txt")
        if robots_allowed(ctx.session, SOFIT_URL):
            try:
                rows = sofit_members(ctx)
                ids = sorted(int(i) for i in rows if str(i).isdigit())
                if ids and len(ids) < (ids[-1] + 1) * 0.9:
                    ctx.log.warning("SO-FIT: %d of about %d listed firms found by the searches", len(ids), ids[-1] + 1)
                for row in rows.values():
                    name, canton, kind = (list(row) + ["", "", ""])[:3]
                    kind = (kind or "").strip()
                    if kind != "OAR":          # "OS" entries are portfolio managers/trustees under FINMA's OS regime
                        continue
                    k = match_name(name)
                    recs[f"ch_sro_lists:sofit:{k}"] = Record(
                        key=f"ch_sro_lists:sofit:{k}", source=self.name, jurisdiction="CH", regulator="SO-FIT (SRO)",
                        name=name.strip(), licence_type="Financial intermediary - AML SRO member (SO-FIT)", active=True,
                        city=f"Canton {canton}".strip() if canton else "",
                        status_detail="Found in SO-FIT's member search (OAR)", register_url=SOFIT_PAGE)
            except Exception as e:
                problems.append(f"SO-FIT: {e}")
        else:
            problems.append("SO-FIT: disallowed by robots.txt")
        import html
        url = "https://www.sro-svv.ch/de/ueber-uns/mitglieder"
        try:
            if not robots_allowed(ctx.session, url):
                raise ValueError("directory disallowed by robots.txt")
            response = ctx.session.get(url, timeout=(8, 30))
            response.raise_for_status()
            page = response.content.decode("utf-8-sig")
            headings = re.findall(r'<h3 class="jux-title">(.*?)</h3>', page, re.S)
            names = {html.unescape(re.sub(r"<[^>]*>", "", h)).replace("\xad", "").strip() for h in headings}
            names.discard("")
            total = re.search(r"aktuell\s+(\d+)\s+Mitglieder", html.unescape(re.sub(r"<[^>]+>", "", page)))
            if not names or (total and len(names) != int(total[1])):
                raise ValueError(f"incomplete membership directory ({len(names)} names)")
            for name in sorted(names):
                key = "ch_sro_lists:svv:" + _legal_name(name)
                recs[key] = Record(key=key, source=self.name, jurisdiction="CH", regulator="SRO-SVV (SRO)",
                                   name=name, licence_type="Insurance institution - AML SRO member (SRO-SVV)",
                                   active=True, status_detail="Listed in the SRO-SVV member directory",
                                   register_url=url, services="Insurance")
        except Exception as e:
            problems.append(f"SRO-SVV: {e}")

        if problems:
            from ..store import load_snapshot
            from dataclasses import fields
            failed = {p.split(":", 1)[0] + " (SRO)" for p in problems}
            keys = {f.name for f in fields(Record)}
            for key, row in load_snapshot(ctx.data_dir, self.name).items():
                if row.get("regulator") in failed and row.get("active"):
                    recs.setdefault(key, Record(**{k: row[k] for k in keys if k in row}))
            ctx.source_warnings.append({"source": self.name, "message": "; ".join(problems)})
        for p in problems:
            ctx.log.warning("%s: %s", self.name, p)
        if not recs:
            raise SourceNotReady("; ".join(problems) or "no SRO members read")
        return list(recs.values())
