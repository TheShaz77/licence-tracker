"""Direct national registers, configured in config.yaml under `national:`.

Each country entry lists one or more downloadable files (CSV or Excel) and
how to read them. The same tolerant reader handles them all, so adding a
country whose regulator offers a download is usually a config change:

  national:
    NL:
      regulator: DNB
      files:
        - url: https://www.dnb.nl/en-GB/registerdownloadcomplete/TheNetherlands/csv
          # licence type from a column: first matching pattern wins
          type_patterns:
            "electronic money|elektronisch geld": E-money institution
            "payment (service|institution)|betaalinstelling|betaaldienst": Payment institution
    LT:
      regulator: LB
      files:
        - url: https://www.lb.lt/en/sfi-financial-market-participants?market=1&type=6&export=csv
          licence_type: Payment institution      # every row in this file

Every run also saves a short sample of each file to data/debug/ so the reader
can be checked against the real layout.
"""
from __future__ import annotations

import csv
import gzip
import io
import os
import re
import unicodedata

from ..model import Record, norm_key
from .base import Context, Source

NAME_COLS = ["name", "title", "statutory name", "statutaire naam", "organisation name",
             "organisation", "institution", "entity name", "company name", "naam", "pavadinimas",
             "ENT_NAM", "entityName", "nazov", "obchodne meno", "obchodné meno", "nazovSubjektu",
             "trade name", "name of licensee", "licensee name", "licensee", "operator", "company",
             "name of company", "name of institution", "institution name", "firm name", "legal name",
             "nombre", "razon social", "razón social", "denominacion", "denominación", "entidad", "nombre de la entidad",
             "denominación social", "dénomination", "denomination", "raison sociale", "nom", "nom de l'établissement",
             "établissement", "etablissement", "nome", "razão social", "instituição", "naziv", "emri", "emri i subjektit",
             "unvan", "kuruluş unvanı", "kurulus unvani", "kuruluş adı", "kurulus adi", "ünvanı", "nama", "nama perusahaan", "nama penyelenggara",
             "name of entity", "entity", "name of the entity", "name of bank", "bank name", "bank", "provider",
             "service provider", "name of provider", "company name", "name of licensee (english)", "vasp name",
             "name of the company", "name of institution", "registered name", "licensed entity", "licence holder",
             "license holder", "名称及其他", "机构名称", "公司名称", "商号", "名称", "商号又は名称", "商号等", "業者名", "登録業者名", "氏名又は名称", "商号・名称"]
TYPE_COLS = ["register", "register name", "type", "licence type", "license type", "category",
             "authorisation", "authorization", "vergunning", "registertype", "activity",
             "business form", "rūšis", "EntityType", "entity type", "typ", "typSubjektu", "kodTypu",
             "typ subjektu", "type code"]
ID_COLS = ["relation number", "relatienummer", "registration number", "register number",
           "reference", "reference number", "code", "company code", "kvk", "kvk number",
           "chamber of commerce number", "national id", "id", "uid", "kodas", "ENT_NAT_REF_COD",
           "EntityCode", "ico", "ičo", "licence no", "licence number", "license no", "license number",
           "registration no", "ce reference", "登録番号"]
LEI_COLS = ["lei", "lei code", "lei-code", "ENT_COD_LEI", "ENT_LEI"]
WEB_COLS = ["website", "web site", "web", "url", "website address", "homepage", "ホームページ"]
EMAIL_COLS = ["email", "e-mail", "email address"]
PHONE_COLS = ["phone", "telephone", "phone number", "telephone number", "tel", "tel no", "電話番号", "telefono", "teléfono"]
ADDRESS_COLS = ["address", "local address", "local_address", "head office", "business address",
                "registered address", "本店所在地", "所在地", "本店等所在地", "主たる営業所の所在地"]
CITY_COLS = ["city", "town", "place", "localidad", "ciudad", "municipio", "ville", "plaats", "vestigingsplaats", "miestas", "municipality",
             "ENT_TOW_CIT_RES", "obec", "mesto"]
END_COLS = ["valid till", "valid to", "valid until", "end date", "expiry date", "withdrawn", "date of withdrawal"]
DATE_COLS = ["valid from", "start date", "registration date", "date of registration", "licence date",
             "date", "ingangsdatum", "datum", "effective date", "ENT_AUT", "datumVzniku", "effective_date",
           "date of licence", "date of registration", "registration date", "登録年月日",
           "date of submission of licence application", "licence issued", "license issued", "issuance date",
           "date of issue", "date of authorisation", "date of authorization", "fecha de autorización",
           "fecha de inscripción", "fecha de registro", "date d'agrément", "date d'agrement", "data de autorização"]
STATUS_COLS = ["status", "state", "stav", "ENT_WDR", "ENT_DAT_WDR"]
INACTIVE_RE = re.compile(r"withdrawn|revoked|cancel|expired|terminated|lapsed|inactive|ingetrokken|"
                         r"panaikint|atšaukt|beëindigd", re.I)


def decode_bytes(raw: bytes) -> str:
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if raw[:1000].count(b"\x00") > 100:
        return raw.decode("utf-16-le", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    # mostly UTF-8 with a few bad bytes: keep UTF-8 rather than mangling every accent
    utf = raw.decode("utf-8-sig", errors="replace")
    if utf.count("\ufffd") <= max(20, len(raw) // 20000):
        return utf
    return raw.decode("cp1252", errors="replace")


def _flatten(d: dict, prefix: str = "") -> dict:
    """One flat dict per record. EBA-style 'Properties' lists are merged in."""
    out = {}
    for k, v in d.items():
        if k == "Properties" and isinstance(v, list):
            for item in v:
                if isinstance(item, dict) and set(item) == {"Name", "Value"}:     # [{"Name": x, "Value": y}]
                    out[str(item["Name"])] = item["Value"]
                elif isinstance(item, dict):
                    for pk, pv in item.items():
                        out[pk] = pv[0] if isinstance(pv, list) and pv else pv
            continue
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        elif isinstance(v, list):
            out[key] = v[0] if v and not isinstance(v[0], (dict, list)) and len(v) == 1 else (
                "; ".join(str(x) for x in v if not isinstance(x, (dict, list))))
        else:
            out[key] = "" if v is None else v
    return out


def _records_in_json(doc):
    """Find the largest list of objects anywhere in a JSON document."""
    best = []
    stack = [doc]
    while stack:
        x = stack.pop()
        if isinstance(x, list):
            dicts = [y for y in x if isinstance(y, dict)]
            if len(dicts) > len(best):
                best = dicts
            stack.extend(y for y in x if isinstance(y, (list, dict)))
        elif isinstance(x, dict):
            stack.extend(v for v in x.values() if isinstance(v, (list, dict)))
    return best


def _first_site(v: str) -> str:
    """A register's website cell can list several domains ("bet25.dk\ncasinoGo.dk"): keep the first,
    as a full address."""
    v = (v or "").strip()
    if not v:
        return ""
    first = re.split(r"[\s,;|]+", v)[0]
    if not re.search(r"[\w-]+\.[a-z]{2,}", first, re.I):
        return v if v.startswith("http") else ""
    return first if re.match(r"https?://", first, re.I) else "https://" + first


def read_table(raw: bytes, sheets: str = "first") -> tuple:
    """Return (headers, rows) from CSV/TSV text, an .xlsx/.xls file or JSON.
    sheets="all" reads every worksheet (each with its own header row)."""
    if raw[:2] == b"PK":
        import zipfile
        try:
            z = zipfile.ZipFile(io.BytesIO(raw))
            names = z.namelist()
            if not any(n.startswith("xl/") for n in names):
                # a plain zip around the list (e.g. Licence.zip holding Licence.csv): read the biggest table in it
                inner = [n for n in names if re.search(r"\.(csv|tsv|txt|xlsx|xls|json)$", n, re.I)]
                if inner:
                    return read_table(z.read(max(inner, key=lambda n: z.getinfo(n).file_size)), sheets)
        except zipfile.BadZipFile:
            pass
    text0 = raw.lstrip()[:1]
    if text0 in (b"{", b"["):
        import json
        doc = json.loads(decode_bytes(raw))
        recs = [_flatten(r) for r in _records_in_json(doc)]
        headers = []
        for r in recs:
            for k in r:
                if k not in headers:
                    headers.append(k)
        rows = [[str(r.get(h, "")).strip() for h in headers] for r in recs]
        return headers, rows
    if raw[:2] == b"PK" or raw[:4] == b"\xd0\xcf\x11\xe0":  # xlsx / old xls
        books = []
        if raw[:2] == b"PK":
            from openpyxl import load_workbook
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            for ws in (wb.worksheets if sheets == "all" else wb.worksheets[:1]):
                try:
                    ws.reset_dimensions()       # some exports declare a wrong sheet size (A1:L3 for 85 rows)
                except AttributeError:
                    pass
                books.append([[_cell(c) for c in r] for r in ws.iter_rows(values_only=True)])
        else:
            import xlrd
            wb = xlrd.open_workbook(file_contents=raw)
            for sh in (wb.sheets() if sheets == "all" else wb.sheets()[:1]):
                books.append([[_cell(c) for c in sh.row_values(i)] for i in range(sh.nrows)])
        if len(books) > 1:
            heads, allrows = None, []
            for b in books:
                h, r = _header_split([x for x in b if any(x)])
                if heads is None:
                    heads = h
                allrows += [_align(row, h, heads) for row in r]
            return heads or [], allrows
        rows = books[0] if books else []
    else:
        text = decode_bytes(raw).replace("\r\n", "\n").replace("\r", "\n")
        first = next((l for l in text.split("\n", 50) if l.strip()), "")
        delim = max(";\t,|", key=first.count)
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delim)]
    rows = [r for r in rows if any(c for c in r)]
    return _header_split(rows)


def _cell(c) -> str:
    if c is None:
        return ""
    if isinstance(c, float) and c.is_integer():
        return str(int(c))
    if hasattr(c, "isoformat"):
        return c.isoformat()[:10]
    return re.sub(r"\s+", " ", str(c)).strip()


def _align(row: list, h: list, heads: list) -> list:
    """A row from a sheet with headers h, re-ordered to the first sheet's headers."""
    pos = {hkey(x): i for i, x in enumerate(h)}
    return [row[pos[hkey(x)]] if hkey(x) in pos and pos[hkey(x)] < len(row) else "" for x in heads]


def _header_split(rows: list, extra_names: tuple = ()) -> tuple:
    """header = first row that names a known name column (skips title lines)."""
    names = {hkey(n) for n in list(NAME_COLS) + list(extra_names)}
    for i, r in enumerate(rows[:25]):
        if any(hkey(c) in names for c in r):
            return r, rows[i + 1:]
    return (rows[0], rows[1:]) if rows else ([], [])


def read_pdf_table(raw: bytes, spec: dict) -> tuple:
    """Tables in a PDF, all pages joined; repeated header rows on later pages are dropped."""
    import pdfplumber
    allrows = []
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        for settings in (None, {"vertical_strategy": "text", "horizontal_strategy": "text"}):
            # ruled tables first; tables without grid lines are found from text alignment
            for page in pdf.pages:
                for t in (page.extract_tables(settings) if settings else page.extract_tables()) or []:
                    for r in t:
                        cells = [re.sub(r"\s+", " ", c or "").strip() for c in r]
                        if any(cells):
                            allrows.append(cells)
            if allrows:
                break
    extra = (spec["name_column"],) if spec.get("name_column") else ()
    h, rows = _header_split(allrows, extra)
    hk = [hkey(x) for x in h]
    rows = [r for r in rows if [hkey(x) for x in r] != hk]
    width = len(h)
    rows = [r + [""] * (width - len(r)) if len(r) < width else r for r in rows]
    return h, rows


def read_statement(raw: bytes, spec: dict) -> tuple:
    """A licence stated in a published document rather than a register list: the firm's own website
    ("ValuePlus Ltd ... is licensed by the Gambling Regulatory Authority as bookmaker ...") or a
    regulator's report. Each run re-reads the page and keeps the firm only while the statement
    (spec "statement", a regex) is still there; the matching sentence goes into the status column."""
    text = re.sub(r"\s+", " ", " ".join(page_text_lines(raw)))
    if spec.get("licence_no") and not spec.get("statement"):
        # the firm's name (or firm_match), its licence number and the regulator's name, all within
        # one passage of the page: "Exness (MU) Ltd ... licensed by the Financial Services
        # Commission under licence number GB20025294"
        firm_rx = r"\s*".join(map(re.escape, (spec.get("firm_match") or spec["firm"]).split()))
        reg_rx = spec.get("regulator_match", r"Financial Services Commission|\bFSC\b")
        m = None
        for hit in re.finditer(re.escape(spec["licence_no"]), text):
            window = text[max(0, hit.start() - 700): hit.end() + 400]
            if re.search(firm_rx, window, re.I) and re.search(reg_rx, window, re.I):
                offset = max(0, hit.start() - 700)
                m = re.search(firm_rx, text[offset:], re.I)
                break
        if not m:
            raise RuntimeError("licence statement (firm name + licence number) no longer found on the page")
        a = text.rfind(". ", 0, offset + m.start())
        sentence = text[a + 2 if a >= 0 else offset + m.start(): hit.end() + 1].strip()
        if len(sentence) > 400:
            sentence = text[offset + m.start(): hit.end() + 1].strip()
        who = spec.get("statement_by", "firm's own website")
        return (["name", "id", "website", "status"],
                [[spec["firm"], spec["licence_no"], spec.get("website", ""),
                  f"Stated in {who}: \"{sentence[:400]}\""]])
    m = re.search(spec["statement"], text, re.I)
    if not m:
        raise RuntimeError("licence statement no longer found on the page")
    a = text.rfind(". ", 0, m.start())
    b = text.find(". ", m.end())
    start = m.start()
    end = min(b + 1 if b >= 0 else len(text), m.end() + 120)
    sentence = text[start:end].strip()
    who = spec.get("statement_by", "firm's own website")
    return (["name", "website", "status"],
            [[spec["firm"], spec.get("website", ""), f"Stated in {who}: \"{sentence[:400]}\""]])


def page_text_lines(raw: bytes) -> list:
    """Text lines of a PDF or an HTML page."""
    if raw[:4] == b"%PDF":
        import pdfplumber
        out = []
        with pdfplumber.open(io.BytesIO(raw)) as pdf:
            for page in pdf.pages:
                out += [l.strip() for l in (page.extract_text() or "").splitlines() if l.strip()]
        return out
    import html as htmlmod
    text = decode_bytes(raw)
    text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h\d|td|th|dd|dt)>", "\n", text)
    text = htmlmod.unescape(re.sub(r"<[^>]+>", " ", text))
    return [re.sub(r"[ \t\xa0]+", " ", l).strip() for l in text.split("\n") if l.strip()]


LEGAL_SUFFIX = re.compile(
    r"(\b(Ltd|Limited|LLC|L\.L\.C|Inc|Incorporated|Company|Corporation|Corp|JSC|PJSC|CJSC|LLP|Pte|PLC|GmbH|SRL|"
    r"SARL|SAS|SpA|S\.p\.A|B\.V|N\.V|AG|SAL|OOO|Sh\.p\.k|d\.o\.o|a\.d|SAC|EIRL|Bhd|Berhad|Tbk|Co|"
    r"S\.A\.?C?|SA|S\.R\.L|Lda|Ltda|PT|CV|WLL|W\.L\.L|BSC|QSC|QPSC|SAOG|SAOC|KSC|PSC|FZ-?LLC|FZE|FZCO|"
    r"Limitada|Sociedad An[oó]nima|S\.A\.S|Cia|Cooperative|Bank|Banque|Banco)\b\.?|\)\s*Ltd\.?|"
    r"(股份)?有限公司|公司|株式会社|주식회사|銀行|银行)\s*$", re.I)


def read_text_names(raw: bytes, spec: dict) -> tuple:
    """Firm names from a page/PDF that just lists them (one per line), e.g. a regulator's 'licensed
    money transmitters' page: lines ending in a legal form (Ltd, LLC, S.A., ...), or matching
    spec['name_regex']; 'between': [start, end] cuts the text to the list. Rows are (name,)."""
    lines = page_text_lines(raw)
    if spec.get("between"):
        start, end = spec["between"]
        i = next((k for k, l in enumerate(lines) if re.search(start, l, re.I)), 0)
        j = next((k for k, l in enumerate(lines[i + 1:], i + 1) if end and re.search(end, l, re.I)), len(lines))
        lines = lines[i:j]
    rx = re.compile(spec["name_regex"], re.I) if spec.get("name_regex") else LEGAL_SUFFIX
    rows, seen = [], set()
    for l in lines:
        l = re.sub(r"^\s*(\d{1,4}[.)]|[•·*\-–])\s*", "", l).strip()
        if 3 <= len(l) <= 120 and rx.search(l) and l.lower() not in seen and not re.search(
                r"central bank|reserve bank|monetary authority|copyright|all rights|about the bank|of the bank\b|"
                r"^(list of|history|board|roles?|part [a-z0-9]+|governance|the external)\b|"
                r"^(the )?bank$|careers|privacy|cookie", l, re.I):
            seen.add(l.lower())
            rows.append([l])
    return ["name"], rows


def read_pdf_sections(raw: bytes, spec: dict) -> tuple:
    """Numbered lists under capitalised headings, as in central-bank press releases that list
    licensed institutions ("BANKS / 1. X Bank Limited / 2. ..."), laid out in 'columns' text columns
    per page. Returns rows of (section, name)."""
    import io
    import pdfplumber
    ncol = int(spec.get("columns_count", 2))
    heading = re.compile(spec.get("heading_regex") or r"^[A-Z][A-Z0-9 &,'’()/.\-]{3,}$")
    item = re.compile(r"^\s*(\d{1,3})[.)]\s+(.+)$")
    rows, section, cur = [], "", None
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        for page in pdf.pages:
            w = page.width
            for c in range(ncol):
                part = page.crop((w * c / ncol, 0, w * (c + 1) / ncol, page.height))
                for line in (part.extract_text() or "").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    m = item.match(line)
                    if m:
                        cur = [section, m.group(2).strip()]
                        rows.append(cur)
                    elif heading.match(line) and not re.search(r"\b(LIMITED|PLC|LTD|BANK)\b\.?$", line):
                        section, cur = (section + " " + line).strip() if cur is None and section else line, None
                    elif cur is not None and len(cur[1]) < 120 and not re.search(r"^(page|\d+$)", line, re.I):
                        cur[1] = (cur[1] + " " + line).strip()     # a name wrapped onto the next line
    return ["section", "name"], rows


def read_text_regex(raw: bytes, spec: dict) -> tuple:
    """Rows from page/PDF text with a regex that has named groups (name, and optionally id,
    date, city, address, type, website, email, phone). Optional 'between': [start, end]
    regexes cut the text to the part that holds the list."""
    if spec.get("raw_html"):          # match against the page's HTML itself (cards/lists that aren't tables)
        import html as htmlmod
        rx = re.compile(spec["row_regex"], re.I | re.S)
        groups = list(rx.groupindex)
        names = {"id": "reference"}
        text = decode_bytes(raw)
        clean = lambda v: re.sub(r"\s+", " ", htmlmod.unescape(re.sub(r"<[^>]+>", " ", v or ""))).strip()
        rows = [[clean(m.group(g)) for g in groups] for m in rx.finditer(text)]
        if spec.get("section_regex"):
            # headings in the page ("License Type A", "Under Banking License"): each row gets the
            # last heading above it, as a "section" column (use type_column / exclude_column on it)
            heads = [(h.start(), clean(h.group(h.lastindex or 0))) for h in re.finditer(spec["section_regex"], text, re.I | re.S)]
            starts = [m.start() for m in rx.finditer(text)]
            for row, at in zip(rows, starts):
                row.append(next((h for pos, h in reversed(heads) if pos < at), ""))
            return [names.get(g, g) for g in groups] + ["section"], rows
        return [names.get(g, g) for g in groups], rows
    lines = page_text_lines(raw)
    if spec.get("between"):
        start, end = spec["between"]
        i = next((k for k, l in enumerate(lines) if re.search(start, l, re.I)), 0)
        j = next((k for k, l in enumerate(lines[i + 1:], i + 1) if end and re.search(end, l, re.I)), len(lines))
        lines = lines[i:j]
    rx = re.compile(spec["row_regex"], re.I if spec.get("ignore_case", True) else 0)
    groups = list(rx.groupindex)
    names = {"id": "reference", "date": "date", "city": "city", "address": "address", "type": "type",
             "website": "website", "email": "email", "phone": "phone", "name": "name"}
    headers = [names.get(g, g) for g in groups]
    text = "\n".join(lines) if spec.get("multiline") else None
    rows = []
    if text is None and spec.get("section_regex"):
        # lists split by headings ("Authorized Dealers", "Non-Active Licensees"): each row also gets
        # the heading it sits under, as a "section" column (use exclude_column / type_column on it)
        sec_rx, section = re.compile(spec["section_regex"], re.I), ""
        for l in lines:
            m = rx.search(l)
            if m:
                rows.append([re.sub(r"\s+", " ", m.group(g) or "").strip() for g in groups] + [section])
            elif sec_rx.search(l):
                section = l.strip()
        return headers + ["section"], rows
    for m in (rx.finditer(text) if text is not None else (m for l in lines for m in [rx.search(l)] if m)):
        rows.append([re.sub(r"\s+", " ", m.group(g) or "").strip() for g in groups])
    return headers, rows


def hkey(s) -> str:
    """Column-name key: lower case, letters and digits only (any script, so Japanese
    headers survive). The same as norm_key for plain ASCII names."""
    return re.sub(r"[\W_]", "", str(s).lower())


def _col(headers: list, names: list, override=None):
    idx = {}
    for i, h in enumerate(headers):
        idx.setdefault(hkey(h), i)
    for n in ([override] if override else []) + names:
        if n and hkey(n) in idx:
            return idx[hkey(n)]
    if override and hkey(override):   # an override may give just the start of a long column title
        for i, h in enumerate(headers):
            if hkey(h).startswith(hkey(override)):
                return i
    return None


NON_TARGET = re.compile(r"insur|seguro|assur|réassur|reinsur|pension|AFP\b|fondo|fund\b|funds|mutual fund|sociedades? de inversi|"
                        r"securit|valores|bolsa|stock|broker|corretaje|leasing|arrendamiento|factoring|cooperativ|"
                        r"credit union|microfinan|microcr|mutuelle|caisse populaire|pawn|empeño|asegurad", re.I)


def guess_name_column(headers: list, rows: list):
    """The column that most looks like firm names, for tables whose name column has an unusual title."""
    skip = re.compile(r"addr|adres|direcc|endere|date|fecha|data|tel|phone|mail|web|site|url|no\.?$|n°|nº|"
                      r"number|num|code|cod|status|estado|type|tipo|city|ciudad|country|pa[ií]s|^#$|^s/?n$|sl\.?no", re.I)
    best, score = None, 0.0
    sample = [r for r in rows[:200] if any(r)]
    if not sample:
        return None
    for i, h in enumerate(headers):
        if skip.search(str(h).strip()):
            continue
        vals = [r[i] for r in sample if i < len(r) and r[i]]
        if len(vals) < max(2, len(sample) // 3):
            continue
        good = sum(1 for v in vals if re.search(r"[^\W\d_]{3}", v) and not re.fullmatch(r"[\d\W]+", v)
                   and len(v) < 160 and not re.search(r"^https?://|@", v))
        uniq = len(set(vals)) / len(vals)
        sc = good / len(sample) * (0.5 + 0.5 * uniq)
        if sc > score:
            best, score = i, sc
    return best if score >= 0.5 else None


class _Tables(__import__("html.parser", fromlist=["HTMLParser"]).HTMLParser):
    """Every <table> on a page as a list of rows of cell texts (links kept as text)."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self._stack, self._row, self._cell = [], [], None, None
        self.sections, self._heading, self._htext = [], "", None

    def handle_starttag(self, tag, attrs):
        if tag in ("h1", "h2", "h3", "h4", "h5", "caption") and self._cell is None:
            self._htext = []
        if tag == "table":
            self._stack.append([])
            self._secstack = getattr(self, "_secstack", [])
            self._secstack.append(self._heading)
        elif tag == "tr" and self._stack:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("h1", "h2", "h3", "h4", "h5", "caption") and self._htext is not None:
            t = re.sub(r"\s+", " ", "".join(self._htext)).strip()
            if t:
                self._heading = t
                if tag == "caption" and getattr(self, "_secstack", None):
                    self._secstack[-1] = t
            self._htext = None
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None and self._stack:
            if any(self._row):
                self._stack[-1].append(self._row)
            self._row = None
        elif tag == "table" and self._stack:
            self.tables.append(self._stack.pop())
            self.sections.append(self._secstack.pop() if getattr(self, "_secstack", None) else "")

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)
        if self._htext is not None:
            self._htext.append(data)


def read_html_table(raw: bytes, spec: dict) -> tuple:
    """(headers, rows) of the table whose header row matches spec['table_headers'] (regex)
    and not spec['table_exclude']; the largest table if neither is given."""
    p = _Tables()
    p.feed(decode_bytes(raw))
    want = re.compile(spec["table_headers"], re.I) if spec.get("table_headers") else None
    skip = re.compile(spec["table_exclude"], re.I) if spec.get("table_exclude") else None
    best, merged, mhead = None, [], None
    for t, sec in zip(p.tables, p.sections):
        if not t:
            continue
        head = " | ".join(t[0])
        if want and not want.search(head):
            continue
        if skip and (skip.search(head) or skip.search(sec)):
            continue
        if spec.get("all_tables"):
            if spec.get("columns"):     # tables with differently worded headers: line up by position
                cols = list(spec["columns"])
                mhead = cols + ["section"]
                merged += [(r + [""] * len(cols))[:len(cols)] + [sec] for r in t[1:]]
                continue
            mhead = mhead or t[0] + ["section"]
            merged += [_align(r, t[0], mhead[:-1]) + [sec] for r in t[1:]]
            continue
        if best is None or len(t) > len(best):
            best = t
    if spec.get("all_tables") and merged:
        return mhead, merged
    if not best:
        raise RuntimeError(f"no matching table on the page; table headers were: "
                           f"{[' | '.join(t[0])[:120] for t in p.tables if t]}")
    if spec.get("name_column"):          # a note or title row above the real header row
        return _header_split(best, (spec["name_column"],))
    return best[0], best[1:]


def _iso(s: str) -> str:
    """Dates like 2026-10-31, 31.10.2026 or 31/10/2026 -> 2026-10-31 ('' if none)."""
    s = (s or "").strip()
    m = re.match(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.match(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", s)
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    months = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                          "nov", "dec"], 1)}
    m = re.match(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})", s)            # June 23, 2026
    if m and m.group(1).lower() in months:
        return f"{m.group(3)}-{months[m.group(1).lower()]:02d}-{int(m.group(2)):02d}"
    m = re.match(r"(\d{1,2})\s+([A-Za-z]{3})[a-z]*\.?,?\s+(\d{4})", s)            # 23 June 2026
    if m and m.group(2).lower() in months:
        return f"{m.group(3)}-{months[m.group(2).lower()]:02d}-{int(m.group(1)):02d}"
    return ""


def parse_nbs_psd2(raw: bytes, spec: dict, country: str, regulator: str) -> tuple:
    """Slovakia (NBS) PSD2 feed: {"institutions": [{name, id, national_id, address,
    licenses: [{<type code>, <valid from>, <valid to>, scopes...}]}]}.
    Keeps licences whose type code is in spec['licence_codes']."""
    import datetime as dt
    import json
    today = spec.get("_today") or dt.date.today().isoformat()
    wanted = spec.get("licence_codes") or {"PI": "Payment institution", "EM": "E-money institution",
                                           "AISP": "Account information service provider"}
    doc = json.loads(decode_bytes(raw))
    insts = doc.get("institutions") if isinstance(doc, dict) else None
    if not isinstance(insts, list):
        insts = _records_in_json(doc)
    out, code_counts = [], {}
    for inst in insts:
        if not isinstance(inst, dict):
            continue
        name = str(inst.get("name") or "").strip()
        lic = inst.get("licenses") or inst.get("licences") or []
        types, actives, froms, ends = [], [], [], []
        for l in lic if isinstance(lic, list) else []:
            if not isinstance(l, dict):
                continue
            code = next((str(v) for k, v in l.items() if isinstance(v, str) and v in CODES_ALL), None)
            if code is None:  # fall back to the usual key names
                code = str(l.get("type") or l.get("license") or l.get("code") or "")
            code_counts[code] = code_counts.get(code, 0) + 1
            if code not in wanted:
                continue
            vf = next((_iso(str(v)) for k, v in l.items() if "from" in k.lower() or k.lower().endswith("od")), "")
            vt = next((_iso(str(v)) for k, v in l.items() if re.search(r"(^|_)to$|until|till|valid_?to|do$", k.lower())), "")
            types.append(wanted[code])
            froms.append(vf)
            ends.append(vt)
            actives.append(not vt or vt >= today)
        if not types or not name:
            continue
        active = any(actives)
        ref = str(inst.get("national_id") or inst.get("id") or "")
        addr = str(inst.get("address") or "")
        city = re.sub(r"^\d{3}\s?\d{2}\s*", "", addr.rsplit(",", 1)[-1].strip()) if "," in addr else ""
        out.append(Record(
            key=f"nat_{country.lower()}:{ref or norm_key(name)}", source=f"nat_{country.lower()}",
            jurisdiction=country, regulator=regulator, name=name,
            licence_type=" + ".join(sorted(set(types))), active=active,
            status_detail="NBS licence" + ("" if active else f" ended {max(e for e in ends if e)}"),
            status_date=min((f for f in froms if f), default=""), reference=ref,
            city=city, register_url=spec.get("register_url") or spec["url"],
            extra={"address": addr},
        ))
    info = {"headers": ["institutions[].licenses[]"], "columns": {"type": "licence code"},
            "rows": len(insts), "kept": len(out),
            "type_values": sorted(code_counts.items(), key=lambda kv: -kv[1])}
    return out, info


CODES_ALL = {"AISP", "APS", "B", "EM", "EUAISP", "EUB", "EUEM", "EUPI", "PI", "PZB", "PZPI"}


_COUNTRY_ALIASES = {"czech republic": "CZ", "slovak republic": "SK", "the netherlands": "NL", "holland": "NL",
                    "great britain": "GB", "united kingdom": "GB", "uk": "GB", "republic of ireland": "IE",
                    "luxemburg": "LU", "liechstenstein": "LI", "russian federation": "RU", "korea": "KR",
                    "republic of korea": "KR", "usa": "US", "united states of america": "US", "hellas": "GR"}


def country_code(value: str) -> str:
    """ISO-2 code from a code or an English country name ("IRELAND", "Czechia", "IE")."""
    from ..countries import COUNTRY_NAMES
    v = re.sub(r"\s+", " ", (value or "").strip())
    if len(v) == 2 and v.isalpha():
        return v.upper()
    low = v.lower()
    if low in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[low]
    for code, name in COUNTRY_NAMES.items():
        if name.lower() == low:
            return code
    return ""


def parse_file(raw: bytes, spec: dict, country: str, regulator: str) -> tuple:
    """Return (records, info) for one downloaded file."""
    if raw[:1] in (b"<", b" ", b"\n", b"\r") and len(raw) < 20000 and _bot_wall(decode_bytes(raw[:4000])):
        raise RuntimeError("blocked by the site's bot protection / captcha (not bypassed)")
    if spec.get("format") == "nbs_psd2":
        return parse_nbs_psd2(raw, spec, country, regulator)
    if spec.get("format") == "tw_head_offices":
        return parse_tw_head_offices(raw, spec, country, regulator)
    import datetime as dt
    today = spec.get("_today") or dt.date.today().isoformat()
    fmt = spec.get("format")
    if fmt == "html_table":
        headers, rows = read_html_table(raw, spec)
    elif fmt == "pdf_table":
        headers, rows = read_pdf_table(raw, spec)
    elif fmt == "text_regex":
        headers, rows = read_text_regex(raw, spec)
    elif fmt == "text_names":
        headers, rows = read_text_names(raw, spec)
    elif fmt == "pdf_sections":
        headers, rows = read_pdf_sections(raw, spec)
    elif fmt == "statement":
        headers, rows = read_statement(raw, spec)
    else:
        headers, rows = read_table(raw, spec.get("sheets", "first"))
    if spec.get("columns") and not spec.get("all_tables"):   # a table without a header row: name the columns here
        rows = [headers] + rows
        headers = list(spec["columns"]) + [""] * max(0, len(headers) - len(spec["columns"]))
    elif spec.get("name_column") and _col(headers, [], spec["name_column"]) is None:
        # the real header row is further down (title lines above it)
        allrows = [headers] + rows
        for i, r in enumerate(allrows[:40]):
            if _col(r, [], spec["name_column"]) is not None:
                headers, rows = r, allrows[i + 1:]
                break
    if spec.get("_join"):              # add the columns of a second file, matched on a shared column
        jheaders, jmap, on = spec["_join"]
        k = _col(headers, [], on)
        if k is None:
            raise RuntimeError(f"join column {on!r} not in {headers}")
        headers = list(headers) + list(jheaders)
        rows = [list(r) + list(jmap.get(norm_key(r[k] if k < len(r) else ""), [""] * len(jheaders))) for r in rows]
    if spec.get("continuation_of"):
        # Registers where a firm's later history (licence re-issued, withdrawn ...) sits on extra rows
        # under it: rows whose 'continuation_of' column doesn't look like a new entry ('entry_pattern')
        # are folded into a "notes" column of the entry above, so a withdrawal isn't lost.
        k = _col(headers, [], spec["continuation_of"])
        entry = re.compile(spec.get("entry_pattern") or r"^\d+\.?$")
        if k is not None:
            merged = []
            for r in rows:
                if k < len(r) and entry.search(r[k].strip()):
                    merged.append(list(r) + [""] * (len(headers) - len(r)) + [""])
                elif merged:
                    merged[-1][-1] = (merged[-1][-1] + " " + " ".join(c for c in r if c.strip())).strip()
            headers, rows = list(headers) + ["notes"], merged
    if spec.get("squeeze"):            # PDFs with merged cells: drop the empty cells and line up by position
        headers = [h for h in headers if h.strip()]
        rows = [[x for x in r if x.strip()] for r in rows]
    c = {
        "name": _col(headers, NAME_COLS, spec.get("name_column")),
        "type": _col(headers, TYPE_COLS, spec.get("type_column")),
        "id": _col(headers, ID_COLS, spec.get("id_column")),
        "lei": _col(headers, LEI_COLS, spec.get("lei_column")),
        "city": _col(headers, CITY_COLS, spec.get("city_column")),
        "date": _col(headers, DATE_COLS, spec.get("date_column")),
        "status": _col(headers, STATUS_COLS, spec.get("status_column")),
        "website": _col(headers, WEB_COLS, spec.get("website_column")),
        "email": _col(headers, EMAIL_COLS, spec.get("email_column")),
        "phone": _col(headers, PHONE_COLS, spec.get("phone_column")),
        "country": _col(headers, [], spec.get("country_column")) if spec.get("country_column") else None,
        "regulator": _col(headers, [], spec.get("regulator_column")) if spec.get("regulator_column") else None,
        "address": _col(headers, ADDRESS_COLS, spec.get("address_column")),
        "end": _col(headers, END_COLS),
        "exclude": _col(headers, [], spec.get("exclude_column")) if spec.get("exclude_column") else None,
        "require": _col(headers, [], spec.get("require_column")) if spec.get("require_column") else None,
    }
    info = {"headers": headers, "columns": {k: (headers[v] if v is not None else None) for k, v in c.items()},
            "rows": len(rows)}
    if c["name"] is None:
        c["name"] = guess_name_column(headers, rows)
        info["columns"]["name"] = f"(guessed) {headers[c['name']]}" if c["name"] is not None else None
    if c["name"] is None:
        raise RuntimeError(f"{country}: no name column found; headers are {headers}")

    def get(row, k):
        i = c[k]
        return row[i].strip() if i is not None and i < len(row) else ""

    patterns = [(re.compile(p, re.I), t) for p, t in (spec.get("type_patterns") or {}).items()]
    fixed_type = spec.get("licence_type")
    exclude = re.compile(spec["exclude_pattern"], re.I) if spec.get("exclude_pattern") else None
    require = re.compile(spec["require_pattern"], re.I | re.S) if spec.get("require_pattern") else None
    prefix = spec.get("_prefix") or "nat"
    vertical = spec.get("_vertical")
    codes = spec.get("_codes") or {}
    out = {}
    type_values = {}
    for row in rows:
        name = get(row, "name")
        if spec.get("name_strip"):          # e.g. "Bayba Financial Services LtdStatus: Active"
            name = re.sub(spec["name_strip"], "", name, flags=re.I).strip()
        if name and spec.get("name_exclude") and re.search(spec["name_exclude"], name, re.I):
            continue                      # e.g. holding companies listed alongside banks
        if not name or len(name) < 3 or not re.search(r"[^\W\d_]{2}", name) or re.fullmatch(r"\(?[a-zçğışöü]\)?", name):
            continue                      # blank, sub-header rows such as "(a)", or numbers only
        raw_type = get(row, "type")
        if codes and raw_type in codes:
            raw_type = f"{raw_type} {codes[raw_type]}"
        type_values[raw_type] = type_values.get(raw_type, 0) + 1
        if exclude:
            hay = get(row, "exclude") if c["exclude"] is not None else (
                raw_type if c["type"] is not None else " ".join(row))
            if exclude.search(hay):
                continue
        ltype = fixed_type
        if patterns:
            hay = " ".join(row) if spec.get("type_from_row") else (raw_type or " ".join(row))
            ltype = next((t for p, t in patterns if p.search(hay)), None) if not fixed_type else fixed_type
            # A mapping can promote particular permissions while retaining all
            # other rows from the same official register.
            ltype = ltype or spec.get("default_type")
        if not fixed_type and not patterns:
            # a mixed list with no mapping given: keep the regulator's own type, minus clearly
            # out-of-scope sectors (insurance, pensions, funds, securities, leasing, credit unions)
            if NON_TARGET.search(raw_type or "") and not spec.get("keep_all"):
                continue
            ltype = raw_type or spec.get("default_type") or "Licensed financial institution"
        for pat, otype in (spec.get("type_overrides") or {}).items():
            if re.search(pat, get(row, "exclude") or raw_type, re.I):
                ltype = otype
                break
        if not ltype:
            continue
        if require is not None:
            if not require.search(get(row, "require") if c["require"] is not None else " ".join(row)):
                continue  # e.g. an Australian licence that doesn't cover market making in derivatives
        elif c["require"] is not None and not get(row, "require"):
            continue  # e.g. no Lithuanian company code = foreign firm passporting in
        jur = country
        if c["country"] is not None:
            jur = country_code(get(row, "country")) or ""
            if not jur:
                continue
        ref = get(row, "id")
        name = re.sub(r"(\s*([\^#*]+|※\d*|\(\d\)|\[\d+\]))+$", "", name).strip()   # footnote marks: "^", "#", "※1"
        if re.fullmatch(r'["“„«].*["”»]', name):      # a name given in quotes: "eMoney Georgia"
            name = name[1:-1].strip()
        key = f"{prefix}_{country.lower()}:{spec.get('id_namespace', '')}{ref or norm_key(name) or hkey(name)}"
        status = get(row, "status")
        inactive_rx = re.compile(spec["inactive_pattern"], re.I) if spec.get("inactive_pattern") else INACTIVE_RE
        active = not (status and inactive_rx.search(status))
        status = status[:160]
        end = _iso(get(row, "end"))
        if end and end < today:
            active = False
            status = status or f"valid till {end}"
        if key in out:  # same firm on several registers
            r = out[key]
            types = sorted(set(r.licence_type.split(" + ")) | {ltype})
            r.licence_type = " + ".join(types)
            r.active = r.active or active
            if vertical:
                from ..model import guess_business_type
                r.extra["business_type"] = guess_business_type(r.name, r.licence_type, vertical, r.website)
            continue
        extra = {k: v for k, v in (("phone", get(row, "phone")), ("address", get(row, "address"))) if v}
        if vertical:
            from ..model import guess_business_type
            extra["vertical"] = vertical
            extra["business_type"] = guess_business_type(name, " ".join((ltype, raw_type, get(row, "require")[:5000])),
                                                         vertical, get(row, "website"))
        out[key] = Record(
            key=key, source=f"{prefix}_{country.lower()}", jurisdiction=jur,
            regulator=get(row, "regulator") or spec.get("regulator") or regulator,
            name=name, licence_type=ltype, active=active,
            status_detail=" / ".join(x for x in (
                raw_type if spec.get("type_in_status", True) else "", get(row, "exclude"), status
            ) if x) or f"{spec.get('regulator') or regulator} register",
            status_date=_iso(get(row, "date")) or get(row, "date")[:10], reference=ref, lei=get(row, "lei"),
            city=get(row, "city"), register_url=spec.get("register_url") or spec["url"],
            website=_first_site(get(row, "website")), email=get(row, "email").lower(),
            extra=extra,
        )
    info["type_values"] = sorted(type_values.items(), key=lambda kv: -kv[1])[:40]
    info["kept"] = len(out)
    return list(out.values()), info


def render_registry_shell(ctx: Context, url: str, raw: bytes) -> bytes:
    """Render a public JavaScript app shell only after a successful direct read."""
    import requests
    from ..http import robots_allowed
    from urllib.parse import urlsplit

    key = os.environ.get("FIRECRAWL_API_KEY")
    if not key or not url.startswith("https://"):
        return raw
    page = decode_bytes(raw)
    shell = re.search(r"""<app-root\b[^>]*>\s*</app-root>|<div\b[^>]*\bid=["'](?:app|root|__next)["'][^>]*>\s*</div>""", page, re.I)
    if not shell or not re.search(r"<script\b[^>]*\bsrc=", page, re.I):
        return raw
    if _bot_wall(page) or re.search(r"sucuri_cloudproxy|captcha|cf-chl-|access denied|type=[\"']password", page, re.I):
        return raw
    if not robots_allowed(ctx.session, url, "FirecrawlAgent") or not robots_allowed(ctx.session, url):
        return raw
    response = requests.post("https://api.firecrawl.dev/v2/scrape",
                             headers={"Authorization": f"Bearer {key}"},
                             json={"url": url, "formats": ["rawHtml"], "proxy": "basic",
                                   "maxAge": 0, "timeout": 30000},
                             timeout=(5, 40), allow_redirects=False)
    response.raise_for_status()
    payload = response.json()
    data = payload.get("data") or {}
    meta = data.get("metadata") or {}
    rendered = data.get("rawHtml")
    if (not payload.get("success") or not isinstance(rendered, str) or not rendered.strip()
            or meta.get("statusCode") != 200 or _bot_wall(rendered)
            or urlsplit(meta.get("url") or url).netloc != urlsplit(url).netloc):
        raise RuntimeError("Firecrawl returned no verified registry page")
    ctx.log.info("Rendered public registry page with Firecrawl: %s", url)
    return rendered.encode("utf-8")


class NationalSource(Source):
    """One country's own register."""

    def __init__(self, country: str, cfg: dict):
        self.country = country.upper()
        self.cfg = cfg
        self.regulator = cfg.get("regulator", self.country)
        self.name = f"nat_{self.country.lower()}"
        self.label = f"{self.country} national register ({self.regulator})"
        import hashlib
        import json
        self.fingerprint = hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:16]
        self.min_hours = (cfg or {}).get("min_hours")

    prefix = "nat"
    vertical = None

    def _spec(self, spec: dict) -> dict:
        return {**spec, "_prefix": self.prefix, "_vertical": self.vertical}

    @staticmethod
    def _get(ctx: Context, url: str, accept: str = "") -> bytes:
        r = ctx.session.get(url, timeout=(15, 90), headers={
            "User-Agent": "Mozilla/5.0 (compatible; licence-tracker)",
            "Accept": accept or "text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,"
                                "application/json,text/html,*/*"})
        r.raise_for_status()
        return r.content

    @staticmethod
    def _post(ctx: Context, url: str, body) -> bytes:
        """The search request a register's own page sends to show its list (same URL, same JSON body)."""
        r = ctx.session.post(url, json=body, timeout=(15, 90), headers={
            "User-Agent": "Mozilla/5.0 (compatible; licence-tracker)", "Accept": "application/json",
            "X-Requested-With": "XMLHttpRequest"})
        r.raise_for_status()
        return r.content

    @staticmethod
    def _apex_irr(ctx: Context, spec: dict) -> bytes:
        """An Oracle APEX "interactive report" register (e.g. the FSC Mauritius public register).
        Opens the page as a browser does (the session is kept in a cookie and the page's hidden
        fields), then asks for each further page of 50 rows exactly as the page's own "next" button
        does (POST wwv_flow.ajax). Returns all rows as one HTML table, read like any other table."""
        import time as _t
        import html as _h
        from urllib.parse import urljoin
        hdr = {"User-Agent": "Mozilla/5.0 (compatible; licence-tracker)", "Accept": "text/html,*/*"}
        r = ctx.session.get(spec["url"], timeout=(15, 90), headers=hdr)
        if _bot_wall(r.text):
            raise RuntimeError("blocked by the site's bot protection (not bypassed)")
        r.raise_for_status()
        page = r.text

        def val(pat):
            m = re.search(pat, page)
            if not m:
                raise RuntimeError(f"APEX page field not found: {pat[:40]}")
            return _h.unescape(m.group(1))
        flow = val(r'name="p_flow_id" value="([^"]+)"')
        step = val(r'name="p_flow_step_id" value="([^"]+)"')
        inst = val(r'name="p_instance" value="([^"]+)"')
        prot = val(r'id="pPageItemsProtected" value="([^"]*)"')
        salt = val(r'value="([^"]*)" id="pSalt"')
        region = spec["apex_irr"] if isinstance(spec["apex_irr"], str) else "OPR"
        ws = val(r'id="%s_worksheet_id" value="([^"]+)"' % region)
        rep = val(r'id="%s_report_id" value="([^"]+)"' % region)
        ajax = val(r'interactiveReport\(\{"regionId":"%s".*?"ajaxIdentifier":"([^"]+)"' % region)
        items = list(dict.fromkeys(re.findall(r'name="(P%s_[A-Z0-9_]+)"' % step, page)))
        preset = spec.get("apex_items") or {}
        import json as _j
        p_json = _j.dumps({"pageItems": {"itemsToSubmit": [{"n": n, "v": preset.get(n, "")} for n in items],
                                         "protected": prot, "rowVersion": "", "formRegionChecksums": []},
                           "salt": salt}, separators=(",", ":"))
        ajax_url = urljoin(r.url, "/ords/wwv_flow.ajax") if "/ords/" in r.url else urljoin(r.url, "wwv_flow.ajax")
        head, body, seen = "", [], set()
        size = int(spec.get("apex_page_size", 50))
        for n in range(int(spec.get("apex_max_pages", 200))):
            form = {"p_flow_id": flow, "p_flow_step_id": step, "p_instance": inst, "p_debug": "",
                    "p_request": "PLUGIN=" + ajax, "p_widget_name": "worksheet", "p_widget_mod": "ACTION",
                    "p_widget_action": "PAGE", "p_widget_num_return": str(size),
                    "p_widget_action_mod": f"pgR_min_row={1 + n * size}max_rows={size}rows_fetched={size}",
                    "x01": ws, "x02": rep, "p_json": p_json}
            rr = ctx.session.post(ajax_url, data=form, timeout=(15, 90), headers={
                **hdr, "X-Requested-With": "XMLHttpRequest", "Referer": r.url,
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
            rr.raise_for_status()
            m = re.search(r'<table[^>]*a-IRR-table[^>]*>(.*?)</table>', rr.text, re.S)
            if not m:
                break
            rows = re.findall(r"<tr\b.*?</tr>", m.group(1), re.S)
            if not head:
                head = next((x for x in rows if "<th" in x), "")
            data = [x for x in rows if "<td" in x and x not in seen]
            if not data:
                break
            seen.update(data)
            body.extend(data)
            if len(data) < size:
                break
            _t.sleep(float(spec.get("apex_pause", 0.7)))
        if not body:
            raise RuntimeError("APEX report returned no rows")
        return ("<table>" + head + "".join(body) + "</table>").encode("utf-8")

    def _fetch_multi(self, ctx: Context, spec: dict, label: str, status: dict) -> tuple:
        """Lists spread over numbered pages ('paginate': {start, step, max, marker}; the url holds
        {page}), or several addresses tried in turn until one gives firms ('fallback_urls').
        Returns (records, info, error or None, last raw page)."""
        from ..http import robots_allowed
        import hashlib
        if spec.get("paginate"):
            last = ([], {}, RuntimeError("no address"), b"")
            for url in [spec["url"]] + list(spec.get("fallback_urls") or []):
                last = self._paginate(ctx, {**spec, "url": url}, label, status)
                if last[2] is None:
                    if url != spec["url"]:
                        status[label] += " (fallback address)"
                    return last
            return last
        if spec.get("fallback_urls"):
            last_err, raw = None, b""
            for url in [spec["url"]] + list(spec["fallback_urls"]):
                if not robots_allowed(ctx.session, url):
                    last_err = RuntimeError(f"{url} is disallowed by robots.txt")
                    continue
                try:
                    raw = self._get(ctx, url, _accept(spec))
                    got, info = parse_file(raw, self._spec({**spec, "url": url}), self.country, self.regulator)
                    if got:
                        status[label] = f"ok: {len(got)} firms" + (" (fallback address)" if url != spec["url"] else "")
                        return got, info, None, raw
                    last_err = RuntimeError("no firms matched")
                except Exception as e:
                    last_err = e
            return [], {}, last_err, raw
        return [], {}, RuntimeError("nothing to fetch"), b""

    def _paginate(self, ctx: Context, spec: dict, label: str, status: dict) -> tuple:
        from ..http import robots_allowed
        import hashlib
        pg = spec["paginate"]
        start, step, most = int(pg.get("start", 1)), int(pg.get("step", 1)), int(pg.get("max", 200))
        marker = re.compile(pg["marker"], re.I | re.S) if pg.get("marker") else None
        out, info, seen, raw, pages, quiet = {}, {}, set(), b"", 0, 0
        first_url = spec["url"].replace("{page}", str(start))
        if not robots_allowed(ctx.session, first_url):
            return [], {}, RuntimeError(f"{first_url} is disallowed by robots.txt"), b""
        # WordPress registers (e.g. the Egyptian FRA) explicitly mark the current and
        # last numbered pages. Different pages may contain identical firms.
        last_number = None
        for n in range(most):
            number = start + n * step
            url = spec["url"].replace("{page}", str(number))
            if not robots_allowed(ctx.session, url):
                return [], info, RuntimeError(f"page {number} is disallowed by robots.txt"), raw
            try:
                raw = self._get(ctx, url, _accept(spec))
            except Exception as e:
                if pages and last_number is None and getattr(getattr(e, "response", None), "status_code", None) in (404, 410):
                    break
                return [], info, RuntimeError(f"page {number}: {e}"), b""
            pages += 1
            page_html = decode_bytes(raw)
            current = re.search(r'<span\b[^>]*class=["\']page-numbers current["\'][^>]*>\s*(\d+)\s*</span>', page_html, re.I)
            if current or last_number is not None:
                if not current or int(current[1]) != number:
                    return [], info, RuntimeError(f"expected register page {number}; pagination did not match"), raw
                links = re.findall(r'<a\b[^>]*class=["\']page-numbers["\'][^>]*>\s*(\d+)\s*</a>', page_html, re.I)
                last_number = max([last_number or number, number, *map(int, links)])
                try:
                    got, info = parse_file(raw, self._spec({**spec, "url": url}), self.country, self.regulator)
                except Exception as e:
                    return [], info, RuntimeError(f"page {number}: {e}"), raw
                for rec in got:
                    out.setdefault(rec.key, rec)
                if number == last_number:
                    break
                continue
            marks = set(marker.findall(decode_bytes(raw))) if marker else set()
            if not marks:
                marks = {hashlib.sha1(raw).hexdigest()}
            if not marks - seen:
                quiet += 1          # nothing new on this page: the end of the list (or a repeat)
                if quiet >= 2:
                    break
                continue
            quiet = 0
            seen |= marks
            try:
                got, info = parse_file(raw, self._spec({**spec, "url": url}), self.country, self.regulator)
            except Exception:
                got = []        # a page with none of the wanted licence types
            for rec in got:
                out.setdefault(rec.key, rec)
        if last_number is not None and number < last_number:
            return [], info, RuntimeError(f"stopped at page {number} of {last_number}"), raw
        if not out:
            return [], info, RuntimeError(f"no firms matched on {pages} pages"), raw
        status[label] = f"ok: {len(out)} firms from {pages} pages"
        return list(out.values()), {**info, "pages": pages}, None, raw


    def fetch(self, ctx: Context) -> list:
        from ..http import robots_allowed
        from .base import SourceNotReady
        recs, notes, problems, failed = {}, [], [], set()
        status = {}
        session = quick_session(ctx.session)
        ctx = Context(**{**ctx.__dict__, "session": session})
        last_hit = {}            # host -> when this source last read it (for robots.txt Crawl-delay)
        for spec in self.cfg.get("files") or []:
            if spec.get("enabled") is False:
                continue
            label = spec.get("label") or spec.get("url") or spec.get("page")
            if spec.get("probe") and not ctx.config.get("run_discovery_probes", True):
                status[label] = "disabled: discovery probe (current jurisdictions/data only)"
                continue
            first_url = spec.get("url") or spec.get("page") or ""
            if isinstance(first_url, (list, tuple)):          # several candidate pages
                first_url = first_url[0] if first_url else ""
            if isinstance(first_url, str) and first_url.startswith("http"):
                import time as _time
                from urllib.parse import urlparse as _up
                from ..http import crawl_delay
                host = _up(first_url).netloc
                wait = crawl_delay(first_url) - (_time.monotonic() - last_hit.get(host, -1e9))
                if wait > 0:
                    _time.sleep(wait)
                last_hit[host] = _time.monotonic()
            spec = {**spec, "_today": ctx.today}
            if spec.get("codes_url"):
                spec = {**spec, "_codes": fetch_codes(ctx, spec["codes_url"])}
            if spec.get("probe") and probed_recently(ctx, self.name, label):
                status[label] = "probe saved earlier this week"
                continue
            if spec.get("probe") and spec.get("follow") and FOLLOW_BUDGET["left"] <= 0:
                status[label] = "probe waiting for the next run (page budget used up)"
                continue
            if spec.get("page") and not spec.get("probe"):
                try:
                    spec = {**spec, "url": find_link(ctx, spec)}
                except Exception as e:
                    if spec.get("fallback_urls"):      # a known copy of the file, used when no newer link is found
                        ctx.log.info("%s: %s; using the fallback address", self.name, _short_error(e))
                        spec = {**spec, "url": spec["fallback_urls"][0], "fallback_urls": spec["fallback_urls"][1:]}
                    else:
                        problems.append(f"{label}: {e}")
                        status[label] = "file link not found: " + _short_error(e)[:200]
                        failed.add(label)
                        continue
            if spec.get("paginate") or spec.get("fallback_urls"):
                got, info, err, raw = self._fetch_multi(ctx, spec, label, status)
                if err is not None:
                    problems.append(f"{label}: {err}")
                    failed.add(label)
                    if raw:
                        save_raw(ctx, self.name, label, raw, spec.get("url", ""))
                    status.setdefault(label, "read failed: " + str(err)[:200])
                    notes.append((spec["url"], raw or b"", info, err))
                    continue
            else:
                try:
                    raw = ckan_datastore_file(ctx, spec) if spec.get("ckan_package") else None
                except Exception as e:
                    problems.append(f"{label}: {e}")
                    status[label] = _short_error(e)
                    failed.add(label)
                    continue
                if raw is None and not robots_allowed(ctx.session, spec["url"]):
                    problems.append(f"{label}: disallowed by the site's robots.txt")
                    status[label] = "blocked by robots.txt"
                    failed.add(label)
                    continue
                try:
                    if raw is None:
                        raw = (self._post(ctx, spec["url"], spec["post_json"]) if spec.get("post_json")
                               else self._apex_irr(ctx, spec) if spec.get("apex_irr")
                               else self._get(ctx, spec["url"], _accept(spec)))
                    if spec.get("join"):
                        j = spec["join"]
                        jh, jrows = read_table(self._get(ctx, j["url"]))
                        ji = _col(jh, [], j["on"])
                        if ji is None:
                            raise RuntimeError(f"join file has no {j['on']!r} column ({jh})")
                        spec = {**spec, "_join": (jh, {norm_key(r[ji]): r for r in jrows if ji < len(r)}, j["on"])}
                except Exception as e:
                    problems.append(f"{label}: {e}")
                    status[label] = _short_error(e)
                    failed.add(label)
                    continue
                err, info, got = None, {}, []
                if spec.get("probe"):
                    # not read yet: just keep a copy of the page (and of the pages it links to that look like
                    # registers) so a reader can be written for it
                    save_raw(ctx, self.name, label, raw, spec.get("url", ""))
                    n = follow_links(ctx, self.name, label, spec, raw) if spec.get("follow") else 0
                    status[label] = f"probe saved ({len(raw)} bytes, {n} linked pages)"
                    ctx.log.info("%s: %s saved for inspection (probe, %d linked pages)", self.name, label, n)
                    continue
                try:
                    try:
                        got, info = parse_file(raw, self._spec(spec), self.country, self.regulator)
                        if not got and not (spec.get("empty_pattern") and
                                            re.search(spec["empty_pattern"], decode_bytes(raw), re.I)):
                            raise RuntimeError("no firms matched")
                    except Exception:
                        if (spec.get("post_json") or spec.get("apex_irr") or spec.get("ckan_package")
                                or spec.get("format") not in {"html_table", "text_regex", "text_names"}):
                            raise
                        rendered = render_registry_shell(ctx, spec["url"], raw)
                        if rendered == raw:
                            raise
                        raw = rendered
                        got, info = parse_file(raw, self._spec(spec), self.country, self.regulator)
                    if not got:
                        if not spec.get("empty_pattern") or not re.search(spec["empty_pattern"], decode_bytes(raw), re.I):
                            raise RuntimeError("no firms matched")
                        status[label] = "register is empty (the regulator lists no firms of this type)"
                except Exception as e:
                    err = e
                    problems.append(f"{label}: {e}")
                    failed.add(label)
                    save_raw(ctx, self.name, label, raw, spec.get("url", ""))
                    status[label] = "read failed: " + str(e)[:200]
            notes.append((spec.get("url") or spec.get("register_url", ""), raw, info, err))
            if got:
                status.setdefault(label, f"ok: {len(got)} firms")
            for rec in got:
                rec.extra["file"] = label
                if rec.key in recs:
                    prev = recs[rec.key]
                    prev.licence_type = " + ".join(sorted(set(prev.licence_type.split(" + ")) |
                                                          set(rec.licence_type.split(" + "))))
                    prev.website = prev.website or rec.website
                    prev.email = prev.email or rec.email
                else:
                    recs[rec.key] = rec
        write_diagnostics(ctx, self.name, notes)
        write_status(ctx, self.country if self.prefix == "nat" else f"{self.country} ({self.vertical})", status)
        for p in problems:
            ctx.log.warning("%s: %s", self.name, p)
        if not recs and not problems:
            err = SourceNotReady(f"{self.label}: pages saved for inspection only (probe), no list yet")
            err.quiet = True
            raise err
        if not recs:
            raise SourceNotReady(f"{self.label}: nothing read ({'; '.join(problems)[:500]}); "
                                 f"see data/debug/{self.name}_sample.txt")
        if failed:
            # a file couldn't be read this time: keep its firms from the last good run, so a
            # temporary outage isn't reported as removals
            from ..store import load_snapshot
            from ..model import Record as _R
            import dataclasses
            fields = {f.name for f in dataclasses.fields(_R)}
            kept = 0
            for key, old in load_snapshot(ctx.data_dir, self.name).items():
                if (old.get("extra") or {}).get("file") in failed and key not in recs:
                    recs[key] = _R(**{k: v for k, v in old.items() if k in fields})
                    kept += 1
            if kept:
                ctx.log.info("%s: kept %d firms from the last run for the files that failed", self.name, kept)
            detail = "; ".join(f"{label}: {status.get(label, 'failed')}" for label in sorted(failed))
            ctx.source_warnings.append({"source": self.name, "message": detail, "retained": kept})
        return list(recs.values())


# month-name prefixes in English and the other languages registers publish in
# (Indonesian Mei/Agustus/Oktober/Desember, Spanish enero/abril/agosto/diciembre, French mai/juin/août)
_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9,
           "oct": 10, "nov": 11, "dec": 12, "mei": 5, "agu": 8, "okt": 10, "des": 12, "ene": 1, "abr": 4,
           "ago": 8, "dic": 12, "set": 9, "mai": 5, "aoû": 8, "aou": 8, "déc": 12, "fév": 2, "avr": 4}
_MONTH_RX = "|".join(sorted(_MONTHS, key=len, reverse=True))


def _date_key(url: str) -> tuple:
    """Newest-first sort key from a date in a file name/link text (2026-11-06, 06112026, 6-11-2026,
    'November 2026', '2026')."""
    from urllib.parse import unquote
    u = unquote(url)
    m = re.search(r"(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?([0-2]\d|3[01])(?!\d)", u)
    if m:
        return int(m.group(1)), int(m.group(2)), int(m.group(3))
    m = re.search(r"(?<!\d)([0-2]?\d|3[01])[-_.](0?[1-9]|1[0-2])[-_.](20\d{2})", u)
    if m:
        return int(m.group(3)), int(m.group(2)), int(m.group(1))
    m = re.search(r"(?<!\d)([0-2]\d|3[01])(0[1-9]|1[0-2])(20\d{2})(?!\d)", u)
    if m:
        return int(m.group(3)), int(m.group(2)), int(m.group(1))
    m = re.search(r"(?i)(?<!\d)([0-3]?\d)[\s_.-]+(?:de\s+)?(" + _MONTH_RX + r")[a-z]*[\s_.,-]*(?:de\s+)?(20\d{2})", u)
    if m:                                                             # 30-October-2026, 22 Agustus 2026
        return int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1))
    m = re.search(r"(?i)\b(" + _MONTH_RX + r")[a-z]*[\s_.-]*(?:de\s+)?(20\d{2})", u)
    if m:
        return int(m.group(2)), _MONTHS[m.group(1).lower()], 0
    m = re.search(r"/(\d{2})-(0[1-9]|1[0-2])-([0-3]\d)-[^/]*$", u)    # .../26-10-28-current-list.xlsx
    if m:
        return 2000 + int(m.group(1)), int(m.group(2)), int(m.group(3))
    m = re.search(r"(?<!\d)(20\d{2})(0[1-9]|1[0-2])(?!\d)", u)       # 202602
    if m:
        return int(m.group(1)), int(m.group(2)), 0
    m = re.search(r"(20\d{2})", u)
    return (int(m.group(1)), 0, 0) if m else (0, 0, 0)


def _accept(spec: dict) -> str:
    """Ask for HTML when an HTML page is wanted (some sites answer 404/406 to a CSV-first Accept)."""
    if spec.get("accept"):
        return spec["accept"]
    if spec.get("format") in ("html_table", "text_regex") or spec.get("probe"):
        return "text/html,application/xhtml+xml,*/*;q=0.8"
    return ""


def find_link(ctx: Context, spec: dict) -> str:
    """The file linked from spec['page'] whose address or link text matches spec['link_pattern'];
    the newest by the date in its name when several match (or the first, with link_pick: first)."""
    import html as htmlmod
    from urllib.parse import urljoin
    from ..http import robots_allowed
    pages = spec["page"] if isinstance(spec["page"], list) else [spec["page"]]
    chain = list(spec.get("link_chain") or [])
    if chain:
        # e.g. an index of editions -> the newest edition's own page -> the PDF on it:
        # each pattern but the last picks the next page to open, the last picks the file
        for i, pattern in enumerate(chain):
            step = {"page": pages, "link_pattern": pattern, "link_base": spec.get("link_base"),
                    "page_headers": spec.get("page_headers")}
            if i == len(chain) - 1 and spec.get("link_pick"):
                step["link_pick"] = spec["link_pick"]
            pages = [find_link(ctx, step)]
        return pages[0]
    rx = re.compile(spec["link_pattern"], re.I)
    found, errors = [], []
    for page in pages:            # several pages may link to the file; the newest link wins
        if not robots_allowed(ctx.session, page):
            errors.append(f"{page} is disallowed by robots.txt")
            continue
        try:
            r = ctx.session.get(page, timeout=90, headers={"User-Agent": "Mozilla/5.0 (compatible; licence-tracker)",
                                                           **(spec.get("page_headers") or {})})
            r.raise_for_status()
        except Exception as e:
            errors.append(f"{page}: {_short_error(e)}")
            continue
        body = r.text
        if body.lstrip()[:1] in "[{":          # a JSON API (WordPress media list, CKAN): addresses as plain text
            body = body.replace("\\/", "/").replace("<a", "<x")     # no anchors: every address is read as text
        for href, text in re.findall(r"""<a\b[^>]*?href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", body, re.I | re.S):
            href = htmlmod.unescape(href.strip())
            text = re.sub(r"<[^>]+>|\s+", " ", htmlmod.unescape(text)).strip()
            if rx.search(href) or rx.search(text):
                u = urljoin(page, href)
                if u not in [f[0] for f in found]:
                    found.append((u, text))
        if not found:      # JSON / API pages (e.g. a CKAN package_show): addresses in plain text
            for u in re.findall(r"""https?://[^\s"'<>\\]+""", body):
                if rx.search(u) and u not in [f[0] for f in found]:
                    found.append((u, ""))
        if not found and spec.get("link_base"):
            # a JSON API that gives the file as a bare path ("payments/providers/list-12-10-26.xlsx"),
            # served under a fixed address (link_base, e.g. the site's file manager)
            from urllib.parse import quote
            for v in re.findall(r'"([^"\\]{3,400})"', r.text):
                if rx.search(v) and not v.startswith("http"):
                    u = spec["link_base"].rstrip("/") + "/" + quote(v.lstrip("/"))
                    if u not in [f[0] for f in found]:
                        found.append((u, v))
    if not found:
        raise RuntimeError(f"no link matching {spec['link_pattern']!r} on {', '.join(pages)}"
                           + (f" ({'; '.join(errors)})" if errors else ""))
    if spec.get("link_pick") == "first":
        return found[0][0]
    return max(found, key=lambda f: max(_date_key(f[0]), _date_key(f[1])))[0]


def ckan_datastore_file(ctx: Context, spec: dict) -> bytes:
    """Read an official CKAN resource through its permitted data API.

    Some catalogues quite properly disallow crawling their presentation and
    download paths, while explicitly allowing ``/data/api/`` in robots.txt.
    The ASIC datasets are one such catalogue.  Asking CKAN for its current
    resource, then reading the public DataStore records, is both stable across
    weekly file-name changes and respects that published access policy.
    """
    import json
    from urllib.parse import quote_plus
    from ..http import robots_allowed

    package = str(spec.get("ckan_package") or "").strip()
    if not package:
        raise RuntimeError("CKAN package id is missing")
    api_base = str(spec.get("ckan_api_base") or "https://data.gov.au/data/api/3/action").rstrip("/")
    package_url = f"{api_base}/package_show?id={quote_plus(package)}"
    if not robots_allowed(ctx.session, package_url):
        raise RuntimeError(f"{package_url} is disallowed by robots.txt")
    response = ctx.session.get(package_url, timeout=(15, 90))
    response.raise_for_status()
    payload = response.json()
    if not payload.get("success"):
        raise RuntimeError("CKAN package metadata request was unsuccessful")

    wanted_format = str(spec.get("ckan_format") or "CSV").upper()
    wanted_name = str(spec.get("ckan_resource_name") or "current").lower()
    resources = (payload.get("result") or {}).get("resources") or []
    matches = [r for r in resources if r.get("state", "active") == "active"
               and r.get("datastore_active")
               and str(r.get("format") or "").upper() == wanted_format
               and wanted_name in str(r.get("name") or "").lower()]
    if not matches:
        raise RuntimeError(f"no active CKAN {wanted_format} resource matching {wanted_name!r}")
    resource = min(matches, key=lambda r: int(r.get("position") or 0))
    resource_id = str(resource.get("id") or "")
    if not resource_id:
        raise RuntimeError("CKAN resource has no id")

    page_size = min(max(int(spec.get("ckan_page_size", 10_000)), 1), 10_000)
    records, offset = [], 0
    seen = set()
    while True:
        data_url = (f"{api_base}/datastore_search?resource_id={quote_plus(resource_id)}"
                    f"&limit={page_size}&offset={offset}&sort=_id")
        if not robots_allowed(ctx.session, data_url):
            raise RuntimeError(f"{data_url} is disallowed by robots.txt")
        page = ctx.session.get(data_url, timeout=(15, 90))
        page.raise_for_status()
        result = page.json()
        if not result.get("success"):
            raise RuntimeError("CKAN DataStore request was unsuccessful")
        data = result.get("result") or {}
        batch = data.get("records") or []
        total = data.get("total")
        ids = {row.get("_id") for row in batch}
        if not isinstance(total, int) or None in ids or len(ids) != len(batch) or seen.intersection(ids):
            raise RuntimeError("CKAN DataStore returned inconsistent pagination")
        seen.update(ids)
        records.extend(batch)
        if len(records) == total:
            break
        if not batch or len(records) > total:
            raise RuntimeError("CKAN DataStore returned incomplete data")
        offset += len(batch)
    if not records:
        raise RuntimeError("CKAN DataStore returned no records")
    return json.dumps(records, ensure_ascii=False).encode("utf-8")


def fetch_codes(ctx: Context, url: str) -> dict:
    """Code list (e.g. institution type codes -> names) as {code: name}."""
    try:
        import json
        r = ctx.session.get(url, timeout=60)
        r.raise_for_status()
        rows = [_flatten(x) for x in _records_in_json(json.loads(decode_bytes(r.content)))]
        out = {}
        for row in rows:
            keys = {norm_key(k): k for k in row}
            code_k = next((keys[k] for k in ("code", "kod", "id", "value", "key") if k in keys), None)
            name_k = next((keys[k] for k in ("nameen", "name", "nazov", "description", "popis", "label", "text")
                           if k in keys), None)
            if code_k and name_k:
                out[str(row[code_k])] = str(row[name_k])
        return out
    except Exception as e:
        ctx.log.warning("code list %s not read: %s", url, e)
        return {}


_BUNDLES = {}


def _chain_bundle(url: str):
    """A CA bundle (certifi + the site's missing intermediate certificates, fetched from the
    'CA Issuers' address in its certificate), or None if that can't be done."""
    import ssl
    import tempfile
    from urllib.parse import urlparse
    host = urlparse(url).hostname
    if host in _BUNDLES:
        return _BUNDLES[host]
    _BUNDLES[host] = None
    import os
    from pathlib import Path
    extra = []
    # intermediate certificates kept in the repo (regtracker/certs): public CA certificates that some
    # government sites (e.g. the Bank of Mauritius) leave out of their chain
    for pem_file in sorted((Path(__file__).resolve().parent.parent / "certs").glob("*.pem")):
        extra.append(pem_file.read_text())
    try:
        import certifi
        import requests
        from cryptography import x509
        from cryptography.hazmat.primitives.serialization import Encoding
        from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID
        pem = ssl.get_server_certificate((host, urlparse(url).port or 443), timeout=20)
        cert = x509.load_pem_x509_certificate(pem.encode())
        for _ in range(3):   # walk up at most three issuers
            try:
                aia = cert.extensions.get_extension_for_oid(ExtensionOID.AUTHORITY_INFORMATION_ACCESS).value
            except x509.ExtensionNotFound:
                break
            urls = [d.access_location.value for d in aia
                    if d.access_method == AuthorityInformationAccessOID.CA_ISSUERS]
            if not urls:
                break
            data = requests.get(urls[0], timeout=20).content
            try:
                cert = x509.load_der_x509_certificate(data)
            except ValueError:
                try:
                    cert = x509.load_pem_x509_certificate(data)
                except ValueError:       # a .p7c bundle (PKCS#7), as some CAs publish
                    from cryptography.hazmat.primitives.serialization import pkcs7
                    try:
                        certs = pkcs7.load_der_pkcs7_certificates(data)
                    except ValueError:
                        certs = pkcs7.load_pem_pkcs7_certificates(data)
                    for c in certs[:-1]:
                        extra.append(c.public_bytes(Encoding.PEM).decode())
                    cert = certs[-1]
            extra.append(cert.public_bytes(Encoding.PEM).decode())
            if cert.issuer == cert.subject:
                break
    except Exception:
        pass                 # no direct connection or no CA Issuers address: the kept certificates may do
    if not extra:
        return None
    try:
        import certifi
        base = os.environ.get("REQUESTS_CA_BUNDLE") or certifi.where()
        f = tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False)
        f.write(open(base).read() + "\n" + "\n".join(extra))
        f.close()
        _BUNDLES[host] = f.name
    except Exception:
        return None
    return _BUNDLES[host]


_LEGACY = set()


def _bot_wall(text: str) -> bool:
    """A bot-protection challenge page (Incapsula / Imperva, Cloudflare) instead of the register."""
    head = (text or "")[:4000]
    return bool(re.search(r"Incapsula incident ID|_Incapsula_Resource|cf-chl-|Attention Required! \| Cloudflare|"
                          r"Just a moment\.\.\.</title>|/\.well-known/sgcaptcha/|sgcaptcha|"
                          r"captcha-delivery\.com|Request unsuccessful\. Incapsula", head))


def _legacy_adapter_class():
    import ssl
    from requests.adapters import HTTPAdapter

    class LegacyTLSAdapter(HTTPAdapter):
        """TLS for old government servers: allows legacy renegotiation and smaller DH keys
        (OpenSSL 3 refuses both by default). Certificate and host-name checks stay on."""
        def init_poolmanager(self, *a, **kw):
            ctx = ssl.create_default_context()
            try:
                import certifi
                ctx.load_verify_locations(certifi.where())
            except Exception:
                pass
            ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
            try:
                ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
            except ssl.SSLError:
                pass
            kw["ssl_context"] = ctx
            return super().init_poolmanager(*a, **kw)
    return LegacyTLSAdapter


def _LegacyTLSAdapter():
    return _legacy_adapter_class()()


def quick_session(base):
    """Same headers as the main session, but one retry and no long waits: these are many small
    government sites, and a dead one must not hold up the run."""
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
    if getattr(base, "_quick", False) or not isinstance(base, requests.Session):
        return base
    s = requests.Session()
    s.headers.update(base.headers)
    a = HTTPAdapter(max_retries=Retry(total=1, backoff_factor=2, status_forcelist=(502, 503, 504),
                                      allowed_methods=("GET", "HEAD")))
    s.mount("https://", a)
    s.mount("http://", a)
    s._quick = True
    orig = s.request

    def request(method, url, **kw):
        kw.setdefault("timeout", (15, 90))
        try:
            return orig(method, url, **kw)
        except requests.exceptions.SSLError as e:
            if re.search(r"legacy renegotiation|dh key too small|handshake failure|unsupported protocol|"
                         r"no protocols available|sslv3 alert", str(e), re.I):
                # an old server setup (legacy renegotiation, small DH keys): talk to it with an
                # older-compatible TLS setup; the certificate is still checked in full
                from urllib.parse import urlparse
                host = urlparse(url).hostname
                if host not in _LEGACY:
                    s.mount(f"https://{host}", _LegacyTLSAdapter())
                    _LEGACY.add(host)
                    try:
                        return orig(method, url, **kw)
                    except requests.exceptions.SSLError as e2:
                        e = e2
                if "certificate verify failed" not in str(e):
                    raise
            # many government sites don't send their intermediate certificate; fetch it from the
            # address in the site certificate (AIA) and verify again with it - verification stays on
            bundle = _chain_bundle(url)
            if not bundle:
                raise
            kw["verify"] = bundle
            return orig(method, url, **kw)
    s.request = request
    return s


def _short_error(e) -> str:
    t = str(e)
    m = re.search(r"(\d{3}) (?:Client|Server) Error", t)
    if m:
        return f"HTTP {m.group(1)}"
    if "SSLError" in t or "SSL:" in t:
        m = re.search(r"\[SSL: ([A-Z_]+)\]|(certificate verify failed[^)'\"]{0,80}|unsafe legacy renegotiation"
                      r"|dh key too small|wrong version number|handshake failure)", t, re.I)
        return "SSL error" + (f" ({(m.group(1) or m.group(2)).lower()})" if m else "")
    for k, v in (("Read timed out", "timeout"), ("ConnectTimeout", "timeout (connect)"), ("NameResolution", "DNS: no such site"),
                 ("SSLError", "SSL error"), ("ConnectionRefused", "connection refused"), ("RemoteDisconnected", "disconnected"),
                 ("Max retries exceeded", "connection failed")):
        if k in t:
            return v
    return t[:160]


def write_status(ctx: Context, country: str, status: dict):
    """data/debug/national_status.json: what happened to each country's files on the last read."""
    import json
    p = ctx.data_dir / "debug" / "national_status.json"
    try:
        d = json.loads(p.read_text()) if p.exists() else {}
    except Exception:
        d = {}
    d[country] = {"date": ctx.today, **status}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, indent=1, sort_keys=True, ensure_ascii=False))


FOLLOW_BUDGET = {"left": 600}   # linked pages fetched per run across all probes (the rest wait for the next run)


def probed_recently(ctx: Context, name: str, label: str, days: int = 6) -> bool:
    import json
    import datetime as dt
    p = ctx.data_dir / "state" / "raw_saved.json"
    try:
        st = json.loads(p.read_text()) if p.exists() else {}
        last = st.get(f"{name}__{re.sub(r'[^a-z0-9]+', '_', label.lower()).strip('_')[:60]}")
        return bool(last) and (dt.date.fromisoformat(ctx.today) - dt.date.fromisoformat(last)).days < days
    except Exception:
        return False


def follow_links(ctx: Context, name: str, label: str, spec: dict, raw: bytes) -> int:
    """Save the pages/files linked from a probed page whose address or link text matches spec['follow']."""
    import time
    import html as htmlmod
    from urllib.parse import urljoin, urlparse
    from ..http import robots_allowed
    rx = re.compile(spec["follow"], re.I)
    page = spec["url"]
    seen, n = set(), 0
    for href, text in re.findall(r"""<a\b[^>]*?href\s*=\s*["']([^"'#]+)["'][^>]*>(.*?)</a>""", decode_bytes(raw), re.I | re.S):
        href = htmlmod.unescape(href.strip())
        text = re.sub(r"<[^>]+>|\s+", " ", htmlmod.unescape(text)).strip()
        if not (rx.search(href) or rx.search(text)) or href.lower().startswith(("mailto:", "javascript:")):
            continue
        u = urljoin(page, href)
        if u in seen or urlparse(u).netloc.split(":")[0].removeprefix("www.") != \
                urlparse(page).netloc.split(":")[0].removeprefix("www.") and not spec.get("follow_offsite"):
            continue
        seen.add(u)
        if len(seen) > int(spec.get("follow_max", 10)) or FOLLOW_BUDGET["left"] <= 0:
            break
        FOLLOW_BUDGET["left"] -= 1
        time.sleep(0.5)
        try:
            if not robots_allowed(ctx.session, u):
                continue
            r = ctx.session.get(u, timeout=(15, 90))
            if r.status_code == 200:
                save_raw(ctx, name, f"{label} > {text[:40] or href[-40:]}", r.content, u)
                n += 1
        except Exception as e:
            ctx.log.info("%s: follow %s failed: %s", name, u, e)
    return n


def save_raw(ctx: Context, name: str, label: str, raw: bytes, url: str = ""):
    """A copy of a downloaded page/file (first 800 KB) in data/debug/raw/, for writing or fixing its
    reader. Refreshed at most once a week per file, to keep the repository small."""
    try:
        import json
        import datetime as dt
        state_p = ctx.data_dir / "state" / "raw_saved.json"
        st = json.loads(state_p.read_text()) if state_p.exists() else {}
        slug0 = f"{name}__{re.sub(r'[^a-z0-9]+', '_', label.lower()).strip('_')[:60]}"
        last = st.get(slug0)
        if last and (dt.date.fromisoformat(ctx.today) - dt.date.fromisoformat(last)).days < 7:
            return
        st[slug0] = ctx.today
        state_p.parent.mkdir(parents=True, exist_ok=True)
        state_p.write_text(json.dumps(st, indent=0, sort_keys=True))
    except Exception:
        pass
    try:
        ext = ("pdf" if raw[:4] == b"%PDF" else "xlsx" if raw[:2] == b"PK" else "xls" if raw[:4] == b"\xd0\xcf\x11\xe0"
               else "json" if raw.lstrip()[:1] in (b"{", b"[") else "html" if b"<html" in raw[:2000].lower() else "txt")
        slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:60]
        p = ctx.data_dir / "debug" / "raw" / f"{name}__{slug}.{ext}"
        p.parent.mkdir(parents=True, exist_ok=True)
        for old in p.parent.glob(f"{name}__{slug}.*"):
            old.unlink()
        p.write_bytes(raw[:800_000])
        if url:            # which address each saved copy came from, for writing readers later
            import json
            ip = p.parent.parent / "raw_urls.json"
            idx = json.loads(ip.read_text()) if ip.exists() else {}
            idx[p.name] = url
            ip.write_text(json.dumps(idx, indent=0, sort_keys=True))
    except Exception as e:
        ctx.log.warning("%s: raw copy not saved: %s", name, e)


def write_diagnostics(ctx: Context, name: str, notes: list):
    try:
        out = []
        for url, raw, info, err in notes:
            out += [f"url: {url}", f"bytes: {len(raw)}  starts: {raw[:8]!r}",
                    f"error: {err!r}", f"columns used: {info.get('columns')}",
                    f"headers: {info.get('headers')}", f"data rows: {info.get('rows')}  kept: {info.get('kept')}",
                    f"type values: {info.get('type_values')}", "first lines:"]
            if info.get("first_text_lines"):  # PDFs: the extracted text, not the raw bytes
                out += [repr(str(l)[:300]) for l in info["first_text_lines"]]
                out.append("")
                continue
            try:
                text = decode_bytes(raw) if raw[:2] not in (b"PK", b"%P") else "(binary)"
            except Exception:
                text = "(undecodable)"
            out += [repr(l[:300]) for l in text.replace("\r\n", "\n").split("\n")[:8]]
            out.append("")
        p = ctx.data_dir / "debug" / f"{name}_sample.txt"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(out), encoding="utf-8")
    except Exception as e:
        ctx.log.warning("%s diagnostics not written: %s", name, e)


# Lead-generation verticals with their own config section, source-name prefix and sheet tabs
# ("United Kingdom (CFD)", "Malta (iGaming)"). Same reader as the national registers.
VERTICALS = {"cfd": ("cfd", "CFD", "CFD providers"),
             "igaming": ("igm", "iGaming", "iGaming firms")}


class VerticalSource(NationalSource):
    def __init__(self, country: str, cfg: dict, section: str):
        super().__init__(country, cfg)
        self.prefix, self.vertical, what = VERTICALS[section]
        self.name = f"{self.prefix}_{self.country.lower()}"
        self.label = f"{self.country} {what} ({self.regulator})"


class CFDSource(VerticalSource):
    def __init__(self, country: str, cfg: dict):
        super().__init__(country, cfg, "cfd")


def vertical_sources(cfg: dict) -> dict:
    out = {}
    for section in VERTICALS:
        for country, c in (cfg.get(section) or {}).items():
            if (c or {}).get("enabled", True):
                s = VerticalSource(country, c, section)
                out[s.name] = s
    return out


def cfd_sources(cfg: dict) -> dict:
    return {k: v for k, v in vertical_sources(cfg).items() if k.startswith("cfd_")}


def national_sources(cfg: dict) -> dict:
    out = {}
    for country, c in (cfg.get("national") or {}).items():
        if (c or {}).get("enabled", True):
            s = NationalSource(country, c)
            out[s.name] = s
    return out


# ------------------------------------------------------ name matching ---

LEGAL_FORMS = re.compile(
    r"\b(uzdaroji akcine bendrove|akcine bendrove|joint stock company|private limited company|"
    r"public limited company|limited liability company|closed joint stock company|restricted activity|"
    r"sabiedriba ar ierobezotu atbildibu|akciju sabiedriba|spolocnost s rucenim obmedzenym|"
    r"akciova spolocnost|incorporated|corporation|corp|ltee|ulc|llp|uab|ab|ad|as|a\s?s|bv|b\s?v|nv|n\s?v|ltd|limited|plc|llc|inc|sa|s\s?a|sas|sarl|srl|s\s?r\s?l|spa|"
    r"gmbh|ag|kg|eg|oy|oyj|sro|s\s?r\s?o|zrt|kft|doo|d\s?o\s?o|sp\s?z\s?o\s?o|ehf|asa|aps|a\s?s|"
    r"ou|oü|as|sia|ead|eood|ltd\.?|company|co|the|branch|filiaal|filialas|bijkantoor)\b", re.I)


def match_name(name: str) -> str:
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[\"'„“”«»().,/&-]", " ", s)
    s = LEGAL_FORMS.sub(" ", s)
    return re.sub(r"[^a-z0-9]", "", s)


def ods_sheets(raw: bytes) -> list:
    """OpenDocument spreadsheet (.ods) as [(sheet name, rows)], read from its XML - no extra library."""
    import io
    import zipfile
    import xml.etree.ElementTree as ET
    ns = {"table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
          "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0"}
    T = "{%s}" % ns["table"]
    root = ET.fromstring(zipfile.ZipFile(io.BytesIO(raw)).read("content.xml"))
    out = []
    for tbl in root.iter(T + "table"):
        rows = []
        for tr in tbl.iter(T + "table-row"):
            row = []
            for cell in tr:
                if cell.tag not in (T + "table-cell", T + "covered-table-cell"):
                    continue
                text = " ".join("".join(p.itertext()) for p in cell.findall("text:p", ns)).strip()
                n = min(int(cell.get(T + "number-columns-repeated", "1")), 50)
                row.extend([text] * n)
            while row and not row[-1]:
                row.pop()
            reps = min(int(tr.get(T + "number-rows-repeated", "1")), 5)
            rows.extend([row] * (reps if row else 1))
        out.append((tbl.get(T + "name", ""), rows))
    return out


TW_TYPES = [
    (r"電子支付|支付|悠遊卡|一卡通|愛金卡", "Electronic payment institution (FSC)"),
    (r"票券金融", "Bills finance company (FSC)"),
    (r"信用合作社", "Credit cooperative (FSC)"),
    (r"郵政", "Postal savings and remittance - Chunghwa Post (FSC)"),
    (r"信用卡|卡股份|威士卡|美國運通|吉世美|環滙|聯合信用卡", "Credit card business (FSC)"),
    (r"銀行", "Bank (FSC)"),
]


def parse_tw_head_offices(raw: bytes, spec: dict, country: str, regulator: str) -> tuple:
    """Taiwan Banking Bureau 'Table 13 - Listing of Head Offices of Domestic Financial Institutions'
    (.ods): two side-by-side panels per sheet; each institution is a row with its 3-digit code and
    Chinese name, followed by a row with the English name and website."""
    recs, seen = [], set()
    as_at = ""
    for _, rows in ods_sheets(raw):
        for r in rows[:4]:
            for c in r:
                m = re.search(r"End of ([A-Za-z]+ \d{4})", c)
                as_at = as_at or (m.group(1) if m else "")
        head = next((r for r in rows[:6] if any("總行代號" in c and "Code" not in c for c in r)), None)
        if head is None:
            continue
        starts = [i for i, c in enumerate(head) if "總行代號" in c and "Code" not in c]
        for s in starts:
            for i, r in enumerate(rows):
                code = r[s].strip() if s < len(r) else ""
                if not re.fullmatch(r"\d{3}", code) or code in seen:
                    continue
                zh = re.sub(r"[\s\u3000#]+$", "", r[s + 2] if s + 2 < len(r) else "").strip()
                nxt = rows[i + 1] if i + 1 < len(rows) else []
                en = (nxt[s + 2] if s + 2 < len(nxt) else "").strip()
                web = ""
                for rr in (r, nxt):
                    for c in rr[s + 4:s + 9]:
                        if re.search(r"www\.|\.com|\.tw|\.org", c):
                            web = re.search(r"[\w.-]+\.[a-z]{2,}(?:/\S*)?", c).group(0)
                lic = next((t for pat, t in TW_TYPES if re.search(pat, zh)), "Financial institution (FSC)")
                seen.add(code)
                recs.append(Record(
                    key=f"nat_tw:{code}", source="nat_tw", jurisdiction=country, regulator=regulator,
                    name=en or zh, licence_type=lic, active=True, reference=code,
                    status_detail=f"Head office listing (Banking Bureau){' - end of ' + as_at if as_at else ''}",
                    register_url=spec.get("register_url") or spec.get("url", ""),
                    website=("https://" + web) if web and not web.startswith("http") else web,
                    extra={"name_local": zh, "bank_code": code}))
    return recs, {"rows": len(recs), "kept": len(recs), "columns": {"name": "Institutions"}}
