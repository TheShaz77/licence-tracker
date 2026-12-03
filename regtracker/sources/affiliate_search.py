"""Discover publisher leads from public affiliate-only directories."""
from __future__ import annotations

import json
import re
from urllib.parse import urljoin, urlsplit

from ..http import robots_allowed
from .national import decode_bytes

DIRECTORIES = {
    "qmra": ("https://qmra.eu/members/affiliates/", "View QMRA Certificate"),
    "kva": ("https://kva.nl/leden/kva-affiliate-leden/", "Bekijk KVA Certificaat"),
}
_LINKS = re.compile(r"""<a\b[^>]*\bhref\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", re.I | re.S)


def candidate_links(html: str, page: str, label: str) -> list[str]:
    """Extract directory links using the actual affiliate certificate control."""
    from html import unescape

    links = {}
    host = urlsplit(page).hostname
    for href, text in _LINKS.findall(html):
        caption = " ".join(unescape(re.sub(r"<[^>]*>", " ", text)).split())
        if caption.casefold() != label.casefold():
            continue
        url = urljoin(page, unescape(href))
        parsed = urlsplit(url)
        if parsed.scheme == "https" and parsed.hostname == host and parsed.path != urlsplit(page).path:
            links.setdefault(url, None)
    return list(links)


def discover_directory_leads(ctx) -> None:
    """Write research leads only; directory participation does not establish paid referrals."""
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
        ctx.log.info("%s affiliate discovery: %d directory listings to review", source.upper(), len(links))
