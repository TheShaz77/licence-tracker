"""US retail forex and UAE OTC derivatives sources for the CFD tabs."""
from __future__ import annotations

import io
import re
from datetime import date
from html import unescape
from urllib.parse import parse_qs, urlsplit

from ..http import RateLimiter, crawl_delay, robots_allowed
from ..model import Record, norm_key
from ..store import load_snapshot
from .base import Context, Source
from .national import find_link

CFTC = "https://www.cftc.gov/MarketReports/financialfcmdata/index.htm"
CMA = "https://www.uaecma.gov.ae/en/open-data/licensed-companies"
CMA_ACTIVITY = "Trading broker of OTC derivatives and currencies in the spot market"
CMA_CARDS = "[data-icms-companies] .aegov-card"


def _text(markup: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _get(ctx: Context, url: str):
    if not robots_allowed(ctx.session, url):
        raise RuntimeError(f"robots.txt disallows {url}")
    result = ctx.session.get(url, timeout=(8, 25))
    result.raise_for_status()
    return result


class USRetailForexSource(Source):
    name = "cfd_us"
    country = "US"
    label = "US retail forex (CFTC monthly filings)"
    fingerprint = "cftc-retail-forex-v1"

    def fetch(self, ctx: Context) -> list[Record]:
        url = find_link(ctx, {"page": CFTC, "link_pattern": r"\.xlsx?(?:$|\?)", "link_pick": "first"})
        return self.parse(_get(ctx, url).content, url)

    def parse(self, raw: bytes, url: str) -> list[Record]:
        from openpyxl import load_workbook

        book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        records = []
        try:
            rows = iter(book.active.values)
            columns = {norm_key(str(value)): i for i, value in enumerate(next(rows)) if value}
            indexes = [columns[key] for key in ("futurescommissionmerchantretailforeignexchangedealer",
                                                 "registeredas", "asofdate", "totalamountofretailforexobligation")]
            for row in rows:
                name, registration, as_of, retail = (row[i] for i in indexes)
                if not isinstance(name, str) or not isinstance(registration, str) or not isinstance(as_of, date):
                    continue
                categories = set(re.findall(r"[A-Z]+", registration.upper()))
                if "RFED" in categories or "FCMRFD" in categories:
                    permission = "Retail Foreign Exchange Dealer (CFTC)"
                elif "FCM" in categories and isinstance(retail, (int, float)) and retail > 0:
                    permission = "Futures Commission Merchant with reported retail forex obligations (CFTC)"
                else:
                    continue
                report_date = as_of.isoformat()[:10]
                records.append(Record(
                    key=f"{self.name}:{norm_key(name)}", source=self.name, jurisdiction=self.country,
                    name=name, regulator="CFTC", licence_type=permission, active=True, status_date=report_date,
                    status_detail=f"{registration.strip()} in CFTC report as of {report_date}; US retail forex",
                    register_url=url,
                    extra={"vertical": "CFD", "business_type": "US retail forex broker"},
                ))
        finally:
            book.close()
        if not records:
            raise RuntimeError("CFTC workbook contains no identifiable retail forex firms")
        return records


class UAEOnshoreCFDSource(Source):
    name = "cfd_ae_cma"
    country = "AE"
    label = "UAE mainland OTC derivatives and spot forex (CMA)"
    fingerprint = "cma-otc-brokers-v1"

    def fetch(self, ctx: Context) -> list[Record]:
        from playwright.sync_api import sync_playwright

        endpoint = "https://www.uaecma.gov.ae/api/PublicApi/GeIntegrationResult"
        for url in (CMA, endpoint):
            if not robots_allowed(ctx.session, url):
                raise RuntimeError(f"robots.txt disallows {url}")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(user_agent=ctx.session.headers["User-Agent"])
                page.set_default_timeout(20_000)
                page.goto(CMA, wait_until="domcontentloaded", timeout=35_000)
                cards = page.locator(CMA_CARDS)
                cards.first.wait_for()
                prior = cards.first.get_by_role("link", name="View Details").get_attribute("href")
                page.get_by_role("combobox", name="Activities").select_option(label=CMA_ACTIVITY)
                page.get_by_role("button", name="Search", exact=True).click()
                return self._read_pages(page, prior, min(crawl_delay(CMA), 30))
            finally:
                browser.close()

    def _read_pages(self, page, prior: str, delay: float) -> list[Record]:
        cards = page.locator(CMA_CARDS)
        next_page = page.get_by_role("link", name="Next Page")
        limiter = RateLimiter(1 / max(1, delay))
        output = {}
        for _ in range(20):
            page.wait_for_function(
                """([selector, previous]) => {
                    const first = document.querySelector(selector + ' a');
                    return first && first.getAttribute('href') !== previous;
                }""", arg=[CMA_CARDS, prior],
            )
            for card in cards.all():
                name = card.locator("h5").inner_text().strip()
                href = card.get_by_role("link", name="View Details").get_attribute("href")
                if not href:
                    raise ValueError("CMA broker card is missing its firm record link")
                row = self._record(name, card.inner_text(), href)
                if row.key in output:
                    raise ValueError(f"Repeated CMA broker {row.reference} across pages")
                output[row.key] = row
            if not next_page.count() or "disabled" in (next_page.get_attribute("class") or "").split():
                return list(output.values())
            prior = cards.first.get_by_role("link", name="View Details").get_attribute("href")
            limiter.wait()
            next_page.click()
        raise RuntimeError("CMA results exceeded the expected page limit")

    def _record(self, name: str, card: str, href: str) -> Record:
        parsed = urlsplit(href)
        reference = parse_qs(parsed.query).get("q", [""])[0]
        if parsed.path != urlsplit(CMA).path or not re.fullmatch(r"CP-\d+", reference) or not name:
            raise ValueError("Expected a CMA register firm name and company ID")
        status = re.search(r"\bStatus\s+([^\n]+)", card, re.I)
        if not status:
            raise ValueError(f"Missing CMA firm status for {reference}")
        detail = status[1].strip()
        return Record(
            key=f"{self.name}:{reference}", source=self.name, jurisdiction=self.country, name=name,
            regulator="CMA (UAE mainland)", licence_type="OTC derivatives and spot forex broker (CMA)",
            active=detail.casefold() == "active", status_detail=f"{detail} in CMA's OTC derivatives and spot forex filter",
            reference=reference, register_url=f"{CMA}?q={reference}",
            extra={"vertical": "CFD", "business_type": "OTC derivatives and spot forex broker"},
        )


def dfsa_fields(markup: str) -> tuple[dict, str]:
    """Read firm-level fields only, excluding the separate authorised individuals tab."""
    firm = markup.partition('id="firms"')[2].partition('id="individuals"')[0]
    pairs = re.findall(r'<p class="small grey">([^<]+)</p>\s*<p>(.*?)</p>', firm, re.S | re.I)
    fields = {label.strip().rstrip(":"): _text(value) for label, value in pairs}
    return fields, _text(firm)


def fsra_fields(markup: str) -> tuple[dict, list]:
    pairs = {}
    activities = []
    for row in re.findall(r"<adgm-table-row\b[^>]*>(.*?)</adgm-table-row>", markup, re.S | re.I):
        cells = [_text(cell) for cell in re.findall(r"<adgm-table-cell\b[^>]*>(.*?)</adgm-table-cell>",
                                                    row, re.S | re.I)]
        if len(cells) == 2:
            pairs[cells[0]] = cells[1]
        elif len(cells) == 4:
            activities.append(cells)
    return pairs, activities


class UAEProfileCFDSource(Source):
    country = "AE"

    def __init__(self, authority: str):
        self.authority = authority
        self.name = f"cfd_ae_{authority.lower()}"
        self.label = f"UAE checked CFD firms ({authority})"
        self.fingerprint = f"{authority.lower()}-cfd-profiles-v1"

    def fetch(self, ctx: Context) -> list[Record]:
        prior = load_snapshot(ctx.data_dir, self.name)
        profiles = ctx.source_config(self.name).get("profiles") or []
        results = []
        for profile in profiles:
            try:
                results.append(self.parse(_get(ctx, profile["url"]).text, profile))
            except (OSError, ValueError, RuntimeError) as error:
                ctx.source_warnings.append(f"{self.authority} {profile['reference']}: {error}")
                key = f"{self.name}:{profile['reference']}"
                if cached := prior.get(key):
                    results.append(Record(**{k: v for k, v in cached.items() if k in Record.__dataclass_fields__}))
        if not results:
            raise RuntimeError(f"No {self.authority} CFD firm profiles could be read")
        return results

    def parse(self, markup: str, profile: dict) -> Record:
        reference = profile["reference"]
        if self.authority == "DFSA":
            fields, body = dfsa_fields(markup)
            if fields.get("DFSA Reference Number") != reference or profile["activity"] not in body:
                raise ValueError("Firm reference or recorded activity did not match")
            withdrawal = fields.get("Date of Withdrawal")
            active = not withdrawal and bool(fields.get("Date of Licence"))
            status_date = withdrawal or fields.get("Date of Licence", "")
            name = fields["Name"]
            phone = fields.get("Telephone Number", "")
            licence = profile["activity"]
            if "Matched Principal basis only" in body and "Principal" in licence:
                licence += " (matched principal)"
            if "Financial Services with or for Retail Clients" in body:
                licence += " – retail clients"
            business_type = "CFD arranger" if profile["activity"].startswith("Arranging") else "CFD dealer"
            status = f"{'Listed' if active else 'Withdrawn'} by DFSA; CFD product disclosure: {profile['product']}"
        else:
            fields, activities = fsra_fields(markup)
            if fields.get("FSP Number") != reference or not fields.get("Status"):
                raise ValueError("Firm reference or FSRA status did not match")
            allowed = sorted({row[0] for row in activities if row[0].startswith("Dealing in Investments")
                              and re.search(r"contracts? for differences?", row[1], re.I) and not row[3]})
            active = fields["Status"].casefold() == "active"
            if allowed:
                licence = "CFDs – " + " / ".join(allowed)
            elif not active:
                licence = "Former CFD dealing permission"
            else:
                conditions = _text(markup.partition('class="conditionsContainer"')[2]
                                   .partition("</div>")[0])
                matched_principal = "Dealing in Investments as Principal is limited to acting only as a Matched Principal"
                retail_otc = "concerning OTC Derivatives being offered to Retail Clients"
                if activities or matched_principal not in conditions or retail_otc not in conditions:
                    raise ValueError("No current CFD dealing activity in the FSP")
                licence = "OTC derivatives for retail clients – matched principal (FSRA FSP conditions)"
            name = profile["name"]
            status_date = fields.get("FSP Date", "")
            phone = fields.get("Phone", "")
            business_type = "CFD dealer"
            status = f"{fields['Status']} in the FSRA register"
        return Record(
            key=f"{self.name}:{reference}", source=self.name, jurisdiction=self.country, name=name,
            regulator=self.authority, reference=reference, active=active, status_date=status_date,
            licence_type=licence, status_detail=status, register_url=profile["url"], website=profile.get("website", ""),
            email=fields.get("Email", ""), extra={"vertical": "CFD", "business_type": business_type,
                                                   "address": fields.get("Address", ""),
                                                   "phone": phone, "trading_name": profile.get("brand", "")},
        )
