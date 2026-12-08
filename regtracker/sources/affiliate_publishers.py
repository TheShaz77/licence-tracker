"""Verify paid referrals on publisher pages found by the affiliate search."""
from __future__ import annotations

import html
import json
import re
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path
from time import monotonic
from urllib.parse import urljoin, urlsplit, urlunsplit

from ..countries import COUNTRY_NAMES
from ..model import Record, norm_key
from ..store import load_snapshot
from .affiliate_public_http import PublicPublisherClient, _origin
from .affiliate_search import AFFPAPA_QUEUE, PORTAL_QUEUE, _LINKS, _visible, publisher_host
from .affiliate_web import CREATOR_SITES, load_state, pending_audience_reviews, referral_url, research_targets, save_state, targets

_TRIGGER = r"register|sign[ -]?up|(?:open|create).{0,12}account|place (?:a |their )?bets?\b|join (?:a|an|the|our partner) (?:sportsbook|casino)|deposit|registr|inscri|cadast|tallet|rekister|aanmeld"
_LINK = r"\blinks?\b|länkar|lenk|länk|nuor|enlace|liens?|pautas?|verwijz"
_OPERATOR = r"bookmak|sportsbook|betting operator|gambling operator|casino|kasino|cazino|spelbolag|spillselskap|wettanbiet|apuest|apostas|scommess|pariuri"
_PAY = re.compile(
    r"\bwe\s+(?:(?:may|might|can|will|also|sometimes|typically)\s+)*(?:earn|receive|get|are paid)\b"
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


def commission_trigger(markup: str) -> str:
    """Require a first-party payment, a player action, a referral link and a gambling partner."""
    markup = _IGNORED.sub("", markup)
    if _NEGATIVE.search(_visible(markup)):
        return ""
    blocks = [_visible(value) for value in _BLOCK.findall(markup)]
    for index, block in enumerate(blocks):
        if (len(block) > 650 or not _PAY.search(block)
                or re.search(r"\b(?:no|zero|without) (?:a |any )?(?:commission|compensation)|non.commission", block, re.I)):
            continue
        # Require the action and the referral mechanism together. Adjacent disclosure
        # paragraphs may explain how the commission mentioned by the publisher arises.
        for other in (block, *blocks[max(0, index - 1):index], *blocks[index + 1:index + 2]):
            detail = block if other == block else block + " " + other
            if len(detail) > 1200 or re.search(r"retail|amazon|merchandise|flat.fee|not (?:paid|compensated)", detail, re.I):
                continue
            if (re.search(_TRIGGER, other, re.I) and re.search(_LINK, other, re.I)
                    and re.search(_OPERATOR, detail, re.I)):
                return "Commission on qualifying player actions through referral links"
    return ""


_AUDIENCE = r"players|readers|bettors|residents|users|spelare|spillere|Spieler|jugadores|jogadores|joueurs|giocatori|graczy"
_RESTRICTED = re.compile(r"\b(?:unavailable|blocked|prohibited|excluded|outside|ineligible|restricted|"
                         r"except|cannot|illegal|GDPR|CCPA|helpline|BetGuard|ConnexOntario|counselling|counseling)\b"
                         r"|(?:do|does|can|are|is) not|not (?:for|available|accepted|eligible|permitted|allowed)"
                         r"|(?:accepts?|allows?)\s+.{0,40}(?:players|residents)\s*:|privacy rights|withdrawal of consent", re.I)
_REGION = {"US": ("New Jersey", "Pennsylvania", "Michigan", "Connecticut", "West Virginia"),
           "CA": ("Ontario",)}
_COUNTRY_LABELS = {"US": ("USA", "US", "United States"), "CA": ("Canada",)}
_LOCALE_LABELS = {(country.casefold(), region.casefold()): code
                  for code, regions in _REGION.items() for region in regions for country in _COUNTRY_LABELS[code]}


@lru_cache(maxsize=4)
def _audience_patterns(codes):
    places = {}
    for code in codes:
        name = re.escape(COUNTRY_NAMES[code])
        places[code] = "|".join((name, *_MARKET_WORDS.get(code, ()), *_REGION.get(code, ())))
    # Long names first so "New Jersey" is consumed before a search can match "Jersey".
    groups = "|".join(f"(?P<{code}>{places[code]})" for code in sorted(places, key=lambda c: -len(places[c])))
    return (re.compile(rf"\b(?:{groups})\s+(?:{_AUDIENCE})\b", re.I),
            re.compile(rf"\b(?:{_AUDIENCE})\s+(?:in|from|based in|en|em|i|z|de)\s+(?:{groups})\b", re.I))


def audience_markets(markup, codes, url=""):
    clean = _IGNORED.sub("", markup)
    matches = {}
    if re.search(r"privacy|data-protection|responsible-gam|safer-gam|cookie-policy", urlsplit(url).path, re.I):
        return matches
    heading = re.search(r"<h1\b[^>]*>(.*?)</h1>", clean, re.S | re.I)
    if heading:
        title = _visible(heading[1])
        if not _RESTRICTED.search(title):
            for code in codes:
                places = "|".join((re.escape(COUNTRY_NAMES[code]), *_MARKET_WORDS.get(code, ()), *_REGION.get(code, ())))
                if re.search(rf"\bbest (?:{places}) (?:online |sports )?(?:betting sites|casinos|sportsbooks)\b"
                             rf"|\bbest (?:online |sports )?(?:betting sites|casinos|sportsbooks) in (?:{places})\b", title, re.I):
                    matches[code] = title[:200]
    for _, label in _LINKS.findall(clean):
        text = _visible(label)
        parts = re.split(r"\s*[-–—:/|]\s*", text.casefold(), maxsplit=1)
        code = _LOCALE_LABELS.get(tuple(parts))
        if code and code in codes:
            matches[code] = text
    if not codes:
        return matches
    clean = re.sub(r"<footer\b[^>]*>.*?</footer>", " ", clean, flags=re.S | re.I)
    patterns = _audience_patterns(tuple(sorted(codes)))
    # Bound the context by HTML block as well as sentence, so navigation is not
    # joined to editorial copy or to the next jurisdiction's restrictions.
    for part in re.split(r"</(?:p|li|h[1-6]|div|section)>", clean, flags=re.I):
        for sentence in re.split(r"(?<=[.!?])\s+", _visible(part)):
            if len(sentence) > 600 or _RESTRICTED.search(sentence):
                continue
            for pattern in patterns:
                for hit in pattern.finditer(sentence):
                    if hit.lastgroup == "JE" and re.search(r"New\s+$", sentence[:hit.start()], re.I):
                        continue
                    matches.setdefault(hit.lastgroup, hit.group())
    return matches


def market_evidence(markup: str, code: str) -> bool:
    return code in audience_markets(markup, {code})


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
        if referral_url(url):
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


def publisher_candidates(ctx, settings, state, replay):
    markets = research_targets(settings, ctx.allowed_jurisdictions, ctx.excluded_countries)
    sites = {}
    def add(code, url, name="", certificate=""):
        try:
            host = _origin(url).removeprefix("www.")
        except (ValueError, UnicodeError):
            return
        if code not in markets or host in {*CREATOR_SITES, "reddit.com", "wikipedia.org"}:
            return
        parsed = urlsplit(url)
        if referral_url(url):
            return
        url = urlunsplit(parsed._replace(query="", fragment=""))
        site = sites.setdefault(host, {"host": host, "urls": [], "hints": set(), "certificates": {}})
        site["hints"].add(code)
        if url not in site["urls"]:
            site["urls"].append(url)
        if certificate:
            site["certificates"][code] = (name, certificate)

    for code, rows in state.get("markets", {}).items():
        for lead in rows.values():
            add(code, lead["url"])
    saved_hosts = set(sites)
    for filename, certified in (("qmra_affiliate_leads.json", True), (PORTAL_QUEUE, False), (AFFPAPA_QUEUE, False)):
        for row in _read_queue(ctx.data_dir, filename):
            if row.get("website"):
                for code in row.get("markets", []):
                    add(code, row["website"], row["name"], row["listing"] if certified else "")
    return {host: s for host, s in sites.items() if not replay or host in saved_hosts}


def assess_publisher(site, codes, today):
    seeds = sorted(site["urls"], key=lambda url: not _STRONG_PATH.search(url))
    parsed = urlsplit(seeds[0])
    pending = list(dict.fromkeys([*seeds, urlunsplit((parsed.scheme, parsed.netloc, "/", "", ""))]))
    read = set()
    role_url = ""
    markets = {code: {"url": cert, "basis": "QMRA-certified target market", "text": "", "name": name}
               for code, (name, cert) in site["certificates"].items()}
    pages = 0
    web = PublicPublisherClient(seeds[0])
    for _ in range(len(pending) + 4):
        if not pending:
            break
        address = pending.pop(0)
        if address in read:
            continue
        read.add(address)
        page = web.read(address)
        if not page:
            continue
        actual, markup = page
        read.add(actual)
        pages += 1
        if not role_url and commission_trigger(markup):
            role_url = actual
        for code, text in audience_markets(markup, codes, actual).items():
            markets.setdefault(code, {"url": actual, "basis": "Publisher-stated target market",
                                      "text": text, "name": ""})
        if not role_url or not markets:
            pending.extend(link for link in proof_links(markup, actual)[:3] if link not in read and link not in pending)
    if not pages:
        status = "Publisher pages unavailable"
    elif not role_url:
        status = "Paid player referral evidence unconfirmed"
    elif not markets:
        status = "Paid referrals verified; target market unconfirmed"
    else:
        status = "Paid referrals and target market verified"
    return {"checked": today, "audience_version": 2, "pages_read": pages, "status": status, "role_url": role_url, "markets": markets}


def verified_publishers(ctx, settings: dict, records: dict, source: str) -> dict[str, Record]:
    """Review a publisher once and publish each independently supported, eligible market."""
    state = load_state(ctx.data_dir)
    replay = bool(state.get("markets")) and not state.get("saved_publisher_replay")
    upgrades = pending_audience_reviews(state)
    sites = publisher_candidates(ctx, settings, state, replay)
    research = research_targets(settings, ctx.allowed_jurisdictions, ctx.excluded_countries)
    publishing = targets(settings, ctx.allowed_jurisdictions, ctx.excluded_countries)
    known = {(r.jurisdiction, identifier) for r in records.values()
             for identifier in (publisher_host(r.website), norm_key(r.name)) if identifier}
    prior = {**state.get("research_evidence", {}), **load_snapshot(ctx.data_dir, source)}
    evidence = {k: row for k, row in prior.items()
                if row["jurisdiction"] in research and row.get("extra", {}).get("affiliate_feed") == "publisher_disclosure"}
    assessments = state.setdefault("publisher_assessments", {})
    checks = state.setdefault("publisher_checks", {})
    fresh_after = (date.fromisoformat(ctx.today) - timedelta(days=21)).isoformat()
    visits = sorted(sites, key=lambda host: assessments.get(host, {}).get("checked", ""))
    if replay:
        visits = [host for host in visits if host not in assessments or host in upgrades]
    elif upgrades:
        visits = [host for host in visits if host in upgrades]
    else:
        visits = [host for host in visits if assessments.get(host, {}).get("checked", "") <= fresh_after]
        visits = visits[:int(settings.get("publisher_checks_per_run", 60))]
    # Leave time for the rest of the source inside its 12-minute workflow limit.
    minutes = 7 if replay else float(settings.get("publisher_minutes", 3))
    deadline = monotonic() + minutes * 60
    checked = confirmed = 0
    workers = 12 if replay else 6
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(visits), workers * 2):
            if monotonic() >= deadline:
                break
            batch = visits[start:start + workers * 2]
            jobs = {pool.submit(assess_publisher, sites[h], research, ctx.today): h for h in batch}
            for job in as_completed(jobs):
                host = jobs[job]
                result = job.result()
                result["website"] = sites[host]["urls"][0]
                assessments[host] = result
                checked += 1
                confirmed += len(result["markets"]) if result["role_url"] else 0
                for hint in sites[host]["hints"]:
                    checks[f"{hint}:{host}"] = ctx.today
            save_state(ctx.data_dir, state)
            ctx.log.info("Affiliate publisher checks saved: %d of %d pending sites", checked, len(visits))

    # Reconstruct matches from completed checks, including batches saved by a previous run.
    # Earlier audience matches could come from privacy or help notices. Rebuild
    # this verifier's rows from checked evidence while preserving older curated records.
    evidence = {key: row for key, row in evidence.items()
                if "market_evidence" not in row["extra"] or row["extra"].get("audience_version") == 2}
    for host, result in assessments.items():
        if not result["role_url"] or result.get("audience_version") != 2:
            continue
        for code, market in result["markets"].items():
            if code not in research:
                continue
            key = f"{source}:publisher:{host}:{code}"
            previous = evidence.get(key, {})
            name = market["name"] or previous.get("name") or host
            row = Record(key=key, source=source, jurisdiction=code, name=name, regulator="", active=True,
                         status_detail="Publisher identifies a paid referral relationship",
                         website=result.get("website") or f"https://{host}/", licence_type="No gambling licence recorded",
                         extra={"vertical": "Affiliates", "igaming_category": "Affiliate",
                                "affiliate_feed": "publisher_disclosure", "compensation": "Referral commission (model unspecified)",
                                "jurisdiction_basis": market["basis"], "role_evidence": "Commission on qualifying player referrals",
                                "role_evidence_link": result["role_url"], "market_evidence_link": market["url"],
                                "market_evidence": market["text"], "audience_version": 2, "evidence_checked": result["checked"], "igaming_evidence_only": True})
            evidence[key] = row.to_dict()
    published, research_only = {}, {}
    for key, row in evidence.items():
        code = row["jurisdiction"]
        if (code, publisher_host(row["website"])) in known or (code, norm_key(row["name"])) in known:
            continue
        if code in publishing:
            published[key] = Record(**{k: v for k, v in row.items() if k in Record.__dataclass_fields__})
        else:
            research_only[key] = row
    state["research_evidence"] = research_only
    if replay and sites.keys() <= assessments.keys():
        state["saved_publisher_replay"] = ctx.today
    state["publisher_scan"] = {"checked": checked, "confirmed": confirmed, "candidates": len(sites), "last_run": ctx.today}
    save_state(ctx.data_dir, state)
    ctx.log.info("Affiliate publisher evidence: %d sites checked, %d evidenced market matches", checked, confirmed)
    return published
