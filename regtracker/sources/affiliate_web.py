"""Rotating, market-specific discovery of paid player-referral publishers."""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit

import requests

from ..countries import COUNTRY_NAMES
from ..model import norm_key
from .affiliate_search import PORTAL_QUEUE, publisher_host, qmra_market

SEARCH_URL = "https://api.tavily.com/search"
STATE = "state/affiliate_web.json"
QUERIES = {
    "en": ("sportsbook casino affiliate disclosure commission sign up",
           "independent betting comparison site or casino reviews how we make money",
           "sports betting tipster streamer creator referral code commission",
           "iGaming affiliate media publisher player acquisition revenue share CPA"),
    "de": ("Wettanbieter Casino Affiliate Offenlegung Provision Anmeldung",
           "unabhängiger Sportwetten Vergleich Online Casino Test so finanzieren wir uns",
           "Sportwetten Streamer Influencer Empfehlungslink Provision",
           "Glücksspiel Affiliate Verlag Spielervermittlung Revenue Share CPA"),
    "es": ("apuestas casino divulgación afiliados comisión registro",
           "comparador independiente casas apuestas casinos cómo ganamos dinero",
           "pronosticador tipster streamer apuestas código referido comisión",
           "afiliado apuestas medios captación jugadores comisión CPA"),
    "pt": ("apostas casino divulgação afiliados comissão cadastro registo",
           "comparador independente casas de apostas casinos como ganhamos dinheiro",
           "tipster streamer apostas código indicação comissão",
           "afiliado apostas editora captação jogadores CPA receita partilhada"),
    "fr": ("paris sportifs casino affiliation commission inscription",
           "comparateur indépendant paris sportifs comment sommes-nous rémunérés",
           "pronostiqueur streameur paris sportifs code parrainage commission",
           "affilié jeux d'argent média acquisition joueurs commission CPA"),
    "it": ("scommesse casinò informativa affiliazione commissione registrazione",
           "comparatore indipendente scommesse come guadagniamo",
           "pronostici tipster streamer scommesse link affiliazione commissione",
           "affiliato gioco online editore acquisizione giocatori revenue share CPA"),
    "nl": ("casino bookmakers affiliate verklaring commissie registratie",
           "onafhankelijke online casino vergelijker hoe verdienen wij geld",
           "sportweddenschappen tipster streamer verwijzingscode vergoeding",
           "gok affiliate uitgever spelers werven CPA omzetdeling"),
    "sv": ("casino spelbolag affiliatelänkar provision registrering",
           "oberoende casino odds jämförelse så tjänar vi pengar",
           "betting streamer tips hänvisningskod provision",
           "spel affiliate publicist spelarförvärv intäktsdelning CPA"),
    "da": ("casino bookmakere affiliate kommission registrering",
           "uafhængig casino odds sammenligning sådan tjener vi penge",
           "betting tipster streamer henvisningskode provision",
           "spil affiliate medie spilleranskaffelse revenue share CPA"),
    "no": ("casino bettingsider affiliate provisjon registrering",
           "uavhengig casino odds sammenligning slik tjener vi penger",
           "betting tipster streamer vervelenke provisjon",
           "spilleaffiliate utgiver spilleranskaffelse inntektsdeling CPA"),
    "fi": ("nettikasinot vedonlyönti kumppanuus provisio rekisteröityminen",
           "riippumaton kasino vedonlyönti vertailu miten ansaitsemme",
           "vedonlyöntivihjeet striimaaja suosittelukoodi provisio",
           "rahapelien affiliate julkaisija pelaajahankinta CPA"),
    "pl": ("bukmacher kasyno afiliacja prowizja rejestracja",
           "niezależne porównanie bukmacherów jak zarabiamy",
           "typy bukmacherskie streamer kod polecający prowizja",
           "afiliacja hazard wydawca pozyskiwanie graczy CPA"),
    "cs": ("sázkové kanceláře kasino affiliate provize registrace",
           "nezávislé porovnání sázkových kanceláří jak vyděláváme",
           "sázkové tipy streamer doporučovací kód provize",
           "hazard affiliate vydavatel získávání hráčů CPA"),
    "ro": ("cazinouri pariuri link afiliere comision înregistrare",
           "comparator independent case pariuri cum câștigăm bani",
           "tipster streamer pariuri cod recomandare comision",
           "afiliat jocuri noroc editor achiziție jucători CPA"),
    "el": ("στοιχηματικές καζίνο affiliate προμήθεια εγγραφή",
           "ανεξάρτητη σύγκριση στοιχηματικών εταιρειών πώς κερδίζουμε",
           "tipster streamer στοιχήματος κωδικός παραπομπής προμήθεια",
           "affiliate τυχερά παιχνίδια προσέλκυση παικτών CPA"),
}
SIGNALS = {
    "commission": re.compile(r"commiss|comisi|kommiss|provi[sz]|provisio|vergoeding|προμήθει|"
                             r"r[eé]mun[eé]r|compensa|revenue.share|intäktsdelning|CPA", re.I),
    "referral": re.compile(r"refer|referr|sign.up|register|registr|signup|affiliate link|"
                           r"inscri|cadastro|inscrip|aanmeld|parrain|παραπομπ|deposit", re.I),
    "gambling": re.compile(r"gambl|iGaming|betting|sportsbook|bookmak|casino|kasino|cazino|"
                           r"apuest|apostas|pariuri|scommess|wett|bukmach|στοιχ|vedonly", re.I),
}
PROGRAM = re.compile(r"become an affiliate|join our affiliate|our affiliate progra|"
                     r"devenir affilié|seja um afiliado|affiliate (tracking|software|platform)", re.I)
CREATOR_SITES = ("youtube.com", "twitch.tv", "tiktok.com", "kick.com")


def load_state(data_dir: Path) -> dict:
    try:
        return json.loads((data_dir / STATE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_state(data_dir: Path, state: dict) -> None:
    path = data_dir / STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def targets(settings: dict, allowed: set | None, excluded: set) -> dict[str, str]:
    return {code: language for code, language in settings.get("markets", {}).items()
            if code not in excluded and (allowed is None or code in allowed)}


def search_tasks(markets: dict[str, str]) -> list:
    tasks = []
    for index, domain in enumerate((None, None, None, None, *CREATOR_SITES)):
        for code, language in markets.items():
            family = 2 if domain else index
            query = QUERIES.get(language, QUERIES["en"])[family]
            tasks.append((code, index, language, f"{COUNTRY_NAMES.get(code, code)} {query}", domain))
    return tasks


def result_leads(results: list) -> dict:
    """Rank evidence for review. A result snippet never qualifies an affiliate."""
    leads = {}
    for result in results:
        if not isinstance(result, dict):
            continue
        url = str(result.get("url") or "").strip()
        try:
            parsed = urlsplit(url)
            identity = publisher_host(url)
        except ValueError:
            continue
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or not identity:
            continue
        title = unescape(re.sub(r"<[^>]*>", "", str(result.get("title") or "")))
        excerpt = re.sub(r"<[^>]*>", "", str(result.get("content") or ""))
        text = f"{title} {excerpt}"
        confidence = sum(bool(pattern.search(text)) for pattern in SIGNALS.values())
        if not SIGNALS["gambling"].search(text) or PROGRAM.search(text):
            continue
        lead = {"url": url.split("#", 1)[0], "title": title[:160], "score": confidence}
        if identity not in leads or confidence > leads[identity]["score"]:
            leads[identity] = lead
    return leads


def discover_web(ctx, settings: dict) -> None:
    """Search a bounded part of the query plan and retain results across runs."""
    state = load_state(ctx.data_dir)
    key = os.environ.get("TAVILY_API_KEY")
    if not key:
        state["provider"] = "Needs TAVILY_API_KEY"
        save_state(ctx.data_dir, state)
        return
    markets = targets(settings, ctx.allowed_jurisdictions, ctx.excluded_countries)
    tasks = search_tasks(markets)
    if not tasks:
        return
    # Least-recently-run work is scheduled first, with a fair first pass over all markets.
    checked = state.setdefault("queries", {})
    candidates = state.setdefault("markets", {})
    ordered = sorted(tasks, key=lambda item: checked.get(f"{item[0]}:{item[1]}", ""))
    state["provider"] = "Connected"
    for code, family, language, query, domain in ordered[:max(0, int(settings.get("queries_per_run", 24)))]:
        params = {"query": query, "language": language, "max_results": 20, "search_depth": "basic",
                  "safe_search": True}
        if domain:
            params["include_domains"] = [domain]
        try:
            response = ctx.session.post(SEARCH_URL, json=params, headers={"Authorization": f"Bearer {key}"},
                                        timeout=(4, 12), allow_redirects=False)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise ValueError("unexpected search response")
        except (requests.RequestException, ValueError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            state["provider"] = f"Search unavailable ({status or type(exc).__name__})"
            ctx.log.warning("Affiliate web search paused: %s", state["provider"])
            break
        market = candidates.setdefault(code, {})
        for identity, lead in result_leads(payload["results"]).items():
            previous = market.get(identity)
            if not previous or lead["score"] >= previous["score"]:
                market[identity] = {**lead, "query": f"{query} ({domain})" if domain else query, "found": ctx.today}
        # Keep the strongest evidence and recent discoveries in the review queue.
        cap = max(1, int(settings.get("leads_per_market", 300)))
        if len(market) > cap:
            candidates[code] = dict(sorted(market.items(), key=lambda kv: (
                kv[1]["score"], kv[1]["found"]), reverse=True)[:cap])
        checked[f"{code}:{family}"] = ctx.now or ctx.today
    save_state(ctx.data_dir, state)


def search_tabs(ctx, records: list, settings: dict) -> dict:
    state = load_state(ctx.data_dir)
    seen = {(r.get("jurisdiction"), publisher_host(r.get("website") or "")) for r in records
            if (r.get("extra") or {}).get("vertical") == "Affiliates"}
    qualified = Counter(r["jurisdiction"] for r in records
                        if (r.get("extra") or {}).get("vertical") == "Affiliates")
    coverage = [["Country / market", "Qualified entries", "Web leads to verify", "Search queries checked",
                 "Search queries planned", "Last web search (UTC)", "Web search status",
                 "Publisher directory leads to verify"]]
    review = [["Search market", "Candidate", "Evidence to inspect", "Research status", "Discovery query"]]
    allowed = targets(settings, ctx.allowed_jurisdictions, ctx.excluded_countries)
    portal_leads = _portal_leads(ctx, records, allowed)
    portal_counts = Counter(code for code, _, _ in portal_leads)
    for code in sorted(settings.get("markets", {}), key=lambda c: COUNTRY_NAMES.get(c, c)):
        name = COUNTRY_NAMES.get(code, code)
        if code not in allowed:
            coverage.append([name, qualified[code], 0, 0, 0, "", "Outside the tracker’s current jurisdiction scope", 0])
            continue
        leads = [(identity, r) for identity, r in state.get("markets", {}).get(code, {}).items()
                 if (code, identity) not in seen]
        checks = [date for task, date in state.get("queries", {}).items() if task.startswith(code + ":")]
        coverage.append([name, qualified[code], len(leads), len(checks), len(search_tasks({code: allowed[code]})),
                         max(checks, default=""),
                         state.get("provider", "Awaiting first search"), portal_counts[code]])
        for _, lead in sorted(leads, key=lambda item: (-item[1]["score"], item[0])):
            review.append([name, lead["title"], lead["url"],
                           "Check paid referral evidence" if lead["score"] == 3 else "Check business role",
                           lead["query"]])
    _append_directory_leads(ctx, records, review, allowed)
    review.extend([COUNTRY_NAMES.get(code, "Market to verify"), name, listing,
                   "Check paid referral and market evidence", "iGaming Industry publisher directory"]
                  for code, name, listing in portal_leads)
    return {"Affiliate search coverage": coverage, "Affiliate leads": review}


def _portal_leads(ctx, records, allowed):
    try:
        candidates = json.loads((ctx.data_dir / "debug" / PORTAL_QUEUE).read_text())
    except (OSError, ValueError):
        return []
    known = {(row["jurisdiction"], identity)
             for row in records if (row.get("extra") or {}).get("vertical") == "Affiliates"
             for identity in (publisher_host(row.get("website") or ""), norm_key(row["name"]))
             if identity}
    leads = []
    for row in candidates:
        for code in row["markets"] or [""]:
            if code and code not in allowed:
                continue
            if (code, row["domain"]) in known or (code, norm_key(row["name"])) in known:
                continue
            leads.append((code, row["name"], row["listing"]))
    return leads


def _append_directory_leads(ctx, records: list, review: list, allowed: dict) -> None:
    checked_urls = {(r.get("extra") or {}).get("role_evidence_link") for r in records}
    american = {norm_key(r["name"]) for r in records if r.get("jurisdiction") == "US"
                and (r.get("extra") or {}).get("vertical") == "Affiliates"}
    sources = [
        ("qmra_affiliate_leads.json", "", "QMRA"),
        ("kva_affiliate_leads.json", "NL", "KVA"),
        ("pa_affiliate_candidates.json", "US", "Pennsylvania vendor report"),
    ]
    for filename, code, source in sources:
        if code and code not in allowed:
            continue
        try:
            candidates = json.loads((ctx.data_dir / "debug" / filename).read_text())
        except (OSError, ValueError):
            continue
        for row in candidates:
            link = row.get("listing") or row.get("source")
            if not link or (code != "US" and link in checked_urls):
                continue
            if code == "US" and norm_key(row["name"]) in american:
                continue
            market = qmra_market(link) if source == "QMRA" else code
            if market and market not in allowed:
                continue
            name = row.get("name") or urlsplit(link).path.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
            review.append([COUNTRY_NAMES.get(market, "Market to verify"), name, link,
                           "Check paid referral evidence", source])
