"""CFD / forex brokers found on the web and confirmed on their own websites.

Some regulators in the CFD jurisdictions publish no list that can be read automatically (Mauritius FSC
behind bot protection, BVI FSC and NZ FMA returning 403, ASIC's data and the BMA site closed by
robots.txt, St Vincent licensing no forex firms at all). For those the tracker finds brokers itself:

1. Leads: web searches (Tavily, or Brave if its key is set) for broker pages that quote a licence of the
   jurisdiction, within a monthly credit ceiling, plus any broker directory pages listed in config.
2. Proof: a lead is kept only if the broker's own website states, in one passage, a company name, a
   licence (or registration) number in that regulator's format and the regulator's name, on a site that
   offers CFDs / forex. Nothing is taken from the search result itself.
3. Each firm is re-read every `recheck_days`; it leaves the tab when its statement is no longer found.
State: data/state/cfd_web.json. Firms already set up by hand in config.yaml are not duplicated.
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import time
from html import unescape
from urllib.parse import urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter

from ..http import USER_AGENT, robots_allowed
from ..model import Record, norm_key
from .base import Context, Source

TAVILY = "https://api.tavily.com/search"
BRAVE = "https://api.search.brave.com/res/v1/web/search"
STATE = "cfd_web.json"

_CO = (r"(?:Ltd\.?|Limited|LLC|L\.L\.C\.?|Inc\.?|Pty\.?\s+Ltd\.?|Pty\.?\s+Limited|Corp\.?|Corporation|"
       r"S\.A\.|AG|GmbH|Co\.,?\s+Ltd\.?)")
COMPANY = re.compile(r"((?:[A-Z0-9(][\w&'.()-]*\s+){0,6}?[A-Z0-9(][\w&'.()-]*\s+" + _CO + r")(?![\w])")

# per jurisdiction: regulator, licence-number pattern, regulator names that must appear nearby,
# what the licence is called on the sheet, search queries
JURISDICTIONS = {
    "MU": dict(regulator="FSC Mauritius", number=r"\bGB\s?\d{8}\b|\bC\d{9}\b",
               names=r"Financial Services Commission|\bFSC\b", place=r"Mauritius",
               licence="Investment dealer licence (FSC Mauritius)",
               queries=["forex CFD broker \"Financial Services Commission\" Mauritius \"investment dealer\" licence GB",
                        "\"licensed by the Financial Services Commission\" Mauritius \"Investment Dealer\" CFD"]),
    "SC": dict(regulator="FSA Seychelles", number=r"\bSD\s?\d{3}\b",
               names=r"Financial Services Authority|\bFSA\b", place=r"Seychelles",
               licence="Securities dealer licence (FSA Seychelles)",
               queries=["forex CFD broker \"Financial Services Authority\" Seychelles \"Securities Dealer\" licence SD"]),
    "BS": dict(regulator="SCB", number=r"\bSIA[- ]?F\s?\d{2,4}\b",
               names=r"Securities Commission of (?:the |The )?Bahamas|\bSCB\b", place=r"Bahamas",
               licence="Registered under the Securities Industry Act (SCB Bahamas)",
               queries=["forex CFD broker \"Securities Commission of The Bahamas\" SIA-F"]),
    "VG": dict(regulator="BVI FSC", number=r"\bSIBA/L/\d{2}/\d{4}\b",
               names=r"Financial Services Commission|\bFSC\b", place=r"British Virgin Islands|\bBVI\b",
               licence="Investment business licence (BVI FSC)",
               queries=["forex CFD broker \"SIBA/L/\" \"British Virgin Islands Financial Services Commission\"",
                        "\"licensed by the British Virgin Islands Financial Services Commission\" forex broker"]),
    "VC": dict(regulator="SVG FSA", number=r"\b\d{3,6}\s(?:IBC|LLC)\s20\d\d\b",
               names=r"Saint Vincent|St\.? Vincent", place=r"Grenadines",
               licence=("Company registered in St Vincent & the Grenadines (no forex/CFD licence exists there) "
                        "- as stated by the firm"),
               queries=["forex broker \"registered in Saint Vincent and the Grenadines\" \"IBC\" registration number",
                        "CFD broker \"St. Vincent and the Grenadines\" \"LLC 20\" registration number"]),
    "AU": dict(regulator="ASIC", number=r"(?<=AFSL)[\s:#No.number]{0,12}\d{6}\b|"
                                        r"(?<=Financial Services Licence)[\s:#No.number()AFSL]{0,20}\d{6}\b|"
                                        r"(?<=Financial Services License)[\s:#No.number()AFSL]{0,20}\d{6}\b",
               names=r"\bASIC\b|Australian Securities|Australian Financial Services Licen|\bAFSL\b", place=r"Austral",
               licence="Australian Financial Services Licence holder (ASIC) - as stated by the firm",
               queries=["CFD forex broker \"Australian Financial Services Licence\" AFSL number issuer of CFDs",
                        "\"AFSL\" \"margin FX\" CFDs \"Pty Ltd\" product disclosure statement"]),
    "NZ": dict(regulator="FMA", number=r"\bFSP\s?\d{4,7}\b",
               names=r"Financial Markets Authority|\bFMA\b|derivatives issuer", place=r"New Zealand",
               licence="Derivatives issuer licence (FMA New Zealand) - as stated by the firm",
               queries=["forex CFD broker \"derivatives issuer licence\" \"Financial Markets Authority\" FSP"]),
    "BM": dict(regulator="BMA", number=None,
               names=r"Bermuda Monetary Authority", place=r"Bermuda",
               licence="Investment business licence (Bermuda Monetary Authority) - as stated by the firm",
               queries=["CFD forex broker \"licensed by the Bermuda Monetary Authority\" \"investment business\""]),
}
TRADING = re.compile(r"\bCFDs?\b|contracts? for difference|\bforex\b|\bmargin FX\b|leveraged (?:trading|products)|"
                     r"\bspread betting\b", re.I)
_HINT = re.compile(r"regulat|licen|legal|about|compan|entit|disclos|terms|risk|imprint", re.I)
_SKIP_HOSTS = re.compile(r"(?:^|\.)(?:google|bing|youtube|facebook|linkedin|twitter|x|instagram|reddit|wikipedia|"
                         r"medium|trustpilot|forexpeacearmy|tradingview|investopedia|fxempire|brokerchooser|"
                         r"forexbrokers|dailyforex|wikifx|fxstreet|myfxbook|gov|govt|org)\.", re.I)


def page_text(html: str) -> str:
    t = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", html)
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h\d|tr|section)>", " . ", t)
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", t)))


def find_statements(text: str, cc: str) -> list:
    """[(company, licence number, passage)] where the page states a licence of jurisdiction `cc`."""
    j = JURISDICTIONS[cc]
    out = []
    if j["number"]:
        hits = [(m.start(), m.end(), re.sub(r"\s+", " ", m.group(0)).strip(" :#.")) for m in re.finditer(j["number"], text)]
    else:
        hits = [(m.start(), m.end(), "") for m in re.finditer(j["names"], text)]
    for start, end, number in hits:
        window = text[max(0, start - 450): end + 250]
        if not re.search(j["names"], window) or not re.search(j["place"], window, re.I):
            continue
        if j["number"] is None and not re.search(r"licensed|authorised|authorized|regulated", window, re.I):
            continue
        before = text[max(0, start - 450): start]
        names = [m.group(1).strip() for m in COMPANY.finditer(before)]
        if not names:
            names = [m.group(1).strip() for m in COMPANY.finditer(text[end: end + 200])]
        if not names:
            continue
        company = re.split(r"(?<!\bPty)(?<!\bCo)(?<!\bNo)(?<!\bSt)(?<=[A-Za-z0-9)])[.:]\s+(?=[A-Z(])|\s[|•–-]\s",
                           names[-1])[-1]
        company = re.sub(r"^(?:(?:The|By|And|Is|Of|In|To|With|Under|Copyright|©|\d{4}|All)\s+)+", "", company).strip()
        if company.startswith("(") or not re.search(r"[A-Za-z]{3}", company.split()[0]):
            continue
        if len(company) < 5 or len(company) > 90:
            continue
        number = re.sub(r"^[^\dA-Z]*", "", number) if number else ""
        if cc == "AU":
            number = re.search(r"\d{6}", number).group(0)
        passage = text[max(start - 220, 0): end + 120].strip()
        out.append((company, number, passage))
    return out


def _session() -> requests.Session:
    s = requests.Session()
    a = HTTPAdapter(max_retries=0, pool_maxsize=32)
    s.mount("https://", a)
    s.mount("http://", a)
    s.headers["User-Agent"] = USER_AGENT
    s.headers["Accept-Language"] = "en-GB,en;q=0.9"
    return s


def _get(session, url):
    if not robots_allowed(session, url):
        return None
    r = session.get(url, timeout=(6, 15), allow_redirects=True)
    if r.status_code != 200 or "html" not in r.headers.get("content-type", "").lower():
        return None
    if re.search(r"(?i)incapsula|cf-chl|just a moment\.\.\.|captcha", r.text[:6000]):
        return None                                  # bot wall: not bypassed
    return r.url, r.text[:1_500_000]


def check_site(session, home: str, wanted: list):
    """{jurisdiction: [verified firm, ...]} stated on the broker's own site, or a status string."""
    got = _get(session, home)
    if not got:
        return "site not readable (or robots.txt / bot protection)"
    url, html = got
    host = urlsplit(url).hostname or ""
    pages = [(url, html)]
    for href in re.findall(r"""href\s*=\s*["']([^"'#]+)["']""", html, re.I):
        u = urljoin(url, unescape(href))
        if urlsplit(u).hostname == host and _HINT.search(u) and u not in [p[0] for p in pages] and len(pages) < 8:
            try:
                more = _get(session, u)
            except Exception:
                more = None
            if more:
                pages.append(more)
    texts = [(u, page_text(h)) for u, h in pages]
    if not TRADING.search(" ".join(t for _, t in texts)):
        return "site does not offer CFDs / forex"
    found = {}
    for cc in wanted:
        for page_url, text in texts:
            for company, number, passage in find_statements(text, cc):
                ident = norm_key(number) or norm_key(company)
                if ident not in {norm_key(f["number"]) or norm_key(f["company"]) for f in found.get(cc, [])}:
                    found.setdefault(cc, []).append({"company": company, "number": number, "passage": passage[:500],
                                                     "url": page_url, "site": f"https://{host}"})
    return found or "no licence statement for the CFD jurisdictions"


def _search(session, provider, key, query):
    if provider == "Brave":
        r = session.get(BRAVE, params={"q": query, "count": 20}, headers={"X-Subscription-Token": key},
                        timeout=(4, 15))
        r.raise_for_status()
        return [x.get("url", "") for x in (r.json().get("web") or {}).get("results", [])]
    r = session.post(TAVILY, json={"query": query, "max_results": 20, "search_depth": "basic"},
                     headers={"Authorization": f"Bearer {key}"}, timeout=(4, 15))
    r.raise_for_status()
    return [x.get("url", "") for x in r.json().get("results", [])]


def _tavily_room(session, key, needed, ceiling) -> bool:
    """True if the account's monthly usage leaves room for `needed` searches under `ceiling`."""
    r = session.get("https://api.tavily.com/usage", headers={"Authorization": f"Bearer {key}"}, timeout=(4, 12))
    r.raise_for_status()
    acc = r.json().get("account") or {}
    used = int(acc.get("plan_usage") or 0) + int(acc.get("paygo_usage") or 0)
    limit = min(int(ceiling), int(acc.get("plan_limit") or ceiling))
    return used + needed <= limit


def home_of(url: str):
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if not host or _SKIP_HOSTS.search(host + "."):
        return None
    return f"https://{host}/"


class CFDWebSource(Source):
    name = "cfd_web"
    label = "CFD brokers confirmed on their own websites (web-found)"
    country = "XX"
    removal_is_event = False
    fingerprint = "cfd-web-v1"

    def fetch(self, ctx: Context) -> list:
        cfg = ctx.source_config(self.name)
        wanted = [cc for cc in cfg.get("jurisdictions", list(JURISDICTIONS)) if cc in JURISDICTIONS
                  and cc not in ctx.excluded_countries
                  and (ctx.allowed_jurisdictions is None or cc in ctx.allowed_jurisdictions)]
        path = ctx.data_dir / "state" / STATE
        try:
            st = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            st = {}
        leads, firms = st.setdefault("leads", {}), st.setdefault("firms", {})
        session = _session()
        now = dt.datetime.now(dt.timezone.utc)

        # 1. leads from web search (rotating through the queries, a few per run)
        provider, key = next(((p, os.environ.get(e)) for p, e in (("Brave", "BRAVE_SEARCH_API_KEY"),
                                                                  ("Tavily", "TAVILY_API_KEY"))
                              if os.environ.get(e)), (None, None))
        tasks = [(cc, q) for cc in wanted for q in JURISDICTIONS[cc]["queries"]] + \
                [(cc, q) for cc, qs in (cfg.get("extra_queries") or {}).items() if cc in wanted for q in qs]
        per_run = int(cfg.get("searches_per_run", 4))
        if provider and tasks:
            start = int(st.get("next_query", 0)) % len(tasks)
            batch = [tasks[(start + i) % len(tasks)] for i in range(min(per_run, len(tasks)))]
            try:
                room = provider == "Brave" or _tavily_room(session, key, len(batch), cfg.get("tavily_ceiling", 1000))
            except Exception as exc:
                room = False
                ctx.source_warnings.append(f"CFD web search: Tavily usage unknown ({exc}); search skipped")
            if room:
                for cc, q in batch:
                    try:
                        for u in _search(session, provider, key, q):
                            h = home_of(u)
                            if h:
                                leads.setdefault(h, {"found": now.isoformat(timespec='seconds'), "query": q})
                    except Exception as exc:
                        ctx.source_warnings.append(f"CFD web search failed for '{q}': {exc}")
                st["next_query"] = start + len(batch)
            else:
                ctx.source_warnings.append("CFD web search skipped: monthly search-credit ceiling reached")
        # directory pages (lists of brokers) named in config: every outside link is a lead
        for cc, pages in (cfg.get("lead_pages") or {}).items():
            if cc not in wanted:
                continue
            for page in pages:
                try:
                    got = _get(session, page)
                except Exception:
                    got = None
                if not got:
                    continue
                own = urlsplit(got[0]).hostname
                for href in re.findall(r"""href\s*=\s*["'](https?://[^"'#]+)["']""", got[1], re.I):
                    h = home_of(href)
                    if h and urlsplit(h).hostname != own:
                        leads.setdefault(h, {"found": now.isoformat(timespec='seconds'), "query": page})

        # 2. check leads on the brokers' own sites
        recheck = dt.timedelta(days=int(cfg.get("recheck_days", 30)))
        retry = dt.timedelta(days=int(cfg.get("retry_days", 120)))

        def due(k):
            e = leads[k]
            if "checked" not in e:
                return True
            age = now - dt.datetime.fromisoformat(e["checked"])
            return age > (recheck if e.get("status") == "verified" else retry)

        for cc, sites in (cfg.get("seed_sites") or {}).items():
            for h in sites:
                h = home_of(h if h.startswith("http") else f"https://{h}")
                if h:
                    leads.setdefault(h, {"found": now.isoformat(timespec='seconds'), "query": "config seed"})
        todo = [k for k in leads if due(k)]
        budget, t0 = float(cfg.get("minutes", 6)) * 60, time.monotonic()
        with cf.ThreadPoolExecutor(int(cfg.get("parallel", 12))) as pool:
            futures, it = {}, iter(todo)
            for k in it:
                futures[pool.submit(check_site, session, k, wanted)] = k
                if len(futures) >= 24:
                    break
            while futures:
                done, _ = cf.wait(futures, return_when=cf.FIRST_COMPLETED)
                for f in done:
                    k = futures.pop(f)
                    try:
                        res = f.result()
                    except Exception as exc:
                        res = f"error: {type(exc).__name__}"
                    e = leads[k]
                    e["checked"] = now.isoformat(timespec="seconds")
                    if isinstance(res, dict):
                        e["status"] = "verified"
                        firms[k] = res
                    else:
                        e["status"] = res
                        firms.pop(k, None)           # statement gone: the firm leaves the tab
                    if time.monotonic() - t0 < budget:
                        nxt = next(it, None)
                        if nxt:
                            futures[pool.submit(check_site, session, nxt, wanted)] = nxt
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(st, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")

        # 3. records, skipping firms already set up by hand in config.yaml (same licence number or name)
        known = {}
        for cc, sec in (ctx.config.get("cfd") or {}).items():
            for spec in sec.get("files") or []:
                known.setdefault(cc, set()).update({norm_key(str(spec.get("licence_no", ""))),
                                                    norm_key(str(spec.get("firm", "")))})
        out, seen = [], set()
        flat = [(cc, fm) for _, by_cc in sorted(firms.items()) for cc, fms in sorted(by_cc.items()) for fm in fms]
        for cc, fm in flat:
            if cc not in wanted:
                continue
            j = JURISDICTIONS[cc]
            ident = norm_key(fm["number"]) or norm_key(fm["company"])
            if {norm_key(fm["number"]), norm_key(fm["company"])} & (known.get(cc, set()) - {""}):
                continue
            if (cc, ident) in seen:
                continue
            seen.add((cc, ident))
            number = f" {fm['number']}" if fm["number"] else ""
            out.append(Record(
                key=f"{self.name}:{cc}:{ident}", source=self.name, jurisdiction=cc, name=fm["company"],
                regulator=j["regulator"], licence_type=j["licence"], active=True, website=fm["site"],
                register_url=fm["url"],
                status_detail=f"Stated on its website{number}: \"{fm['passage'][:300]}\"",
                extra={"vertical": "CFD", "found_by": "web search + own-website statement",
                       "licence_no": fm["number"]},
            ))
        ctx.log.info("CFD web: %d leads, %d checked this run, %d verified firms", len(leads), len(todo), len(out))
        return out


# ---- Australia: CFD / margin FX issuers in ASIC's AFS licensee dataset -------------------------------
ASIC_PACKAGE = "ab7eddce-84df-4098-bc8f-500d0d9776d1"
CKAN = "https://data.gov.au/data/api/3/action"


def asic_cfd_issuer(cond: str) -> bool:
    """The licence authorises issuing derivatives AND making a market in derivatives, for retail
    clients: what a CFD / margin FX provider needs. Handles both the numbered and the prose wording."""
    c = str(cond or "")
    if re.search(r'"\d\.\d', c):
        issue = mm = False
        for part in c.split("~"):
            m = re.search(r'"(\d)\.(\d)\.\d+\s+([^"]+)","([^"]*)"', part)
            if not m:
                continue
            sec, sub, product, clients = m.groups()
            if not re.match(r"derivatives\b", product, re.I) or "retail" not in clients.lower():
                continue
            issue = issue or (sec == "2" and sub == "1")
            mm = mm or sec == "3"
        return issue and mm
    low = c.lower().replace('"', " ")
    if "retail" not in low:
        return False
    i = low.find("issuing")
    j = low.find("on behalf of another person", i if i >= 0 else 0)
    k = low.find("make a market")
    return (i >= 0 and "derivatives" in low[i: j if j > i else i + 600]
            and k >= 0 and "derivatives" in low[k: k + 500])


class ASICCFDSource(Source):
    name = "cfd_au_asic"
    country = "AU"
    label = "Australia: AFS licensees that issue and make a market in derivatives for retail clients (ASIC)"
    fingerprint = "asic-afs-cfd-v1"

    def fetch(self, ctx: Context) -> list:
        cfg = ctx.source_config(self.name)
        for url in (f"{CKAN}/package_show", f"{CKAN}/datastore_search"):
            if not robots_allowed(ctx.session, url):
                raise RuntimeError(f"robots.txt disallows {url}")
        pkg = ctx.session.get(f"{CKAN}/package_show", params={"id": ASIC_PACKAGE}, timeout=(8, 40)).json()["result"]
        res = next(r for r in pkg["resources"] if r.get("datastore_active") and r.get("format") == "CSV")
        rows, offset = [], 0
        while True:
            j = ctx.session.get(f"{CKAN}/datastore_search", params={"resource_id": res["id"], "limit": 5000,
                                                                     "offset": offset}, timeout=(8, 120)).json()["result"]
            rows += j["records"]
            offset += 5000
            if offset >= j["total"]:
                break
        exclude = re.compile(cfg.get("exclude_names") or r"$^", re.I)
        out = []
        for r in rows:
            name = str(r.get("AFS_LIC_NAME") or "").strip()
            if not name or not asic_cfd_issuer(r.get("AFS_LIC_CONDITION")) or exclude.search(name):
                continue
            num = str(r.get("AFS_LIC_NUM") or "").lstrip("0")
            out.append(Record(
                key=f"{self.name}:{num}", source=self.name, jurisdiction="AU", regulator="ASIC", name=name,
                licence_type="AFSL - issues and makes a market in derivatives for retail clients (ASIC)",
                active=True, reference=f"AFSL {num}", status_date=str(r.get("AFS_LIC_START_DT") or "")[:10],
                city=str(r.get("AFS_LIC_ADD_LOCAL") or "").title(),
                status_detail=f"AFS licence {num}; ASIC dataset {res.get('name', '')}",
                register_url="https://data.gov.au/data/dataset/asic-afs-licensee",
                extra={"vertical": "CFD"},
            ))
        if len(out) < 20:
            raise RuntimeError(f"only {len(out)} derivative issuers found in the ASIC dataset - format changed?")
        return out
