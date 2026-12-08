"""Verify paid referrals on publisher pages found by the affiliate search."""
from __future__ import annotations

import html
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from time import monotonic
from urllib.parse import urljoin, urlsplit, urlunsplit

from ..countries import COUNTRY_NAMES
from ..model import Record, norm_key
from ..store import load_snapshot
from .affiliate_public_http import PublicPublisherClient, _origin
from .affiliate_search import AFFPAPA_QUEUE, PORTAL_QUEUE, _LINKS, _visible, publisher_host
from .affiliate_web import CREATOR_SITES, load_state, research_targets, save_state, targets

_TRIGGER = r"register|sign[ -]?up|open.{0,12}account|deposit|registr|inscri|cadast|tallet|rekister|aanmeld"
_LINK = r"\blinks?\b|länkar|lenk|länk|nuor|enlace|liens?|pautas?|verwijz"
_OPERATOR = r"bookmak|sportsbook|betting operator|gambling operator|casino|kasino|cazino|spelbolag|spillselskap|wettanbiet|apuest|apostas|scommess|pariuri"
_PAY = re.compile(
    r"\bwe\s+(?:(?:may|can|will|also|sometimes|typically)\s+)*(?:earn|receive|get|are paid)\b"
    r".{0,55}?(?:commission|referral fee|revenue share|compensation|CPA)"
    r"|wir\s+(?:können\s+)?(?:erhalten|verdienen).{0,35}provision"
    r"|(?:recibimos|ganamos|podemos recibir).{0,36}comisi[oó]n"
    r"|(?:recebemos|ganhamos|podemos receber).{0,36}comiss[aã]o"
    r"|(?:nous (?:gagnons|recevons|pouvons (?:recevoir|percevoir))).{0,36}commission"
    r"|(?:riceviamo|guadagniamo|possiamo ricevere).{0,36}commissione"
    r"|(?:får vi|vi (?:får|kan få|erhåller|mottar|kan motta)).{0,36}provi[sc][ij]?on"
    r"|(?:wij|we) (?:ontvangen|verdienen|krijgen).{0,36}(?:commissie|vergoeding)"
    r"|(?:saamme|saatamme saada).{0,36}komission"
    r"|(?:otrzymujemy|zarabiamy).{0,36}prowizj"
    r"|(?:primim|câștigăm).{0,36}comision",
    re.I,
)
_NEGATIVE = re.compile(
    r"\bwe (?:operate|own|run) (?:our own|an online|a real.money) (?:casino|sportsbook)"
    r"|join our affiliate program|become an affiliate and earn|"
    r"if and when (?:a|our) partnership goes live|we (?:do not|don't) (?:receive|earn) commissions? for referring",
    re.I,
)
_STRONG_PATH = re.compile(r"affiliate[ -](?:disclos|information)|advertis.{0,8}(?:disclos|policy)|"
                          r"how we make money|how-we-make-money|affiliation|finanzi|"
                          r"affarsmodell|annonsinformation|divulg|disclaimer|transparen", re.I)
_ABOUT_PATH = re.compile(r"\babout(?: us)?\b|about[-_]us|om oss|om-oss|über uns|uber-uns|sobre nós|"
                         r"sobre-nos|chi siamo|chi-siamo|mentions-legales|editorial.policy|privacy.policy", re.I)
_MARKET_WORDS = {
    "AU": ("Australian",), "AT": ("Austrian", "österreichische[nr]?"),
    "BE": ("Belgian", "Belgische[nr]?"), "BR": ("Brazilian", "brasileir[oa]s?"),
    "CA": ("Canadian", "Ontarian"), "CH": ("Swiss", "Schweizer"),
    "DE": ("German", "deutsche[nr]?"), "DK": ("Danish", "danske"),
    "ES": ("Spanish", "español(?:es|as)?"), "FI": ("Finnish", "suomalais(?:ille|et)"),
    "FR": ("French", "français(?:es)?"), "GB": ("British", "UK"),
    "IE": ("Irish",), "IT": ("Italian", "italian[oi]"), "NL": ("Dutch", "Nederlandse"),
    "NO": ("Norwegian", "norske"), "NZ": ("New Zealand", "Kiwi"), "PL": ("Polish", "polski(?:ch)?"),
    "PT": ("Portuguese", "portugueses"), "RO": ("Romanian", "români"),
    "SE": ("Swedish", "svenska"), "US": ("US", "U\\.S\\.", "American"),
    "ZA": ("South African",),
}
_BLOCK = re.compile(r"<(?:p|li)\b[^>]*>(.*?)</(?:p|li)>", re.I | re.S)
_IGNORED = re.compile(r"<(?:script|style|noscript)\b[^>]*>.*?</(?:script|style|noscript)>", re.I | re.S)
_TRACKING_PATH = re.compile(r"/(?:go|out|visit|click|redirect|r|track|signup|register)(?:/|$)", re.I)


def commission_trigger(markup: str) -> str:
    """Require a first-party payment, a player action, a referral link and a gambling partner."""
    markup = _IGNORED.sub("", markup)
    if _NEGATIVE.search(_visible(markup)):
        return ""
    blocks = [_visible(value) for value in _BLOCK.findall(markup)]
    for first, following in zip(blocks, blocks[1:] + [""]):
        if not _PAY.search(first):
            continue
        detail = first + " " + following
        if (len(first) <= 650 and len(detail) <= 1200
                and re.search(_TRIGGER, first, re.I) and re.search(_LINK, first, re.I)
                and re.search(_OPERATOR, detail, re.I)):
            return "Commission on qualifying player actions through referral links"
    return ""


def market_evidence(markup: str, code: str) -> bool:
    clean = _visible(_IGNORED.sub("", markup))
    name = COUNTRY_NAMES[code]
    inhabitants = "|".join(_MARKET_WORDS.get(code, (re.escape(name),)))
    users = r"players|readers|bettors|residents|users|spelare|spillere|Spieler|jugadores|jogadores|joueurs|giocatori|graczy"
    for sentence in re.split(r"(?<=[.!?])\s+", clean):
        if len(sentence) > 600 or re.search(r"\b(?:unavailable|blocked|prohibited|excluded|only outside)\b"
                                             r"|(?:do|does) not (?:accept|serve|target)", sentence, re.I):
            continue
        if re.search(rf"\b(?:{inhabitants})\s+(?:{users})\b|\b(?:{users})\s+"
                     rf"(?:in|from|based in|en|em|i|z|de)\s+{re.escape(name)}\b", sentence, re.I):
            return True
    return False


def proof_links(markup: str, base: str) -> list[str]:
    links = {}
    origin = publisher_host(base)
    for href, caption in _LINKS.findall(markup):
        url = urljoin(base, html.unescape(href))
        try:
            parsed = urlsplit(url)
            if _origin(url).removeprefix("www.") != origin:
                continue
        except (ValueError, UnicodeError):
            continue
        if _TRACKING_PATH.search(parsed.path):
            continue
        label = f"{_visible(caption)} {parsed.path}"
        priority = 0 if _STRONG_PATH.search(label) else 1
        if priority == 0 or _ABOUT_PATH.search(label):
            links.setdefault(urlunsplit(parsed._replace(query="", fragment="")), priority)
    return sorted(links, key=links.get)


def _read_queue(data_dir: Path, filename: str):
    try:
        return json.loads((data_dir / "debug" / filename).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def publisher_candidates(ctx, settings: dict, web_state: dict) -> dict:
    markets = research_targets(settings, ctx.allowed_jurisdictions, ctx.excluded_countries)
    candidates = {}
    for filename, certified in (("qmra_affiliate_leads.json", True), (PORTAL_QUEUE, False), (AFFPAPA_QUEUE, False)):
        for row in _read_queue(ctx.data_dir, filename):
            for code in row.get("markets", []):
                if code in markets and row.get("website"):
                    _add_candidate(candidates, code, row["name"], row["website"],
                                   row["listing"] if certified else "")
    for code, rows in web_state.get("markets", {}).items():
        if code in markets:
            for lead in rows.values():
                if lead["score"] >= 2:
                    _add_candidate(candidates, code, lead["title"], lead["url"], "")
    return candidates


def _add_candidate(candidates: dict, code: str, name: str, url: str, certificate: str) -> None:
    try:
        host = _origin(url).removeprefix("www.")
    except (ValueError, UnicodeError):
        return
    if host in {*CREATOR_SITES, "reddit.com", "facebook.com", "x.com", "wikipedia.org"}:
        return
    parsed = urlsplit(url)
    if _TRACKING_PATH.search(parsed.path):
        return
    url = urlunsplit(parsed._replace(query="", fragment=""))
    identity = f"{code}:{host}"
    if identity not in candidates:
        candidates[identity] = {"code": code, "host": host, "name": name, "url": url, "certificate": certificate}
    candidate = candidates[identity]
    if url not in candidate.setdefault("urls", []):
        candidate["urls"].append(url)


def check_candidate(candidate: dict, source: str, today: str) -> Record | None:
    code = candidate["code"]
    url = candidate["url"]
    web = PublicPublisherClient(url)
    parsed = urlsplit(url)
    home = urlunsplit((parsed.scheme, parsed.netloc, "/", "", ""))
    pending = list(dict.fromkeys([*candidate["urls"][:2], home]))
    resolved = set()
    proof = None
    market_url = candidate["certificate"]
    for _ in range(5):
        if not pending:
            break
        address = pending.pop(0)
        if address in resolved:
            continue
        resolved.add(address)
        page = web.read(address)
        if not page:
            continue
        actual, markup = page
        resolved.add(actual)
        if not market_url and market_evidence(markup, code):
            market_url = actual
        if not proof and (trigger := commission_trigger(markup)):
            proof = actual, trigger
        if proof and market_url:
            break
        pending.extend(link for link in proof_links(markup, actual)[:3] if link not in resolved and link not in pending)
    if not proof or not market_url:
        return None
    evidence_url, trigger = proof
    status = "Publisher identifies a paid referral relationship"
    basis = "QMRA-certified target market" if candidate["certificate"] else "Publisher-stated target market"
    host = candidate["host"]
    name = candidate["name"].strip()[:120]
    if not name or not candidate["certificate"]:
        # Display the publisher domain for search-derived leads: result titles can be individual articles.
        name = host
    return Record(
        key=f"{source}:publisher:{host}:{code}", source=source, jurisdiction=code, name=name,
        regulator="", active=True, status_detail=status, website=url,
        licence_type="No gambling licence recorded",
        extra={"vertical": "Affiliates", "igaming_category": "Affiliate", "affiliate_feed": "publisher_disclosure",
               "compensation": "Referral commission (model unspecified)", "jurisdiction_basis": basis,
               "role_evidence": f"{trigger}. Market evidence: {market_url}",
               "role_evidence_link": evidence_url, "market_evidence_link": market_url,
               "evidence_checked": today, "igaming_evidence_only": True},
    )


def verified_publishers(ctx, settings: dict, records: dict, source: str) -> dict[str, Record]:
    """Rotate publisher checks by market and retain prior evidence through transient outages."""
    state = load_state(ctx.data_dir)
    markets = targets(settings, ctx.allowed_jurisdictions, ctx.excluded_countries)
    counts = Counter(r.jurisdiction for r in records.values())
    known = {(r.jurisdiction, identifier)
             for r in records.values()
             for identifier in (publisher_host(r.website), norm_key(r.name)) if identifier}
    prior = {key: Record(**{k: v for k, v in row.items() if k in Record.__dataclass_fields__})
             for key, row in load_snapshot(ctx.data_dir, source).items()
             if row["jurisdiction"] in markets and (row.get("extra") or {}).get("affiliate_feed") == "publisher_disclosure"
             and (row["jurisdiction"], publisher_host(row.get("website", ""))) not in known
             and (row["jurisdiction"], norm_key(row["name"])) not in known}
    candidates = publisher_candidates(ctx, settings, state)
    for r in prior.values():
        _add_candidate(candidates, r.jurisdiction, r.name, r.website, "")
    checks = state.setdefault("publisher_checks", {})
    research = research_targets(settings, ctx.allowed_jurisdictions, ctx.excluded_countries)
    research_evidence = {key: value for key, value in state.get("research_evidence", {}).items()
                         if value["jurisdiction"] in research}
    for key, value in list(research_evidence.items()):
        if value["jurisdiction"] in markets:
            jurisdiction = value["jurisdiction"]
            if (jurisdiction, publisher_host(value["website"])) not in known:
                prior[key] = Record(**{k: v for k, v in value.items() if k in Record.__dataclass_fields__})
            del research_evidence[key]
    fresh_after = (date.fromisoformat(ctx.today) - timedelta(days=21)).isoformat()
    # Check a new candidate in each lower-coverage market before spending a second slot there.
    grouped = {}
    for key, candidate in sorted(candidates.items(), key=lambda item: checks.get(item[0], "")):
        code = candidate["code"]
        if (checks.get(key, "") > fresh_after or (code, candidate["host"]) in known
                or (code, norm_key(candidate["name"])) in known):
            continue
        grouped.setdefault(code, []).append((key, candidate))
    order = sorted(grouped, key=lambda code: (checks.get(grouped[code][0][0], ""), counts[code], code))
    work = {}
    for index in range(max(map(len, grouped.values()), default=0)):
        for code in order:
            if index < len(grouped[code]):
                key, candidate = grouped[code][index]
                work.setdefault(candidate["host"], (key, candidate))
    limit = int(settings.get("publisher_checks_per_run", 0))
    deadline = monotonic() + float(settings.get("publisher_minutes", 3)) * 60
    checked = confirmed = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        visits = list(work.values())[:max(0, limit)]
        for start in range(0, len(visits), 6):
            if monotonic() >= deadline:
                break
            batch = visits[start:start+6]
            futures = [pool.submit(check_candidate, row, source, ctx.today) for _, row in batch]
            for (key, _), future in zip(batch, futures):
                record = future.result()
                checks[key] = ctx.today
                checked += 1
                if record:
                    if record.jurisdiction in markets:
                        prior[record.key] = record
                    else:
                        research_evidence[record.key] = record.to_dict()
                    confirmed += 1
    state["research_evidence"] = research_evidence
    state["publisher_scan"] = {"checked": checked, "confirmed": confirmed, "candidates": len(candidates),
                               "last_run": ctx.today}
    save_state(ctx.data_dir, state)
    ctx.log.info("Affiliate publisher evidence: %d candidates, %d checked, %d paid-referral matches, %d retained",
                 len(candidates), checked, confirmed, len(prior))
    return prior
