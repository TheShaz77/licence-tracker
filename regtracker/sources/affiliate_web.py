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
from .affiliate_search import AFFPAPA_QUEUE, PORTAL_QUEUE, publisher_host, qmra_market

SEARCH_URL = "https://api.tavily.com/search"
TAVILY_MONTHLY_LIMIT = 1000
BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
STATE = "state/affiliate_web.json"
_REFERRAL_PATH = re.compile(r"/(?:go|out|visit|click|redirect|r|track|signup|register)(?:/|$)", re.I)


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
                           r"apuest|apostas|pariuri|scommess|wett|bukmach|στοιχ|vedonly|"
                           r"博彩|베팅|مراهن|พนัน|pertaruhan|taruhan|bahis|букмейк|"
                           r"kladionic|fogadás|lažyb|likmj|stávk|stavnic|kihlveo", re.I),
}
PROGRAM = re.compile(r"become an affiliate|join our affiliate|our affiliate progra|"
                     r"devenir affilié|seja um afiliado|affiliate (tracking|software|platform)", re.I)
CREATOR_SITES = ("youtube.com", "twitch.tv", "tiktok.com", "kick.com", "instagram.com", "facebook.com", "x.com")
SECONDARY_LANGUAGES = {"BE": ("fr", "de"), "CA": ("fr",), "CH": ("fr", "it"),
                       "CW": ("nl", "es"), "FI": ("sv",), "LU": ("fr", "de"), "MU": ("en",)}
LANGUAGE_MARKETS = {
    "es": "BO CR DO EC GT HN MX PY SV UY",
    "pt": "AO CV GW MZ ST",
    "fr": "BJ BF CD CG CI CM DJ GA GN MC MG MU SN TG",
    "nl": "AW BQ SX", "de": "LI", "ar": "AE BH DZ EG KW OM QA SA",
    "zh": "CN HK MO TW", "ko": "KR", "ms": "BN MY", "id": "ID", "th": "TH",
    "tr": "TR", "uk": "UA", "bg": "BG", "hr": "HR", "hu": "HU", "lt": "LT",
    "lv": "LV", "sk": "SK", "sl": "SI", "sr": "RS ME BA", "et": "EE",
}
LOCAL_DISCLOSURE = {
    "ar": "موقع مقارنة مراهنات القمار إفصاح عمولة التسجيل إحالة",
    "zh": "博彩 体育博彩 比较 佣金 联盟链接 注册 披露",
    "ko": "스포츠 베팅 사이트 비교 제휴 링크 수수료 가입 공개",
    "ms": "perbandingan kasino pertaruhan pendedahan komisen pautan daftar",
    "id": "perbandingan taruhan kasino pengungkapan komisi tautan afiliasi daftar",
    "th": "เว็บไซต์เปรียบเทียบพนันกีฬา คาสิโน เปิดเผยค่าคอมมิชชั่น ลิงก์สมัครสมาชิก",
    "tr": "bahis sitesi karşılaştırma satış ortaklığı komisyon kayıt açıklama",
    "bg": "сравнение букмейкъри казино партньорски линкове комисиона регистрация",
    "hr": "usporedba kladionice provizija partnerska poveznica registracija",
    "hu": "sportfogadás kaszinó összehasonlítás affiliate jutalék regisztráció",
    "lt": "lažybų kazino palyginimas partnerių nuorodos komisiniai registracija",
    "lv": "sporta likmju kazino salīdzinājums partneru saites komisija reģistrācija",
    "sk": "porovnanie stávkových kancelárií provízia partnerské odkazy registrácia",
    "sl": "primerjava stavnic partnerske povezave provizija registracija",
    "sr": "poređenje kladionica affiliate provizija registracija",
    "et": "kihlveokontorite võrdlus kasiino partnerlink komisjon registreerimine",
}


def referral_url(url: str) -> bool:
    return bool(_REFERRAL_PATH.search(urlsplit(url).path))


def configured_markets(settings: dict, allowed: set | None) -> dict[str, str]:
    markets = dict(settings.get("markets", {}))
    if settings.get("expand_existing_markets"):
        locales = {code: lang for lang, codes in LANGUAGE_MARKETS.items() for code in codes.split()}
        markets.update({code: locales.get(code, "en") for code in sorted(
            set(COUNTRY_NAMES) if allowed is None else allowed & COUNTRY_NAMES.keys()) if code not in markets})
    return markets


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
    return {code: language for code, language in configured_markets(settings, allowed).items()
            if code not in excluded and (allowed is None or code in allowed)}


def research_targets(settings: dict, allowed: set | None, excluded: set) -> dict[str, str]:
    research_scope = None if settings.get("search_all_markets") else allowed
    return targets(settings, research_scope, excluded)


def search_tasks(markets: dict[str, str], deep: bool = False) -> list:
    tasks = []
    for index, domain in enumerate((None, None, None, None, *CREATOR_SITES)):
        for code, language in markets.items():
            family = 2 if domain else index
            query = QUERIES.get(language, QUERIES["en"])[family]
            if language in LOCAL_DISCLOSURE and index == 0:
                query = LOCAL_DISCLOSURE[language]
            tasks.append((code, index, language, f"{COUNTRY_NAMES.get(code, code)} {query}", domain))
    if deep:
        expanded = (
            "casino sportsbook editorial policy affiliate commission player registrations",
            "betting odds comparison how we make money bookmaker affiliate signup",
            "sports betting affiliate publisher media network CPA player acquisition case study",
            "gambling websites owned by affiliate publisher acquisition new depositing customers",
            "casino streamer tipster disclosure earn commission if you sign up promo code",
            "sportsbook media partner player referral revenue share affiliate disclosure",
            "casino affiliate publisher company registered office headquarters iGaming brands",
        )
        for index, query in enumerate(expanded, start=20):
            for code in markets:
                tasks.append((code, index, "en", f"{COUNTRY_NAMES.get(code, code)} {query}", None))
        for code, lang in markets.items():
            if lang != "en":
                for index, query in enumerate(QUERIES["en"], start=40):
                    tasks.append((code, index, "en", f"{COUNTRY_NAMES.get(code, code)} {query}", None))
            for index, secondary in enumerate(SECONDARY_LANGUAGES.get(code, ()), start=50):
                query = QUERIES[secondary][0]
                tasks.append((code, index, secondary, f"{COUNTRY_NAMES.get(code, code)} {query}", None))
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
        if PROGRAM.search(text) or not SIGNALS["gambling"].search(text):
            continue
        lead = {"url": url.split("#", 1)[0], "title": title[:160], "score": confidence}
        if identity not in leads or confidence > leads[identity]["score"]:
            leads[identity] = lead
    return leads


def _tavily_budget(ctx, key: str, state: dict) -> dict:
    reply = ctx.session.get("https://api.tavily.com/usage", headers={"Authorization": f"Bearer {key}"},
                            timeout=(4, 12), allow_redirects=False)
    reply.raise_for_status()
    payload = reply.json()
    account = payload.get("account") if isinstance(payload, dict) else None
    if not isinstance(account, dict):
        raise ValueError("Missing Tavily account usage")
    used, included, paygo = (account.get(field) for field in ("plan_usage", "plan_limit", "paygo_usage"))
    if (type(used) is not int or type(included) is not int or min(used, included) < 0
            or "paygo_usage" not in account or (paygo is not None and (type(paygo) is not int or paygo < 0))):
        raise ValueError("Unknown Tavily monthly usage")
    month = ctx.today[:7]
    previous = state.get("tavily_budget", {})
    usage = used + (paygo or 0)
    reserved = max(usage, previous["reserved"]) if previous.get("month") == month else usage
    # Stay within both the user's ceiling and the included plan credits.
    budget = {"month": month, "account_usage_at_start": usage, "reserved": reserved,
              "limit": min(TAVILY_MONTHLY_LIMIT, included)}
    state["tavily_budget"] = budget
    ctx.log.info("Tavily monthly credits before search: account usage %d, reserved %d, ceiling %d",
                 usage, reserved, budget["limit"])
    return budget


def _search(ctx, provider: str, key: str, query: str, language: str, domain: str | None, page: int) -> list:
    if provider == "Brave":
        terms = f"{query} site:{domain}" if domain else query
        reply = ctx.session.get(
            BRAVE_URL, params={"q": terms, "country": "ALL", "search_lang": language, "count": 20,
                               "offset": page, "safesearch": "moderate", "result_filter": "web"},
            headers={"X-Subscription-Token": key}, timeout=(4, 12), allow_redirects=False,
        )
        reply.raise_for_status()
        payload = reply.json()
        web = payload.get("web", {}) if isinstance(payload, dict) else None
        results = web.get("results", []) if isinstance(web, dict) else None
        if isinstance(results, list):
            return [{**item, "content": item.get("description", "")} for item in results if isinstance(item, dict)]
    else:
        params = {"query": query, "max_results": 20, "search_depth": "basic", "auto_parameters": False}
        if domain:
            params["include_domains"] = [domain]
        reply = ctx.session.post(SEARCH_URL, json=params, headers={"Authorization": f"Bearer {key}"},
                                 timeout=(4, 12), allow_redirects=False)
        reply.raise_for_status()
        payload = reply.json()
        if isinstance(payload, dict) and isinstance(payload.get("results"), list):
            return payload["results"]
    raise ValueError("unexpected search response")


def pending_audience_reviews(state):
    return {host for host, result in state.get("publisher_assessments", {}).items()
            if result.get("role_url") and result.get("audience_version", 1) < 2}


def discover_web(ctx, settings: dict) -> None:
    """Search a bounded part of the query plan and retain results across runs."""
    state = load_state(ctx.data_dir)
    if (settings.get("publisher_checks_per_run") and
            ((state.get("markets") and not state.get("saved_publisher_replay")) or pending_audience_reviews(state))):
        ctx.log.info("Rechecking saved affiliate leads with the new verifier; skipping paid search")
        return
    providers = {name: key for name, env in (("Brave", "BRAVE_SEARCH_API_KEY"), ("Tavily", "TAVILY_API_KEY"))
                 if (key := os.environ.get(env))}
    if not providers:
        state["provider"] = "Publisher sources only (web search key absent)"
        save_state(ctx.data_dir, state)
        return
    markets = research_targets(settings, ctx.allowed_jurisdictions, ctx.excluded_countries)
    tasks = search_tasks(markets, bool(settings.get("expand_existing_markets")))
    if not tasks:
        return
    # Least-recently-run work is scheduled first, with a fair first pass over all markets.
    checked = state.setdefault("queries", {})
    candidates = state.setdefault("markets", {})
    ordered = sorted(tasks, key=lambda item: checked.get(f"{item[0]}:{item[1]}", ""))
    state["provider"] = "Connected: " + " / ".join(providers)
    failures = {}
    successful = set()
    budget = None
    if "Brave" in providers:
        page_checks = state.setdefault("result_pages", {})
    else:
        page_checks = {}
    for code, family, language, query, domain in ordered[:max(0, int(settings.get("queries_per_run", 24)))]:
        task = f"{code}:{family}"
        results = None
        for provider, key in providers.items():
            if provider in failures:
                continue
            page = page_checks.get(task, 0) if provider == "Brave" else 0
            try:
                if provider == "Tavily":
                    if budget is None:
                        budget = _tavily_budget(ctx, key, state)
                    if budget["reserved"] >= budget["limit"]:
                        failures[provider] = "monthly credit limit reached"
                        continue
                    # A timeout can still be billed. Reserve one basic search before sending it.
                    budget["reserved"] += 1
                    save_state(ctx.data_dir, state)
                results = _search(ctx, provider, key, query, language, domain, page)
            except (requests.RequestException, ValueError) as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                failures[provider] = status or type(exc).__name__
                continue
            successful.add(provider)
            if provider == "Brave":
                page_checks[task] = (page + 1) % 3 if len(results) == 20 else 0
            break
        if results is None:
            break
        market = candidates.setdefault(code, {})
        for identity, lead in result_leads(results).items():
            previous = market.get(identity)
            if not previous or lead["score"] >= previous["score"]:
                market[identity] = {**lead, "query": f"{query} ({domain})" if domain else query, "found": ctx.today}
        # Keep the strongest evidence and recent discoveries in the review queue.
        cap = max(1, int(settings.get("leads_per_market", 300)))
        if len(market) > cap:
            candidates[code] = dict(sorted(market.items(), key=lambda kv: (
                kv[1]["score"], kv[1]["found"]), reverse=True)[:cap])
        checked[f"{code}:{family}"] = ctx.now or ctx.today
    if failures:
        detail = ", ".join(f"{name}: {error}" for name, error in failures.items())
        state["provider"] = (f"Search available: {' / '.join(sorted(successful))}; {detail}" if successful
                             else f"Search unavailable ({next(iter(failures.values()))})")
        ctx.log.warning("Affiliate search provider issue: %s", detail)
    save_state(ctx.data_dir, state)


def search_tabs(ctx, records: list, settings: dict) -> dict:
    state = load_state(ctx.data_dir)
    seen = {(r.get("jurisdiction"), publisher_host(r.get("website") or "")) for r in records
            if (r.get("extra") or {}).get("vertical") == "Affiliates"}
    qualified = Counter(r["jurisdiction"] for r in records
                        if (r.get("extra") or {}).get("vertical") == "Affiliates")
    coverage = [["Country / market", "Qualified entries", "Web leads to verify", "Search queries checked",
                 "Search queries planned", "Last web search (UTC)", "Web search status",
                 "Publisher directory leads to verify", "Publisher sites checked", "Publishing scope"]]
    review = [["Search market", "Candidate", "Evidence to inspect", "Research status", "Discovery query"]]
    allowed = research_targets(settings, ctx.allowed_jurisdictions, ctx.excluded_countries)
    publishing = targets(settings, ctx.allowed_jurisdictions, ctx.excluded_countries)
    portal_leads = _portal_leads(ctx, records, allowed)
    portal_counts = Counter(code for code, _, _, _ in portal_leads)
    for code in sorted(allowed, key=lambda c: COUNTRY_NAMES.get(c, c)):
        name = COUNTRY_NAMES.get(code, code)
        leads = [(identity, r) for identity, r in state.get("markets", {}).get(code, {}).items()
                 if (code, identity) not in seen]
        checks = [date for task, date in state.get("queries", {}).items() if task.startswith(code + ":")]
        planned = search_tasks({code: allowed[code]}, bool(settings.get("expand_existing_markets")))
        coverage.append([name, qualified[code], len(leads), len(checks), len(planned),
                         max(checks, default=""),
                         state.get("provider", "Awaiting first search"), portal_counts[code],
                         sum(key.startswith(code + ":") for key in state.get("publisher_checks", {})),
                         "Eligible for publication" if code in publishing else "Research only"])
        for identity, lead in sorted(leads, key=lambda item: (-item[1]["score"], item[0])):
            assessment = state.get("publisher_assessments", {}).get(identity, {})
            status = assessment.get("status", "Awaiting publisher check")
            if not assessment and ("/" in identity or referral_url(lead["url"])):
                status = "Manual review required"
            markets = assessment.get("markets", {})
            if assessment.get("role_url") and markets:
                status = "Paid referrals verified for " + ", ".join(COUNTRY_NAMES[c] for c in sorted(markets))
                if code not in markets:
                    status += ". Search market unconfirmed."
            review.append([name, lead["title"], assessment.get("role_url") or lead["url"], status, lead["query"]])
    _append_directory_leads(ctx, records, review, allowed)
    review.extend([COUNTRY_NAMES.get(code, "Market to verify"), name, listing,
                   "Check paid referral and market evidence", source]
                  for code, name, listing, source in portal_leads)
    for row in state.get("research_evidence", {}).values():
        if row["jurisdiction"] in allowed and row["jurisdiction"] not in publishing:
            review.append([COUNTRY_NAMES[row["jurisdiction"]], row["name"], row["extra"]["role_evidence_link"],
                           "Paid referral evidence found in research-only market", row["extra"]["role_evidence"]])
    return {"Affiliate search coverage": coverage, "Affiliate leads": review}


def _portal_leads(ctx, records, allowed):
    known = {(row["jurisdiction"], identity)
             for row in records if (row.get("extra") or {}).get("vertical") == "Affiliates"
             for identity in (publisher_host(row.get("website") or ""), norm_key(row["name"]))
             if identity}
    leads = []
    seen = set()
    for file, source in ((PORTAL_QUEUE, "iGaming Industry"), (AFFPAPA_QUEUE, "AffPapa")):
        try:
            candidates = json.loads((ctx.data_dir / "debug" / file).read_text())
        except (OSError, ValueError):
            continue
        for row in candidates:
            for code in row["markets"] or [""]:
                domain, name = row["domain"], row["name"]
                identity = (code, domain or norm_key(name))
                if code and code not in allowed:
                    continue
                if identity in known or (code, norm_key(name)) in known or identity in seen:
                    continue
                seen.add(identity)
                leads.append((code, name, row["listing"], source + " publisher directory"))
    return leads


def _append_directory_leads(ctx, records: list, review: list, allowed: dict) -> None:
    checked_urls = {(r.get("extra") or {}).get(field) for r in records
                    for field in ("role_evidence_link", "market_evidence_link")}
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
