"""Discover publisher leads from public affiliate-only directories."""
from __future__ import annotations

from datetime import date, timedelta
import json
import re
from html import unescape
from urllib.parse import urljoin, urlsplit

from ..http import RateLimiter, crawl_delay, robots_allowed
from ..countries import COUNTRY_NAMES
from ..model import Record, norm_key
from ..store import load_snapshot
from .national import decode_bytes

DIRECTORIES = {
    "qmra": ("https://qmra.eu/members/affiliates/", "View QMRA Certificate"),
    "kva": ("https://kva.nl/leden/kva-affiliate-leden/", "Bekijk KVA Certificaat"),
}
_LINKS = re.compile(r"""<a\b[^>]*\bhref\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", re.I | re.S)
_HEADING = re.compile(r"<h[12]\b[^>]*>(.*?)</h[12]>", re.I | re.S)
_KVA_CODE = "https://kva.nl/wp-content/uploads/2026/03/KVA-Code-Versie-2026-1.pdf#page=5"
PORTALS = "https://igamingindustry.org/portals/"
PORTAL_QUEUE = "publisher_portal_leads.json"
AFFPAPA = "https://affpapa.com/best-igaming-affiliates/"
AFFPAPA_QUEUE = "affpapa_publisher_leads.json"
_COUNTRY_BY_NAME = {norm_key(name): code for code, name in COUNTRY_NAMES.items()}
_QMRA_MARKETS = {
    "argentinian": "AR", "australian": "AU", "canadianontario": "CA", "danish": "DK",
    "de": "DE", "german": "DE", "greek": "GR", "italian": "IT", "polish": "PL",
    "romanian": "RO", "spanish": "ES", "swedish": "SE", "uk": "GB",
}


def publisher_host(url: str) -> str:
    """Compare publisher domains without merging distinct creator profiles."""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").removeprefix("www.")
    if host in {"youtube.com", "twitch.tv", "tiktok.com", "instagram.com", "kick.com", "facebook.com", "x.com"}:
        parts = parsed.path.strip("/").split("/")
        if parts[0] == "watch" and host == "youtube.com":
            return host + parsed.path + "?" + parsed.query
        if parts[0] in {"channel", "user", "c", "shorts", "videos", "p", "reel"}:
            return host + "/" + "/".join(parts[:2])
        return host + "/" + parts[0].casefold()
    return host


def _visible(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", html)).split())


def candidate_links(html: str, page: str, label: str) -> list[str]:
    """Extract directory links using the actual affiliate certificate control."""
    links = {}
    host = urlsplit(page).hostname
    for href, text in _LINKS.findall(html):
        caption = _visible(text)
        if caption.casefold() != label.casefold():
            continue
        url = urljoin(page, unescape(href))
        parsed = urlsplit(url)
        if parsed.scheme == "https" and parsed.hostname == host and parsed.path != urlsplit(page).path:
            links.setdefault(url, None)
    return list(links)


def qmra_market(url: str) -> str:
    match = re.search(r"-for-the-([a-z-]+)-market/?$", urlsplit(url).path)
    if not match:
        return ""
    tag = norm_key(match[1])
    return _QMRA_MARKETS.get(tag) or _COUNTRY_BY_NAME.get(tag, "")


def qmra_publishers(markup: str, page: str) -> dict:
    """Pair each certificate with the publisher logo link beside it."""
    publishers = {}
    previous = ("", "")
    for href, content in _LINKS.findall(markup):
        if _visible(content) == "View QMRA Certificate" and "<img" in previous[1].lower():
            listing = urljoin(page, unescape(href))
            website = unescape(previous[0])
            pub = urlsplit(website)
            market = qmra_market(listing)
            cert = urlsplit(listing)
            if (market and cert.hostname == urlsplit(page).hostname and cert.scheme == "https"
                    and pub.scheme == "https" and pub.hostname and pub.hostname != cert.hostname
                    and not pub.username and not pub.password):
                name = cert.path.strip("/").partition("-a-trusted-qmra-")[0].replace("-", " ").title()
                publishers[listing] = {"name": name, "website": website, "markets": [market]}
        previous = (href, content)
    return publishers


def portal_page(markup: str, page: str) -> tuple[list[dict], str]:
    """Read only the publisher directory, keeping its market tags as research hints."""
    host = urlsplit(PORTALS).hostname
    referrals = []
    for card in markup.split('<div class="row">')[1:]:
        heading = re.search(r"<h3\b[^>]*>(.*?)</h3>", card, re.I | re.S)
        if not heading:
            continue
        title_link = _LINKS.search(heading[1])
        if not title_link:
            continue
        href, title = title_link.groups()
        listing = urljoin(page, unescape(href))
        parsed = urlsplit(listing)
        if (parsed.hostname != host or not re.fullmatch(r"/portals/[\w-]+/", parsed.path)
                or parsed.scheme != "https"):
            continue
        # The tag container belongs to this row even when its trailing HTML includes navigation.
        tags = card.partition('<div class="tags">')[2].partition("</div>")[0]
        codes = sorted({_COUNTRY_BY_NAME[norm_key(_visible(label))]
                        for link, label in _LINKS.findall(tags)
                        if urlsplit(urljoin(page, link)).path.startswith("/market/")
                        and norm_key(_visible(label)) in _COUNTRY_BY_NAME})
        site = re.search(r'<(?:span|a) class="igi-site-(?:link|plain)"[^>]*>([^<]+)</(?:span|a)>', card)
        domain = site[1].strip().lower().removeprefix("www.") if site else ""
        direct = re.search(r'<a class="igi-site-link" href="([^"]+)"', card)
        website = unescape(direct[1]) if direct else (f"https://{domain}/" if domain else "")
        referrals.append({"name": _visible(title), "listing": listing, "markets": codes,
                          "domain": domain, "website": website})
    return referrals, _directory_next(markup, page, r"/portals/page/\d+/")


def affpapa_page(markup: str, page: str) -> tuple[list[dict], str]:
    referrals = []
    for card in re.findall(r'<article class="dir_card">(.+?)</article>', markup, re.S):
        profile = next(((url, name) for url, inner in _LINKS.findall(card)
                        if re.fullmatch(r"https://dash2\.affpapa\.com/profile/[0-9a-f-]{36}", url)
                        and (name := _visible(inner)) and name != "Message"), None)
        if not profile:
            continue
        website = re.search(r'<a class="site_link" href="([^"]+)"', card)
        website = unescape(website[1]) if website else ""
        try:
            domain = publisher_host(website)
        except ValueError:
            domain = website = ""
        codes = {code.upper() for code in re.findall(r"/images/flags/([a-z]{2})\.svg", card)
                 if code.upper() in COUNTRY_NAMES}
        referrals.append({"name": profile[1], "listing": profile[0], "markets": sorted(codes),
                          "domain": domain, "website": website})
    return referrals, _directory_next(markup, page, r"/best-igaming-affiliates/pages/\d+/")


def _directory_next(markup: str, page: str, path_pattern: str) -> str:
    next_link = re.search(r'<link\s+rel="next"\s+href="([^"]+)"', markup)
    next_page = urljoin(page, unescape(next_link[1])) if next_link else ""
    if next_page:
        parsed = urlsplit(next_page)
        if (parsed.scheme != "https" or parsed.netloc != urlsplit(page).netloc
                or not re.fullmatch(path_pattern, parsed.path)):
            raise ValueError("unexpected publisher directory pagination")
    return next_page


def _discover_publisher_directory(ctx, page, parser, queue, name) -> None:
    """Refresh a key-free publisher queue, retaining the last complete scan on an outage."""
    seen = set()
    leads = {}
    limiter = None
    try:
        while page:
            if page in seen or len(seen) >= 20:
                raise ValueError("publisher directory pagination did not finish")
            if not robots_allowed(ctx.session, page):
                raise ValueError("publisher directory disallowed by robots.txt")
            if limiter is None:
                limiter = RateLimiter(1 / max(1, crawl_delay(page)))
            limiter.wait()
            response = ctx.session.get(page, timeout=(5, 15), allow_redirects=False)
            if response.status_code != 200:
                raise ValueError(f"publisher directory returned HTTP {response.status_code}")
            rows, next_page = parser(decode_bytes(response.content), page)
            if not rows:
                raise ValueError("no publisher profiles were recognised")
            for row in rows:
                leads[row["listing"]] = row
            seen.add(page)
            page = next_page
    except (OSError, ValueError) as exc:
        ctx.source_warnings.append(f"{name} publisher directory unavailable: {exc}")
        return
    path = ctx.data_dir / "debug" / queue
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(list(leads.values()), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    ctx.log.info("%s publisher directory: %d listings across %d pages", name, len(leads), len(seen))


def discover_portal_leads(ctx) -> None:
    _discover_publisher_directory(ctx, PORTALS, portal_page, PORTAL_QUEUE, "iGaming Industry")


def discover_affpapa_leads(ctx) -> None:
    _discover_publisher_directory(ctx, AFFPAPA, affpapa_page, AFFPAPA_QUEUE, "AffPapa")


def kva_publisher(html: str) -> tuple[str, str] | None:
    """The certificate names the certified domain and links it from the publisher logo."""
    text = _visible(html)
    certified = re.search(r"doorgestuurd vanaf\s+([\w.-]+\.[a-z]{2,})\b", text, re.I)
    heading = _HEADING.search(html)
    if not heading or not certified or "gecertificeerd lid" not in text.casefold():
        return None
    expected = certified[1].casefold().removeprefix("www.")
    for link, content in _LINKS.findall(html):
        p = urlsplit(link)
        if (p.scheme == "https" and p.hostname and not p.username
                and p.hostname.removeprefix("www.") == expected and "<img" in content.lower()):
            return _visible(heading[1]), f"https://{p.hostname}/"
    return None


def certified_kva(ctx, links: list[str], source: str) -> dict[str, Record]:
    """Use active affiliate certificates together with KVA's paid-tracking rule."""
    old = {v["role_evidence_link"]: Record(**{k: v2 for k, v2 in r.items()
                                           if k in Record.__dataclass_fields__})
           for r in load_snapshot(ctx.data_dir, source).values()
           if (v := r.get("extra", {})).get("affiliate_feed") == "kva"}
    # A directory outage must not remove its last-known publisher evidence.
    if not links:
        return {r.key: r for r in old.values()}
    # Refresh successful certificates weekly. Retry the others each eligible run.
    refresh_before = (date.fromisoformat(ctx.today) - timedelta(days=7)).isoformat()
    records = {}
    limiter = RateLimiter(1 / max(1, crawl_delay(DIRECTORIES["kva"][0])))
    unavailable = 0
    for url in links:
        cached = old.get(url)
        if cached and cached.extra.get("evidence_checked", "") > refresh_before:
            records[cached.key] = cached
            continue
        if not urlsplit(url).path.startswith("/kva-certificaat/"):
            continue
        try:
            if not robots_allowed(ctx.session, url):
                raise ValueError("certificate disallowed by robots.txt")
            limiter.wait()
            response = ctx.session.get(url, timeout=(4, 10), allow_redirects=False)
            response.raise_for_status()
            publisher = kva_publisher(decode_bytes(response.content))
            if not publisher:
                raise ValueError("publisher identity was not found on the certificate")
        except (OSError, ValueError) as exc:
            unavailable += 1
            ctx.log.debug("KVA certificate unavailable for %s: %s", url, exc)
            if cached:
                records[cached.key] = cached
            continue
        name, website = publisher
        key = f"{source}:kva:{norm_key(publisher_host(website))}:NL"
        records[key] = Record(
            key=key, source=source, jurisdiction="NL", regulator="", name=name,
            licence_type="No gambling licence recorded", active=True, website=website,
            status_detail="Affiliate activity attested by KVA",
            extra={"vertical": "Affiliates", "igaming_category": "Affiliate", "affiliate_feed": "kva",
                   "jurisdiction_basis": "Certified Dutch target market",
                   "compensation": "Paid tracked referrals (model undisclosed)",
                   "role_evidence": f"KVA certifies this publisher for the Dutch market. KVA Code 1.1 "
                                    f"and note 7 describe payment from gambling operators on tracked referrals. {_KVA_CODE}",
                   "role_evidence_link": url, "evidence_checked": ctx.today, "igaming_evidence_only": True},
        )
    if unavailable:
        ctx.log.warning("%d KVA certificates could not be verified this run", unavailable)
    return records


def discover_directory_leads(ctx) -> dict[str, list[str]]:
    """Collect directory links for evidence checks and retain the latest successful lists."""
    directories = {}
    for source, (page, label) in DIRECTORIES.items():
        try:
            if not robots_allowed(ctx.session, page):
                raise RuntimeError("directory disallowed by robots.txt")
            response = ctx.session.get(page, timeout=(8, 20))
            response.raise_for_status()
            markup = decode_bytes(response.content)
            links = candidate_links(markup, page, label)
            if not links:
                raise RuntimeError("no affiliate certificate links")
        except Exception as exc:
            ctx.source_warnings.append(f"{source.upper()} affiliate leads unavailable: {exc}")
            continue  # retain the previous successful discovery file
        target = ctx.data_dir / "debug" / f"{source}_affiliate_leads.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        publishers = qmra_publishers(markup, page) if source == "qmra" else {}
        rows = [{"discovery_source": page, "listing": url, **publishers.get(url, {}),
                 "status": "Needs paid referral and jurisdiction evidence"} for url in links]
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
        temporary.replace(target)
        directories[source] = links
        ctx.log.info("%s affiliate discovery: %d directory listings to review", source.upper(), len(links))
    return directories
