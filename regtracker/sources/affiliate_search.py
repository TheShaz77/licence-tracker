"""Discover publisher leads from public affiliate-only directories."""
from __future__ import annotations

from datetime import date, timedelta
import json
import re
from html import unescape
from urllib.parse import urljoin, urlsplit

from ..http import RateLimiter, crawl_delay, robots_allowed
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


def publisher_host(url: str) -> str:
    """Compare publisher domains without merging distinct creator profiles."""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").removeprefix("www.")
    if host in {"youtube.com", "twitch.tv", "tiktok.com", "instagram.com", "kick.com"}:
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
            links = candidate_links(decode_bytes(response.content), page, label)
            if not links:
                raise RuntimeError("no affiliate certificate links")
        except Exception as exc:
            ctx.source_warnings.append(f"{source.upper()} affiliate leads unavailable: {exc}")
            continue  # retain the previous successful discovery file
        target = ctx.data_dir / "debug" / f"{source}_affiliate_leads.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        rows = [{"discovery_source": page, "listing": url,
                 "status": "Needs paid referral and jurisdiction evidence"} for url in links]
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
        temporary.replace(target)
        directories[source] = links
        ctx.log.info("%s affiliate discovery: %d directory listings to review", source.upper(), len(links))
    return directories
