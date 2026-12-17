"""Screening columns for Canadian MSBs, added to the "Canada (FI)" and "Canada (Digital Assets)" tabs.

Every FINTRAC MSB row gets one column per screening criterion, so the list can be filtered by hand:
  * Canadian office: domestic MSB with a Canadian address on the FINTRAC register (foreign MSBs say so);
  * 10+ full-time staff and where the transaction flows go: in no public register, marked "To confirm";
  * UK / EEA licensed group entity: a firm on the tracker's own UK/EEA registers (FCA, PRA, EBA, ECB, MiCA,
    national) under the same brand, with how the link was confirmed (GLEIF parent, same website, or named on
    the Canadian firm's website) or "Possible - same name only";
  * group incorporation date (GLEIF) and more than two years of operation (earliest of FINTRAC registration,
    UK/EEA licence date and incorporation dates);
  * RPAA: the Bank of Canada PSP status (also in the "PSP status (Canada)" column).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
import unicodedata

from .sources.national import LEGAL_FORMS

UK_EEA = {"AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT", "LV", "LT", "LU",
          "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE", "IS", "LI", "NO", "GB"}
LICENSED_SOURCES = re.compile(r"^(fca|pra|eba|ecb|mica|nat_[a-z]{2})$")
# words that say where a company sits, not which business it is
_PLACE = set("""canada canadian ca quebec ontario alberta bc north america americas usa us u s international intl global
worldwide uk u k britain british england london europe european europa eu ireland irish lithuania uab malta netherlands
nederland dutch deutschland germany german france luxembourg belgium spain espana italy italia cyprus poland polska sweden
denmark finland estonia latvia austria portugal greece czech slovakia hungary romania bulgaria croatia slovenia norway
iceland liechtenstein emea branch""".split())
# words that do not identify a brand on their own
_GENERIC = set("""payment payments pay money transfer transfers exchange exchanges financial finance services service capital
group holdings holding trust trade trading markets market solutions solution technologies technology tech digital crypto
currency currencies forex fx remittance remit express cash bank banking invest investments investment management partners
corporation company the and of de la first best prime one smart link net online union connect kantor point faster
travel tours""".split())
SCREEN_COLUMNS = ["Canadian office (FINTRAC address)", "Active staff / 10+ full-time employees",
                  "UK / EEA licensed group entity (mandatory)", "UK / EEA licence", "Group incorporation date",
                  "Operating for more than 2 years", "Canadian-linked business model (flows not mainly UK / EEA)",
                  "RPAA registration (Bank of Canada)"]
CANADA_TABS = ("Canada (FI)", "Canada (Digital Assets)")
RPAA_TEXT = {"PSP registered": "Yes - registered PSP", "PSP applied": "In progress - application under review",
             "PSP refused": "No - application refused", "PSP revoked": "No - registration revoked",
             "PSP application withdrawn": "No - application withdrawn"}
TO_CONFIRM_STAFF = "To confirm - not in any public register"
TO_CONFIRM_FLOWS = "To confirm - not in any public register"


def tokens(name: str) -> list:
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"[\"'„“”«».,/&-]", " ", s)
    s = LEGAL_FORMS.sub(" ", s)
    return [t for t in re.findall(r"[a-z0-9]+", s) if t not in _PLACE]


def _date(v) -> dt.date | None:
    v = str(v or "").strip()
    for fmt, n in (("%Y-%m-%d", 10), ("%d/%m/%Y", 10)):
        try:
            return dt.datetime.strptime(v[:n], fmt).date()
        except ValueError:
            pass
    return None


def licensed_index(records: list) -> dict:
    idx = {}
    for r in records:
        if (r.get("jurisdiction") in UK_EEA and r.get("active") and LICENSED_SOURCES.match(str(r.get("source", "")))
                and not (r.get("extra") or {}).get("vertical")
                and not re.search(r"agent|distributor", str(r.get("licence_type", "")), re.I)):
            t = tokens(r.get("name", ""))
            if t:
                idx.setdefault(t[0], []).append((t, r))
    return idx


def group_entities(msb: dict, idx: dict) -> list:
    """UK/EEA licensed firms trading under the MSB's brand (its legal name or a FINTRAC trade name)."""
    names = [msb.get("name", "")] + [n.strip() for n in str((msb.get("extra") or {}).get("other_names", "")).split(";")
                                     if n.strip()]
    found = {}
    for n in names:
        t = tokens(n)
        if not t or not [x for x in t if x not in _GENERIC and len(x) >= 3 and not x.isdigit()]:
            continue
        for et, r in idx.get(t[0], []):
            if et[:len(t)] != t:
                continue
            if len(t) == 1:
                # a one-word brand must be the whole name of the licensed firm ("Verto Malta Ltd" -> verto),
                # not the start of a longer one ("Kantor Polski", "CONNECT Dominika Paliwoda")
                if len(t[0]) < 5 or len(et) != 1:
                    continue
            elif len(et) - len(t) > 3:
                continue
            found.setdefault(r.get("key"), (n, r))
    return list(found.values())


def _gleif(session, name: str, cache: dict, deadline: float) -> dict | None:
    """{'lei', 'created', 'parent'} for an exact legal-name match in GLEIF (cached); None if out of time."""
    key = "g:" + name.strip().lower()
    if key in cache:
        return cache[key]
    if time.monotonic() > deadline:
        return None
    out = {}
    try:
        j = session.get("https://api.gleif.org/api/v1/lei-records", params={"filter[entity.legalName]": name,
                                                                         "page[size]": 1}, timeout=(5, 20)).json()
        data = j.get("data") or []
        if data:
            lei = data[0]["id"]
            out = {"lei": lei, "created": ((data[0]["attributes"].get("entity") or {}).get("creationDate") or "")[:10]}
            time.sleep(0.6)
            for path in ("ultimate-parent", "direct-parent"):
                p = session.get(f"https://api.gleif.org/api/v1/lei-records/{lei}/{path}", timeout=(5, 20))
                if p.status_code == 200 and (p.json().get("data") or {}).get("id"):
                    d = p.json()["data"]
                    out["parent"] = d["id"]
                    out["parent_name"] = ((d["attributes"].get("entity") or {}).get("legalName") or {}).get("name", "")
                    break
                time.sleep(0.6)
    except Exception:
        return None
    cache[key] = out
    time.sleep(0.6)
    return out


def _domain(url: str) -> str:
    h = re.sub(r"^https?://", "", str(url or "").strip().lower()).split("/")[0].removeprefix("www.")
    parts = h.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else h


def _site_names(session, url: str, wanted: list, cache: dict, deadline: float) -> list:
    """Which of `wanted` (UK/EEA legal names) the MSB's own website names (home page + legal pages)."""
    from .http import robots_allowed
    key = "w:" + url + "|" + "|".join(sorted(wanted))
    if key in cache:
        return cache[key]
    if True:
        if time.monotonic() > deadline or not url:
            return []
        home = url if url.startswith("http") else f"https://{url}"
        text = ""
        try:
            if robots_allowed(session, home):
                r = session.get(home, timeout=(5, 15))
                html = r.text[:800_000] if r.ok else ""
                pages = [html]
                for href in re.findall(r"""href\s*=\s*["']([^"'#]+)["']""", html, re.I)[:400]:
                    if re.search(r"legal|terms|regulat|licen|about|imprint|disclos|privacy", href, re.I) and len(pages) < 6:
                        from urllib.parse import urljoin
                        u = urljoin(r.url, href)
                        if _domain(u) == _domain(r.url) and robots_allowed(session, u):
                            try:
                                q = session.get(u, timeout=(5, 15))
                                if q.ok:
                                    pages.append(q.text[:800_000])
                            except Exception:
                                pass
                text = " ".join(re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", " ", h))
                                for h in pages)
                text = re.sub(r"\s+", " ", text)[:400_000]
        except Exception:
            text = ""
    flat = " ".join(tokens(text))
    found = [w for w in wanted if (" ".join(tokens(w)) and f" {' '.join(tokens(w))} " in f" {flat} "
                                   and len(" ".join(tokens(w))) >= 6)]
    cache[key] = found
    return found


def annotate(records: list, data_dir, session, today: dt.date | None = None, minutes: float = 6) -> dict:
    """Set r["ca_screen"] (values for SCREEN_COLUMNS) on every active FINTRAC MSB. Returns counts."""
    today = today or dt.date.today()
    cutoff = today - dt.timedelta(days=730)
    path = data_dir / "state" / "canada_shortlist.json"
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        cache = {}
    if cache.get("_month") != today.strftime("%Y-%m"):
        cache = {"_month": today.strftime("%Y-%m")}       # look everything up again each month
    deadline = time.monotonic() + minutes * 60
    idx = licensed_index(records)
    counts = {"screened": 0, "uk_eea_confirmed": 0, "uk_eea_possible": 0}
    for r in records:
        ex = r.get("extra") or {}
        if r.get("source") != "fintrac" or not r.get("active"):
            continue
        counts["screened"] += 1
        address = str(ex.get("address", "")).strip()
        if r.get("licence_type") != "MSB":
            office = f"No - foreign MSB ({address or 'no address'})"
        elif "CANADA" in address.upper():
            office = f"Yes - {address}"
        else:
            office = f"No - address not in Canada ({address or 'none given'})"
        rpaa = RPAA_TEXT.get(r.get("psp_status", ""), "No - no registration or application")
        group = group_entities(r, idx)
        dates = []
        d = _date(r.get("status_date"))
        if d:
            dates.append((d, "FINTRAC MSB registration"))
        for _, g in group:
            d = _date(g.get("status_date"))
            if d:
                dates.append((d, f"{g.get('name')} licence date"))
        incorporations, evidence, gl = [], [], {}
        if group and session:
            g_msb = _gleif(session, r.get("name", ""), cache, deadline)
            for nm in [r.get("name", "")] + [g.get("name", "") for _, g in group]:
                info = g_msb if nm == r.get("name", "") else _gleif(session, nm, cache, deadline)
                gl[nm] = info or {}
                d = _date((info or {}).get("created"))
                if d:
                    incorporations.append((d, nm))
                    dates.append((d, f"{nm} incorporated (GLEIF)"))
            mine = g_msb or {}
            for _, g in group:
                other = gl.get(g.get("name", "")) or {}
                if mine.get("lei") and other.get("lei") and (
                        (mine.get("parent") and mine.get("parent") in (other.get("parent"), other.get("lei")))
                        or other.get("parent") == mine.get("lei")):
                    evidence.append(f"GLEIF: same group as {g.get('name')} (parent: "
                                    f"{mine.get('parent_name') or other.get('parent_name') or other.get('lei')})")
                elif r.get("website") and g.get("website") and _domain(r.get("website")) == _domain(g.get("website")):
                    evidence.append(f"same website as {g.get('name')} ({_domain(r.get('website'))})")
            if not evidence:
                named = _site_names(session, r.get("website", ""), [g.get("name", "") for _, g in group],
                                    cache, deadline)
                evidence += [f"its website names {n}" for n in named]
        ents = "; ".join(sorted({f"{g.get('name')} ({g.get('jurisdiction')})" for _, g in group}))
        if not group:
            uk_eea = "No - none found on the UK / EEA registers"
        elif evidence:
            uk_eea = f"Yes - {ents} [{'; '.join(dict.fromkeys(evidence))}]"
            counts["uk_eea_confirmed"] += 1
        else:
            uk_eea = f"Possible - same name only, group link not confirmed: {ents}"
            counts["uk_eea_possible"] += 1
        lics = "; ".join(sorted({f"{g.get('jurisdiction')}: {g.get('licence_type')} - {g.get('regulator', '')}"
                                 .rstrip(" -") for _, g in group}))
        inc = min(incorporations) if incorporations else None
        if dates:
            since, basis = min(dates)
            history = (f"Yes - since {since.isoformat()} ({basis})" if since <= cutoff
                       else f"Not shown - earliest date found {since.isoformat()} ({basis})")
        else:
            history = "Unknown - no date found"
        r["ca_screen"] = [office, TO_CONFIRM_STAFF, uk_eea, lics,
                          f"{inc[0].isoformat()} ({inc[1]}, GLEIF)" if inc else ("Not found in GLEIF" if group else ""),
                          history, TO_CONFIRM_FLOWS, rpaa]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cache, indent=0, sort_keys=True), encoding="utf-8")
    except Exception:
        pass
    return counts
