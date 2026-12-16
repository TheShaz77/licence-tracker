"""Swiss AML membership from FINMA's public search and SRO directories."""
from __future__ import annotations

import datetime as dt
import html
import io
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
    (r"Treuhand[ |]*Suisse|Fiduciaire Suisse|SRO[- ]THS\b", "SRO-Treuhand Suisse"), (r"Leasingverband|\bSLV\b", "SRO SLV"),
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


def write_state(path, values):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(values, indent=0, sort_keys=True, ensure_ascii=False))
    tmp.replace(path)


def save(ctx, cache: dict):
    write_state(state_path(ctx), cache)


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


# Activities come from the legal entity's service disclosures or its registered purpose.
# Membership is verified separately against FINMA or an SRO directory.
DA_ACTIVITY = {
    "August One SA": ("Virtual asset services (registered business purpose)", "https://chdata.ch/fr/CHE-327.498.232"),
    "GEMARA SA": ("Stablecoin purchases and sales", "https://www.gemara.ch/legal/terms/"),
    "Gold Token SA": ("Tokenised gold issuer (DGLD)", "https://dgld.ch/about-faq"),
    "MontVector Sàrl": ("Crypto exchange and fiat conversion (registered purpose; platform in development)", "https://chdata.ch/fr/CHE-159.542.095"),
    "24crypto GmbH": ("Crypto exchange", "https://24crypto.ch/contact"),
    "ALTCOINOMY SA": ("OTC crypto trading and fiat conversion", "https://alt.co/"),
    "Ammer Capital AG": ("Crypto exchange for merchant payments", "https://ammerpay.com/de/"),
    "Anchored Coins AG": ("Stablecoin issuance", "https://www.anchoredcoins.com/en/landing/legal"),
    "Anchored Finance AG": ("Institutional digital asset operations", "https://www.prnewswire.com/news-releases/anchored-secures-vqf-approval-in-switzerland-for-institutional-digital-asset-operations-302934852.html"),
    "Arf Financial GmbH": ("Stablecoin-based cross-border settlement", "https://arf.one/"),
    "Atomo Sàrl": ("Crypto-asset purchases and sales for clients (registered purpose)", "https://business-monitor.ch/en/companies/562673-atomo-sarl/shab-fosc"),
    "AXENTE SWISS GmbH": ("Digital asset on- and off-ramp", "https://www.axente.ch/digital-assets-on-off-ramp"),
    "Bitcoin Suisse AG": ("Crypto brokerage and custody", "https://files.bitcoinsuisse.com/assets/pdf/20220927_Allgemeine%20Gesch%C3%A4ftsbedingungen_DE.pdf"),
    "BitGo GmbH": ("Crypto-asset services", "https://www.bitgo.com/entities/bitgo-gmbh-switzerland/"),
    "Bity Custody SA": ("Institutional digital asset custody", "https://www.bity.com/en/custody/"),
    "Bity SA": ("Crypto brokerage", "https://www.bity.com/en/broker/"),
    "Bity Tokenisation SA": ("Real-world asset tokenisation", "https://www.bity.com/en/tokenization/"),
    "BlockRiver AG": ("Digital asset custody and settlement", "https://blockriver.com/"),
    "Centi Ltd": ("Payment token exchange", "https://centi.ch/exchange-terms/"),
    "CheckSig Suisse AG": ("Institutional crypto custody", "https://clear.checksig.com/authorizations/"),
    "Cointract AG": ("Digital asset wallet, custody and payments", "https://www.cointract.ch/agb"),
    "Copper Markets (Switzerland) AG": ("Digital asset custody and settlement", "https://copper.co/en-ch/disclosures"),
    "DECOM Switzerland AG": ("Crypto asset management", "https://www.decom.ch/en/company"),
    "Delta Neutral Digital Assets GmbH": ("Institutional crypto trading", "https://www.dnda.ai/"),
    "DFX AG": ("Crypto exchange and payments", "https://dfx.swiss/"),
    "Eti-Tech AG": ("Virtual asset services", "https://eti-tech.ch/en/registration"),
    "FE Swiss Financial AG": ("Crypto brokerage, payments and custody under the XEROF brand", "https://xerof.com/legal"),
    "FinchTrade AG": ("Institutional crypto-to-fiat OTC trading", "https://finchtrade.com/"),
    "Honesto AG": ("Crypto trading", "https://honesto.swiss/app/"),
    "Invemo Capital AG": ("Crypto portfolio management and OTC exchange", "https://invemo.ch/conditions/"),
    "IPM Institut für Pensions Management AG": ("Cryptocurrency services and investment products (registered purpose)", "https://register.ld.admin.ch/zefix/company/1320192"),
    "JUPITERX Digital Assets GmbH": ("Digital currency advisory (registered purpose)", "https://register.ld.admin.ch/zefix/company/1746962"),
    "Keyrails Swiss GmbH": ("Virtual asset exchange and custody", "https://assets.keyrails.com/docs/client_terms_and_conditions.pdf"),
    "Keyrock CH GmbH": ("Digital asset trading", "https://keyrock.com/disclaimer/"),
    "MONETUM GROUP AG": ("Payments and OTC crypto trading", "https://monetum.com/terms-of-service/"),
    "Motif Labs GmbH": ("Digital asset brokerage", "https://www.altify.app/legal/regulatory-overview"),
    "Mt Pelerin Group SA": ("Crypto exchange", "https://www.mtpelerin.com/terms-conditions"),
    "nbnq swiss ag": ("Digital asset exchange and custody", "https://nbnq.ch/en/legal/supervision"),
    "Obligate AG": ("Tokenised debt securities", "https://www.obligate.com/about-us"),
    "OOMNIUM AG": ("Crowdinvesting in tokenised and conventional shares", "https://oomnium.com/en/gtc"),
    "Partisia Blockchain Stiftung": ("Payment token issuance and sales (registered purpose)", "https://register.ld.admin.ch/zefix/company/1455538"),
    "PI Digital AG": ("Digital asset trade intermediation and advice (registered purpose)", "https://register.ld.admin.ch/zefix/company/1531171"),
    "Pocket App AG": ("Bitcoin brokerage", "https://pocketbitcoin.com/legal"),
    "Relai AG": ("Bitcoin exchange", "https://relai.app/terms-and-conditions-ch/"),
    "Safealp Swiss AG": ("Digital asset custody", "https://www.safealp.swiss/impressum/"),
    "Sage Capital Management AG": ("Digital asset brokerage, custody and settlement (registered purpose)", "https://register.ld.admin.ch/zefix/company/1716991"),
    "SCB AG": ("Crypto-to-fiat on- and off-ramp", "https://scb.io/terms"),
    "SCRYPT Digital Trading AG": ("Digital asset trading and custody", "https://scrypt.swiss/regulatory"),
    "Sigma Assets GmbH": ("Crypto trading and custody (registered purpose)", "https://register.ld.admin.ch/zefix/company/1524933"),
    "SofiArt Gallery SA": ("Crypto and fiat exchange", "https://sofiart.ch/terms-of-business/"),
    "Swiss Arca AG": ("Digital asset custody, exchange and settlement", "https://www.swissarca.ch/"),
    "Swiss Bitcoin Pay Sàrl": ("Bitcoin payments", "https://swiss-bitcoin-pay.ch/services"),
    "Swiss Crypto Management GmbH": ("Managed cryptocurrency trading", "https://crypto-management.ch/"),
    "Värdex Suisse AG": ("Crypto brokerage and ATM network", "https://www.vaerdex.ch/"),
    "Zug Alfa AG": ("Digital asset custody", "https://p8swiss.com/legal/supervision/"),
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


IFZ_STUDY = "https://www.geneve-finance.ch/file.cfm?cmsfile=&contentid=1707"
OFD_DIRECTORY = "https://www.ofdl.ch/en/finanzdienstleister/"


GENEVA_DIRECTORY = "https://vector.sitg.ge.ch/arcgis/rest/services/REG_ENTREPRISE_ETABLISSEMENT/FeatureServer/0/query"
# Official NOGA 2008 activities, ordered from payments, credit and brokerage to
# financial auxiliaries and investment companies. Only incorporated entities at head office.
GENEVA_CODES = ("641912", "649100", "649201", "649202", "649903", "661200", "661900", "649901")


def geneva_names(ctx):
    if not robots_allowed(ctx.session, GENEVA_DIRECTORY):
        raise ValueError("Geneva enterprise directory disallowed under robots.txt")
    codes = ", ".join(f"'{code}'" for code in GENEVA_CODES)
    params = {"f": "json", "where": "TYPE_REG = 'Entreprise' AND STATUT_REG = 'En activité' "
              "AND NATURE_JURID IN ('Société anonyme', 'Société à resp. limitée', 'Société coopérative') "
              f"AND CODE_NOGA IN ({codes})", "outFields": "RAISON_SOCIALE,CODE_NOGA,OBJECTID",
              "returnGeometry": "false", "orderByFields": "OBJECTID", "resultRecordCount": 1000}
    firms = []
    last_id = -1
    while True:
        response = ctx.session.get(GENEVA_DIRECTORY, params={**params, "resultOffset": len(firms)}, timeout=(8, 40))
        response.raise_for_status()
        page = response.json()
        entries = [feature["attributes"] for feature in page["features"]]
        if entries and entries[0]["OBJECTID"] <= last_id:
            raise ValueError("Geneva register returned a repeated page")
        firms.extend(entries)
        if not page.get("exceededTransferLimit"):
            break
        if not entries:
            raise ValueError("Geneva register returned an empty intermediate page")
        last_id = entries[-1]["OBJECTID"]
    if not firms:
        raise ValueError("Geneva register returned no financial companies")
    return [r["RAISON_SOCIALE"] for r in sorted(firms, key=lambda r: GENEVA_CODES.index(r["CODE_NOGA"]))
            if r["RAISON_SOCIALE"]]


def ifz_names(content):
    """Read the two legal-name columns of Appendix A of the 2026 IFZ study."""
    import pdfplumber
    names = []
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        for index in range(74, 81):
            page = pdf.pages[index]
            for left, right in ((53, 302), (302, 549)):
                column = page.crop((left, 254 if index == 74 else 152, right, 820))
                text = column.extract_text(x_tolerance=0.5)
                # One legal name wraps in this edition.
                text = text.replace("technologiebasierte\nFinanzdienstleistungen",
                                    "technologiebasierte Finanzdienstleistungen")
                names.extend(text.splitlines())
    if len(set(names)) != 529 or names[0] != "21 Analytics AG":
        raise ValueError("Unexpected IFZ 2026 Appendix A layout")
    return names


def ofd_names(content):
    """OFD publishes the full name and address together for each directory entry."""
    entries = re.findall(r'class="wpg-tooltip-term-title">([^<]+)</span></h3>\s*'
                         r'<div class="wpg-tooltip-content">(.*?)</div>', content.decode(), re.S)
    company = re.compile(r"\b(?:AG|SA|S\.A\.|GmbH|S[àa]rl|Sagl|Ltd|LLC|Stiftung|Genossenschaft|Inc|KG)\b", re.I)
    names = [html.unescape(name).strip() for name, address in entries
             if company.search(name) and re.search(r"\bCH[-\s]*\d{4}\b", html.unescape(address))]
    if not names:
        raise ValueError("No Swiss-address entries in the OFD directory")
    return names


def directory_query(name):
    # FINMA recommends omitting legal suffixes. Retain short names as given.
    stem = re.sub(r"\s+(?:S\.?A\.?|AG|GmbH|Sàrl|Sarl|Sagl|Ltd\.?)$", "", name, flags=re.I)
    return stem if len(_legal_name(stem)) >= 5 else name


def discover_vqf(ctx, cache, cutoff, limit):
    candidates = {}
    ofd_snapshot = ctx.data_dir / "state" / "ch_vqf_ofd_names.json"
    for url, parse in ((IFZ_STUDY, ifz_names), (OFD_DIRECTORY, ofd_names)):
        try:
            if not robots_allowed(ctx.session, url):
                raise ValueError("Directory disallowed under robots.txt")
            response = ctx.session.get(url, timeout=(8, 40))
            response.raise_for_status()
            names = parse(response.content)
            if url == OFD_DIRECTORY and names:
                write_state(ofd_snapshot, {"retrieved": ctx.today, "names": sorted(set(names))})
        except Exception as exc:
            if url == OFD_DIRECTORY and ofd_snapshot.exists():
                prior = json.loads(ofd_snapshot.read_text())
                names = prior["names"]
                ctx.log.warning("OFD directory unavailable (%s); checking names published on %s",
                                exc, prior["retrieved"])
                if prior["retrieved"] <= cutoff:
                    ctx.source_warnings.append({"source": "ch_sro", "message": "OFD directory copy is stale"})
            else:
                ctx.source_warnings.append({"source": "ch_sro", "message": f"{url}: {exc}"})
                continue
        for name in names:
            candidates[_legal_name(name)] = name

    try:
        for name in geneva_names(ctx):
            candidates.setdefault(_legal_name(name), name)
    except Exception as exc:
        ctx.source_warnings.append({"source": "ch_sro", "message": f"Geneva register: {exc}"})

    path = ctx.data_dir / "state" / "ch_vqf_directory_checks.json"
    checked = json.loads(path.read_text()) if path.exists() else {}
    due = sorted((key for key in candidates
                  if max(checked.get(key, ""), cache.get(key, {}).get("checked", "")) <= cutoff),
                 key=lambda key: checked.get(key, ""))
    confirmed = 0
    batch = due[:limit]
    for index, key in enumerate(batch, 1):
        query = directory_query(candidates[key])
        try:
            rows, _ = finma_results(ctx, query)
        except ValueError as exc:
            ctx.source_warnings.append({"source": "ch_sro", "message": str(exc)})
            continue
        except Exception as exc:
            ctx.source_warnings.append({"source": "ch_sro", "message": str(exc)})
            break
        for row in rows:
            member_key = _legal_name(row["name"])
            # FINMA can list a different legal suffix, e.g. AG for Ltd. Publish
            # only the actual FINMA entity; never transfer membership to the alias.
            if row["sro"] != "VQF" or (member_key != key and
                    _legal_name(directory_query(row["name"])) != _legal_name(query)):
                continue
            cache[member_key] = {**cache.get(member_key, {}), **row, "matched_name": row["name"], "checked": ctx.today,
                                 "exact_finma_result": True}
            confirmed += 1
        # A directory lookup cannot revoke membership. The original named search
        # rechecks confirmed firms independently. Rotate capped searches as well.
        checked[key] = ctx.today
        if index % 100 == 0:
            save(ctx, cache)
            write_state(path, checked)
            ctx.log.info("Swiss directory checks: %d of %d completed, %d VQF confirmations",
                         index, len(batch), confirmed)
    # Persist confirmations before the cursor. Retrying an interrupted batch is safe.
    save(ctx, cache)
    write_state(path, checked)
    ctx.log.info("Swiss VQF directories: %d distinct candidates, %d due, %d confirmed in this batch",
                 len(candidates), len(due), confirmed)


ZEFIX_QUERY = "https://ld.admin.ch/query"
DIGITAL_ASSET = (r"(?:krypto(?:währung|wert)|crypto(?:-?(?:monnaie|währung|asset|currency|valut)|basiert)|"
                 r"(?:digitale[nrms]?|virtuelle[nrms]?) (?:Vermögenswert|Währung)|"
                 r"(?:digital|virtual) (?:assets?|currenc)|actifs? (?:numériques?|virtuels?)|"
                 r"(?:valute|attiv[io]) (?:digitali|virtuali)|Zahlungstoken)")
ASSET_SERVICE = (r"(?:\bHandel\b|Verwahrung|Aufbewahrung|Verwaltung|Kauf und Verkauf|Verkauf|Ausgabe|"
                 r"courtage|négoce|conservation|vente|custod(?:y|ia)|"
                 r"brokerage|trading|exchange|compravendita|scambio)")
REGISTERED_DIGITAL_SERVICE = re.compile(ASSET_SERVICE + r".{0,85}?" + DIGITAL_ASSET + "|" +
                                       DIGITAL_ASSET + r"[\w-]*\s+(?:brokerage|trading|custody|exchange)", re.I)
ANCILLARY_OR_NEGATED = re.compile(r"software|logiciel|marketing|werbung|publicité|ausschliesslich für eigene|"
                                  r"ohne |nicht |sans |excluding|does not|ne .* pas|non svolge", re.I)


def digital_purpose(purpose):
    """Require an explicit service in the same clause as a digital asset."""
    for clause in re.split(r"[.;\n]", purpose):
        if REGISTERED_DIGITAL_SERVICE.search(clause) and not ANCILLARY_OR_NEGATED.search(clause):
            return True
    return False


def zefix_activities(ctx, cache, cutoff):
    known = {_legal_name(n) for n in DA_ACTIVITY}
    pending = [v for k, v in cache.items() if k not in known and v.get("sro") == "VQF"
               and v.get("exact_finma_result") and v.get("purpose_checked", "") <= cutoff]
    if not pending:
        return
    try:
        if not robots_allowed(ctx.session, ZEFIX_QUERY):
            ctx.log.info("Zefix restricts automated lookups; using documented service evidence")
            return
        for offset in range(0, len(pending), 24):
            batch = pending[offset:offset + 24]
            values = " ".join(json.dumps(v["name"], ensure_ascii=False) for v in batch)
            query = ("SELECT ?entity ?name ?purpose WHERE { VALUES ?name { " + values + " } "
                     "?entity a <https://schema.ld.admin.ch/ZefixOrganisation> ; "
                     "<http://schema.org/legalName> ?name ; <http://schema.org/description> ?purpose }")
            response = ctx.session.get(ZEFIX_QUERY, params={"query": query},
                                       headers={"Accept": "application/sparql-results+json"}, timeout=(8, 30))
            response.raise_for_status()
            by_name = {}
            for hit in response.json()["results"]["bindings"]:
                uri = hit["entity"]["value"]
                if re.fullmatch(r"https://register\.ld\.admin\.ch/zefix/company/\d+", uri):
                    by_name.setdefault(hit["name"]["value"], {}).setdefault(uri, []).append(hit["purpose"]["value"])
            for member in batch:
                records = by_name.get(member["name"], {})
                member["purpose_checked"] = ctx.today
                if len(records) != 1:
                    member.pop("purpose_url", None)
                    member.pop("registered_digital_service", None)
                    continue
                uri, purposes = next(iter(records.items()))
                member["purpose_url"] = uri
                member["registered_digital_service"] = any(digital_purpose(text) for text in purposes)
    except Exception as exc:
        ctx.source_warnings.append({"source": "ch_sro", "message": f"Zefix business activities: {exc}"})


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
                key = _legal_name(hit["name"])
                cache[key] = {**cache.get(key, {}), **hit, "matched_name": hit["name"], "checked": ctx.today,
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
            except ValueError as e:
                failures.append(str(e))
                continue
            except Exception as e:
                failures.append(str(e))
                break
        discover_vqf(ctx, cache, cutoff, cfg.get("directory_lookups_per_run", 80))
        if failures:
            if not any(v.get("sro") for v in cache.values()):
                raise SourceNotReady(failures[0])
            ctx.source_warnings.append({"source": self.name, "message": failures[0]})
        if not any(v.get("sro") for v in cache.values()):
            raise SourceNotReady("No verified FINMA memberships returned")
        zefix_activities(ctx, cache, cutoff)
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
            activity = activities.get(_legal_name(name))
            if not activity and c and c.get("sro") == r["ch_sro"] and c.get("registered_digital_service"):
                activity = ("Digital asset services (registered business purpose)", c["purpose_url"])
            if activity:
                r.setdefault("extra", {})["swiss_sro_segment"] = "Digital Assets"
                r["services"] = activity[0] + " | " + activity[1]
            elif not r.get("services"):
                r["services"] = "AML financial intermediary; specific activity unverified"
                if c and c.get("purpose_url"):
                    r["services"] += " | " + c["purpose_url"]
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
