"""Publish the master list, one tab per country, the changelog and a summary
to a Google Sheet.

Needs two secrets: GOOGLE_SERVICE_ACCOUNT_JSON (the key file's contents) and
SHEET_ID (from the sheet URL). Share the sheet with the service account's
email as an Editor.

Google allows about 60 write requests a minute, so everything is sent in a
handful of batched requests however many country tabs there are.
"""
from __future__ import annotations

import re

import json
import os
from collections import Counter, defaultdict

from .diff import CHANGE_COLUMNS
from .suppliers import INDEX, INPUT_TAB, MASTER, REVIEW, private_tab, supplier_tabs
from .model import AFFILIATE_COLUMNS, CFD_COLUMNS, IGAMING_COLUMNS, SHEET_COLUMNS
from .store import affiliate_row, cfd_row, igaming_row, record_row, sort_records

ROWS_PER_REQUEST = 4000   # keeps each request well under Google's size limit

from .countries import COUNTRY_NAMES  # noqa: E402
FIXED_TABS = ["Summary", "Changes", "Digital Assets (all countries)", "FI (all countries)"]
FI_ALL_TAB = "FI (all countries)"
OTHER_TAB = "Other"


def enabled() -> bool:
    return bool(os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON") and os.environ.get("SHEET_ID"))


VERTICAL_NAMES = ("CFD", "iGaming", "Affiliates")
CFD_ALL_TAB = "CFD (all countries)"


def vertical_of(r: dict) -> str:
    return (r.get("extra") or {}).get("vertical") or ""


def merge_cfd(records: list) -> list:
    """One row per firm and country when several sources list it (e.g. the ESMA register and
    CySEC's own list): licences and sources are combined, the first record's details kept."""
    from .sources.national import match_name
    out, seen = [], {}
    for r in records:
        k = ((r.get("jurisdiction") or "").upper(), match_name(r.get("name", "")) or r.get("lei") or r.get("key"))
        if k in seen:
            first = seen[k]
            for f, sep in (("licence_type", " + "), ("source", ", "), ("regulator", ", ")):
                vals = [v for v in (first.get(f) or "").split(sep) if v]
                if r.get(f) and r[f] not in vals:
                    first[f] = sep.join(vals + [r[f]])
            for f in ("website", "email", "lei", "city", "reference", "headcount", "revenue", "other_websites"):
                first[f] = first.get(f) or r.get(f, "")
            if r.get("linkedin") and (not first.get("linkedin")
                                      or (first.get("linkedin_source") or "").startswith("not found")):
                first["linkedin"], first["linkedin_source"] = r["linkedin"], r.get("linkedin_source", "")
            continue
        r = dict(r)
        seen[k] = r
        out.append(r)
    return out


def cfd_tab(code: str, vertical: str = "CFD") -> str:
    code = (code or "").strip().upper()
    return f"{COUNTRY_NAMES.get(code, code or 'Other')} ({vertical})"


def country_tab(code: str) -> str:
    code = (code or "").strip().upper()
    if len(code) != 2 or not code.isalpha():
        return OTHER_TAB
    return f"{COUNTRY_NAMES.get(code, code)} ({code})"


def summary_values(records: list, change_rows: list, run_info: dict) -> list:
    counts = defaultdict(Counter)
    affiliate_count = sum(vertical_of(r) == "Affiliates" for r in records)
    for r in records:
        if vertical_of(r) == "Affiliates":
            continue
        counts[(r.get("jurisdiction", ""), r.get("licence_type", ""))]["active" if r.get("active") else "inactive"] += 1
    out = [["Last run (UTC)", run_info.get("finished", "")],
           ["Sources", run_info.get("sources_status", "")],
           ["Active licences tracked", sum(1 for r in records if r.get("active") and vertical_of(r) != "Affiliates")],
           ["Affiliates listed", affiliate_count],
           [],
           ["Jurisdiction", "Licence type", "Active", "Inactive / former"]]
    for (j, t), c in sorted(counts.items()):
        out.append([j, t, c["active"], c["inactive"]])
    out += [[], ["Changes logged (all time)", "Event", "Count"]]
    ev = Counter(row[1] for row in change_rows if len(row) > 1)
    for e, n in ev.most_common():
        out.append(["", e, n])
    return out


MICA_HEADER = ["Firm name", "Trading name", "Home country", "Regulator", "MiCA status", "Status",
               "Authorised / notified on", "Crypto-asset services", "Passported to", "LEI", "Website", "Email",
               "Phone", "Swiss SRO / notes", "Register link", "First seen", "Last changed"]


def mica_tab(records: list) -> list:
    """Every crypto-asset service provider on ESMA's MiCA register, one row each:
    CASPs authorised under MiCA and financial firms (banks, investment firms,
    EMIs) that notified crypto services under Article 60. E-money token issuers
    are not CASPs and stay on the country tabs only."""
    rows = []
    for r in records:
        if r.get("source") != "mica" or "token issuer" in (r.get("licence_type") or ""):
            continue
        ex = r.get("extra") or {}
        lt = r.get("licence_type") or ""
        rows.append([r.get("name", ""), ex.get("trading_name", ""), country_tab(r.get("jurisdiction", "")),
                     r.get("regulator", ""),
                     "Notified financial firm (Art. 60)" if "Art. 60" in lt else "Authorised CASP (Art. 63)",
                     "Active" if r.get("active") else "Inactive", r.get("status_date", ""), r.get("services", ""),
                     r.get("passports", ""), r.get("lei", ""), r.get("website", ""),
                     r.get("email") or ex.get("email", ""), r.get("phone") or ex.get("phone", ""),
                     ex.get("comments", ""), r.get("register_url", ""), r.get("first_seen", ""),
                     r.get("last_changed", "")])
    rows.sort(key=lambda x: (x[5] != "Active", x[2], x[4], x[0].lower()))
    return [MICA_HEADER] + rows


def build_tabs(records: list, change_rows: list, run_info: dict, per_country: bool = True,
               extra_tabs: dict | None = None) -> dict:
    """Return {tab title: rows (list of lists, header first)} in display order."""
    header = [h for _, h in SHEET_COLUMNS]
    ordered = sort_records(records)
    from .enrich import add_search_links
    add_search_links(ordered)
    tabs = {}

    summ = summary_values(records, change_rows, run_info)
    width = max(len(r) for r in summ)
    tabs["Summary"] = [r + [""] * (width - len(r)) for r in summ]
    tabs["Changes"] = [[h for _, h in CHANGE_COLUMNS]] + list(reversed(change_rows))  # newest first
    for title, rows in (extra_tabs or {}).items():
        tabs[title] = rows
    # lead-generation verticals (CFD brokers, iGaming firms) have their own tabs ("United Kingdom (CFD)",
    # "Malta (iGaming)"), not the licence tabs
    verticals = {v: merge_cfd([r for r in ordered if vertical_of(r) == v]) for v in VERTICAL_NAMES}
    ordered = [r for r in ordered if not vertical_of(r)]
    # Financial institutions and digital-asset firms are kept apart: "FI (all countries)" /
    # "Digital Assets (all countries)", and per country "United Kingdom (FI)" / "United Kingdom (Digital Assets)".
    from .model import SEGMENTS, segments_of
    by_seg = {seg: [] for seg in SEGMENTS}
    for r in ordered:
        for seg in segments_of(r):
            by_seg[seg].append(r)
    for seg in reversed(SEGMENTS):          # Digital Assets first: it is the short one
        if by_seg[seg] or seg == "FI":
            tabs[f"{seg} (all countries)"] = [header] + [record_row(r) for r in by_seg[seg]]

    if per_country:
        from .canada_shortlist import CANADA_TABS, SCREEN_COLUMNS
        by_tab = defaultdict(list)
        for seg in SEGMENTS:
            for r in by_seg[seg]:
                title = (cfd_tab(r.get("jurisdiction", ""), seg) if country_tab(r.get("jurisdiction", "")) != OTHER_TAB
                         else f"{OTHER_TAB} ({seg})")
                row = record_row(r)
                if title in CANADA_TABS:      # screening columns for Canadian MSBs (blank for other Canadian firms)
                    row = row + list(r.get("ca_screen") or [""] * len(SCREEN_COLUMNS))
                by_tab[title].append(row)
        for title in sorted(by_tab, key=lambda t: (t.startswith(OTHER_TAB + " ("), t)):
            tabs[title] = [header + (SCREEN_COLUMNS if title in CANADA_TABS else [])] + by_tab[title]
    for vertical, recs in verticals.items():
        if not recs:
            continue
        columns, row = {
            "iGaming": (IGAMING_COLUMNS, igaming_row),
            "CFD": (CFD_COLUMNS, cfd_row),
            "Affiliates": (AFFILIATE_COLUMNS, affiliate_row),
        }[vertical]
        vheader = [h for _, h in columns]
        tabs[f"{vertical} (all countries)"] = [vheader] + [row(r) for r in recs]
        by_tab = defaultdict(list)
        for r in recs:
            by_tab[cfd_tab(r.get("jurisdiction", ""), vertical)].append(row(r))
        for title in sorted(by_tab):
            tabs[title] = [vheader] + by_tab[title]
    if verticals["Affiliates"]:
        from .affiliate_contacts import append_contacts, load_contacts
        append_contacts(tabs, [r for r in records if vertical_of(r) == "Affiliates"], load_contacts())
    validate_tabs(records, tabs, per_country)
    return tabs


def validate_tabs(records: list, tabs: dict, per_country: bool = True) -> None:
    """Refuse to publish if a list record has gone missing during tab routing."""
    from .model import SEGMENTS, segments_of

    ordinary = [r for r in records if not vertical_of(r)]
    for seg in SEGMENTS:
        expected = sum(seg in segments_of(r) for r in ordinary)
        title = f"{seg} (all countries)"
        actual = max(0, len(tabs.get(title) or []) - 1)
        if actual != expected:
            raise RuntimeError(f"Sheet routing lost {expected - actual} {seg} rows ({expected} expected, {actual} built)")

    if per_country:
        expected = Counter()
        for r in ordinary:
            for seg in segments_of(r):
                title = cfd_tab(r.get("jurisdiction", ""), seg) if country_tab(r.get("jurisdiction", "")) != OTHER_TAB \
                    else f"{OTHER_TAB} ({seg})"
                expected[title] += 1
        for title, count in expected.items():
            actual = max(0, len(tabs.get(title) or []) - 1)
            if actual != count:
                raise RuntimeError(f"Sheet routing lost {count - actual} rows from {title} ({count} expected, {actual} built)")

    for vertical in VERTICAL_NAMES:
        recs = merge_cfd([r for r in records if vertical_of(r) == vertical])
        if not recs:
            continue
        title = f"{vertical} (all countries)"
        actual = max(0, len(tabs.get(title) or []) - 1)
        if actual != len(recs):
            raise RuntimeError(f"Sheet routing lost {len(recs) - actual} rows from {title}")


FLAG_HEADER = "Do not touch / competitor"


def highlight_flags(sh, tabs: dict, existing: dict) -> None:
    meta = sh.fetch_sheet_metadata({"fields": "sheets(properties(sheetId,title),conditionalFormats)"})
    rules = {s["properties"]["sheetId"]: len(s.get("conditionalFormats") or []) for s in meta.get("sheets", [])}
    reqs = []
    for title, rows in tabs.items():
        if not rows or FLAG_HEADER not in rows[0]:
            continue
        sid = existing[title]
        for i in reversed(range(rules.get(sid, 0))):        # replace the rule written last run
            reqs.append({"deleteConditionalFormatRule": {"sheetId": sid, "index": i}})
        col = rows[0].index(FLAG_HEADER)
        letter = ""
        n = col + 1
        while n:
            n, rem = divmod(n - 1, 26)
            letter = chr(65 + rem) + letter
        reqs.append({"addConditionalFormatRule": {"index": 0, "rule": {
            "ranges": [{"sheetId": sid, "startRowIndex": 1, "endRowIndex": max(len(rows), 2),
                        "startColumnIndex": 0, "endColumnIndex": max(len(r) for r in rows)}],
            "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": f'=${letter}2<>""'}]},
                            "format": {"backgroundColor": {"red": 0.96, "green": 0.6, "blue": 0.6}}}}}})
    if reqs:
        sh.batch_update({"requests": reqs})


# ---- formatting people add by hand (a row crossed out or coloured red) -----------------------------
# Every run rewrites the rows in a new order, and Sheets keeps formatting on the cell position, not on
# the firm. So before writing, the marks are read (columns A-D: country, regulator, firm name), tied to
# the firm, and after writing they are put back on that firm's row - across the whole row. They are also
# kept in data/state/manual_marks.json, so a tab that is rebuilt or left out for a run keeps them.
MARK_FIELDS = "userEnteredFormat(backgroundColor,textFormat)"
MARK_COLS = 4


def _is_mark(fmt: dict) -> bool:
    if not fmt:
        return False
    bg = fmt.get("backgroundColor") or {}
    if bg and not all(abs(bg.get(c, 0) - 1) < 0.01 for c in ("red", "green", "blue")):
        return True                                   # a fill other than white
    tf = fmt.get("textFormat") or {}
    if tf.get("strikethrough"):
        return True
    fg = tf.get("foregroundColor") or {}
    if fg and any(fg.get(c, 0) > 0.05 for c in ("red", "green", "blue")):
        return True                                   # coloured text (not black)
    return False


KEY_HEADERS = ("Jurisdiction", "Country", "Regulator", "Firm name", "Country / market", "Affiliate")


def _key_cols(header: list) -> list:
    return [i for i, h in enumerate(header[:MARK_COLS]) if h in KEY_HEADERS]


def _mark_key(values: list, cols: list) -> str:
    values = list(values) + [""] * MARK_COLS
    return "|".join(str(values[i] or "").strip().lower() for i in cols)


def read_marks(sh, titles: list) -> dict:
    """{tab: {row key: format}} for rows someone has formatted by hand."""
    out = {}
    for i in range(0, len(titles), 15):
        part = titles[i:i + 15]
        ranges = ["'" + t.replace("'", "''") + "'!A1:D" for t in part]
        meta = sh.fetch_sheet_metadata({
            "includeGridData": "true", "ranges": ranges,
            "fields": "sheets(properties(title),data(rowData(values(formattedValue,userEnteredFormat(backgroundColor,textFormat)))))"})
        for sheet in meta.get("sheets", []):
            title = sheet["properties"]["title"]
            marks = {}
            rows = [r.get("values") or [] for block in sheet.get("data", []) for r in (block.get("rowData") or [])]
            if not rows:
                out[title] = marks
                continue
            cols = _key_cols([c.get("formattedValue", "") for c in rows[0]])
            if not {"Firm name", "Affiliate"}.intersection(c.get("formattedValue", "") for c in rows[0]):
                continue                                  # not a list of firms
            for cells in rows[1:]:
                fmt = next((c.get("userEnteredFormat") for c in cells if _is_mark(c.get("userEnteredFormat"))), None)
                if fmt:
                    key = _mark_key([c.get("formattedValue", "") for c in cells], cols)
                    if key.strip("|"):
                        marks[key] = {k: v for k, v in fmt.items() if k in ("backgroundColor", "textFormat")}
            out[title] = marks
    return out


def restore_marks(sh, tabs: dict, existing: dict, marks: dict) -> int:
    reqs, n = [], 0
    for title, rows in tabs.items():
        tab_marks = marks.get(title) or {}
        if not tab_marks or title not in existing or len(rows) < 2:
            continue
        sid, width = existing[title], max(len(r) for r in rows)
        cols = _key_cols(rows[0])
        # clear the old positions first (rows have moved), then mark each firm's current row
        reqs.append({"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": len(rows),
                                              "startColumnIndex": 0, "endColumnIndex": width},
                                    "cell": {"userEnteredFormat": {}}, "fields": MARK_FIELDS}})
        for i, row in enumerate(rows[1:], start=1):
            fmt = tab_marks.get(_mark_key([str(v) for v in row], cols))
            if fmt:
                reqs.append({"repeatCell": {"range": {"sheetId": sid, "startRowIndex": i, "endRowIndex": i + 1,
                                                      "startColumnIndex": 0, "endColumnIndex": width},
                                            "cell": {"userEnteredFormat": fmt}, "fields": MARK_FIELDS}})
                n += 1
    for i in range(0, len(reqs), 5000):
        sh.batch_update({"requests": reqs[i:i + 5000]})
    return n


def _a1(title: str, row: int) -> str:
    return "'" + title.replace("'", "''") + f"'!A{row}"


def publish(records: list, change_rows: list, run_info: dict, log, per_country: bool = True, sh=None,
            extra_tabs: dict | None = None, marks_file=None, supplier_context=None, suppliers_only=False):
    if sh is None:
        import gspread
        gc = gspread.service_account_from_dict(json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]))
        sh = gc.open_by_key(os.environ["SHEET_ID"].strip())

    if suppliers_only and supplier_context is None:
        raise ValueError("Supplier context is required")
    tabs = {} if suppliers_only else build_tabs(records, change_rows, run_info, per_country, extra_tabs)
    worksheets = sh.worksheets()
    existing = {ws.title: ws.id for ws in worksheets}

    # 0. hand-made marks (red / crossed-out rows): read them before anything moves, keep them on file
    marks = {}
    if marks_file is not None:
        try:
            marks = json.loads(open(marks_file).read())
        except (OSError, ValueError):
            marks = {}
    try:
        readable = [t for t in existing if t not in ("Summary", "Changes", "Source check", INPUT_TAB)]
        marks.update(read_marks(sh, readable))          # what is on the sheet now wins for tabs that exist
        if marks_file is not None and not suppliers_only:
            os.makedirs(os.path.dirname(str(marks_file)) or ".", exist_ok=True)
            with open(marks_file, "w") as fh:
                json.dump({t: m for t, m in marks.items() if m and t != "Affiliate decision-makers" and not private_tab(t)},
                          fh, indent=1, sort_keys=True)
        log.info("Hand-made row marks found: %d", sum(len(m) for m in marks.values()))
    except Exception as e:
        if suppliers_only:
            raise RuntimeError("Could not read manual marks. No supplier tabs changed.") from None
        log.warning("Could not read hand-made row marks (they are re-applied from the saved copy): %s", e)
    if supplier_context is not None:
        try:
            additions = supplier_tabs(sh, existing, supplier_context, marks)
            tabs.update(additions)
            log.info("Supplier views: %d companies, %d awaiting review, %d imported rows",
                     len(additions[MASTER]) - 1, len(additions[REVIEW]) - 1,
                     additions[INDEX][4][1])
        except Exception as exc:
            if suppliers_only:
                raise RuntimeError(f"Supplier refresh failed ({type(exc).__name__}). Check input.") from None
            # Never clear existing supplier tabs on an input or API failure.
            log.warning("Supplier refresh skipped (%s). Check Supplier import headers and rows.", type(exc).__name__)
    # Google Sheets holds at most 10 million cells per spreadsheet. Never make room by silently
    # removing an all-countries tab: stop before changing the workbook and report the capacity issue.
    limit = int(os.environ.get("SHEET_CELL_LIMIT", "9800000"))
    cells = sum(max(len(rows), 2) * max((len(r) for r in rows), default=1) for rows in tabs.values())
    if supplier_context is not None:
        # The private input and other retained sheets also occupy grid space.
        cells += sum(ws.row_count * ws.col_count for ws in worksheets if ws.title not in tabs)
    if cells > limit:
        raise RuntimeError(f"Google Sheet publication needs {cells:,} cells, above the safe limit of {limit:,}; "
                           "no tabs were changed")

    # 1. create any missing tabs (one request)
    missing = [t for t in tabs if t not in existing]
    if missing:
        reply = sh.batch_update({"requests": [
            {"addSheet": {"properties": {"title": t, "gridProperties": {
                "rowCount": max(len(tabs[t]), 2), "columnCount": max(map(len, tabs[t]), default=1)}}}}
            for t in missing]})
        for t, rep in zip(missing, reply.get("replies", [])):
            existing[t] = rep["addSheet"]["properties"]["sheetId"]

    # 2. size every tab to its data, freeze headers, switch on filters, order tabs (one request)
    reqs = []
    for title, rows in tabs.items():
        if len(rows) < 2:  # blank out a leftover second row
            rows.append([""] * max((len(r) for r in rows), default=1))
    for index, (title, rows) in enumerate(tabs.items()):
        sid = existing[title]
        n_rows = max(len(rows), 2)
        n_cols = max(max((len(r) for r in rows), default=1), 1)
        reqs.append({"updateSheetProperties": {
            "properties": {"sheetId": sid, "index": index,
                           "gridProperties": {"rowCount": n_rows, "columnCount": n_cols,
                                              "frozenRowCount": 0 if title in ("Summary", "Source check") else 1}},
            "fields": "index,gridProperties(rowCount,columnCount,frozenRowCount)"}})
        if suppliers_only:
            update = reqs[-1]["updateSheetProperties"]
            update["properties"].pop("index")
            update["fields"] = update["fields"].removeprefix("index,")
        if title not in ("Summary", "Source check"):
            reqs.append({"setBasicFilter": {"filter": {"range": {
                "sheetId": sid, "startRowIndex": 0, "endRowIndex": n_rows,
                "startColumnIndex": 0, "endColumnIndex": n_cols}}}})
    # the empty default tab of a brand-new spreadsheet, and country tabs ("Japan (JP)") with no firms
    # left, e.g. a country that has been excluded
    for title, sid in existing.items():
        if suppliers_only or title in tabs:
            continue
        if title in ("Sheet1", "Feuille 1", "Hoja 1", "Foglio1", "Tabelle1") or title == "Licences" or re.search(r"\(([A-Z]{2}|CFD|iGaming|FI|Digital Assets|Affiliates)\)$", title) or title.endswith("(all countries)"):
            reqs.append({"deleteSheet": {"sheetId": sid}})
    sh.batch_update({"requests": reqs})

    # 3. write the values, a few thousand rows per request
    data, size = [], 0
    for title, rows in tabs.items():
        for i in range(0, max(len(rows), 1), ROWS_PER_REQUEST):
            part = rows[i:i + ROWS_PER_REQUEST]
            data.append({"range": _a1(title, i + 1), "values": part})
            size += len(part)
            if size >= ROWS_PER_REQUEST:
                sh.values_batch_update(body={"valueInputOption": "RAW", "data": data})
                data, size = [], 0
    if data:
        sh.values_batch_update(body={"valueInputOption": "RAW", "data": data})

    # 3b. put the hand-made marks back on the right firms
    try:
        n = restore_marks(sh, tabs, existing, marks)
        if n:
            log.info("Hand-made row marks re-applied to %d rows", n)
    except Exception as e:
        log.warning("Could not re-apply hand-made row marks: %s", e)

    # 4. rows flagged "do not touch" / competitor turn red (one conditional-format rule per tab)
    try:
        highlight_flags(sh, tabs, existing)
    except Exception as e:
        log.warning("Could not colour flagged rows red: %s", e)

    if suppliers_only:
        # Verify the Google Sheet response without logging company names.
        for title in (MASTER, REVIEW):
            saved = sh.values_get("'" + title + "'!A:K").get("values", [])
            expected = [row[:2] for row in tabs[title] if any(row)]
            if [row[:2] for row in saved if any(row)] != expected:
                raise RuntimeError(f"Readback mismatch on {title}")
        log.info("Supplier readback verified. %d supplier tabs written.", len(tabs))
        return
    n_country = sum(not private_tab(t) for t in tabs) - len(FIXED_TABS) - len(extra_tabs or {})
    log.info("Google Sheet updated: %d licences, %d country tabs, %d change rows",
             len(records), n_country, len(change_rows))
