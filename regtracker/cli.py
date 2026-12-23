"""Command line entry point.

  python -m regtracker run                 # daily: fetch, diff, publish
  python -m regtracker run --sources eba   # just one source
  python -m regtracker fca-seed --hours 5.5
  python -m regtracker doctor              # fetch everything, print a sample, save nothing
  python -m regtracker contacts --hours 5 # read firm websites for email/phone
  python -m regtracker status              # FCA seed progress and snapshot sizes
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import re
import datetime as dt
import json
import os
import logging
import signal
import sys
import time
from collections import Counter
from pathlib import Path

import yaml

from . import canada, compare, contacts, notify, sheets, usa
from .diff import SuspiciousDrop, check_drop, diff, friendly_labels
from .http import make_session
from .sources import ALL_SOURCES
from .sources.base import Context, SourceNotReady
from .sources import fca as fca_mod
from .sources.national import national_sources, vertical_sources
from .sources.usstates import us_state_sources
from .store import (append_changes_csv, load_snapshot, recent_changes,
                    save_snapshot, write_licences_csv)

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("regtracker")


def load_config(path: Path) -> dict:
    return yaml.safe_load(path.read_text()) or {}


def make_context(cfg: dict, data_dir: Path) -> Context:
    excluded = {c.strip().upper() for c in cfg.get("excluded_countries") or []}
    allowed = None if cfg.get("allow_new_jurisdictions", True) else existing_jurisdictions(data_dir)
    if allowed is not None and not allowed:
        raise RuntimeError("allow_new_jurisdictions is false, but data/licences.csv contains no existing jurisdictions")
    ctx = Context(config=cfg, session=make_session(),
                  today=dt.datetime.now(dt.timezone.utc).date().isoformat(),
                  data_dir=data_dir, excluded_countries=excluded, allowed_jurisdictions=allowed, log=log)
    ctx.now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M")
    return ctx


def existing_jurisdictions(data_dir: Path) -> set:
    """ISO-2 jurisdictions already represented in the published master CSV."""
    p = data_dir / "licences.csv"
    if not p.exists():
        return set()
    with open(p, newline="", encoding="utf-8-sig") as fh:
        return {str(r.get("Jurisdiction") or "").strip().upper() for r in csv.DictReader(fh)
                if re.fullmatch(r"[A-Za-z]{2}", str(r.get("Jurisdiction") or "").strip())}


def all_sources(cfg: dict) -> dict:
    """Built-in sources plus the national registers configured in config.yaml."""
    return {**ALL_SOURCES, **national_sources(cfg), **vertical_sources(cfg), **us_state_sources(cfg),
            **wiki_bank_sources(cfg)}


def wiki_bank_sources(cfg: dict) -> dict:
    wb = cfg.get("wiki_banks") or {}
    if not wb.get("countries") or not wb.get("enabled", True):
        return {}
    from .sources.wiki_banks import WikiBanksSource
    return {"wiki_banks": WikiBanksSource(wb)}


# national registers inside the EU/EEA are compared with the EU (EBA) copy; others aren't
EEA_COUNTRIES = {"AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT", "LV",
                 "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE", "IS", "LI", "NO"}


def covered_countries(cfg: dict, data_dir: Path, allowed: set | None = None) -> dict:
    """Countries whose national register is live: {country: its snapshot}.
    For these the sheet shows national data and EU-register changes are only
    logged for comparison."""
    out = {}
    for name, src in national_sources(cfg).items():
        if allowed is not None and src.country not in allowed:
            continue
        snap = load_snapshot(data_dir, name)
        if snap:
            out[src.country] = snap
    return out


def enabled_sources(cfg: dict, only: str | None, allowed_jurisdictions: set | None = None) -> list:
    known = all_sources(cfg)
    names = [n.strip() for n in only.split(",")] if only else [
        n for n, c in (cfg.get("sources") or {}).items() if (c or {}).get("enabled", True) and n != "us_states"
    ] + list(national_sources(cfg)) + list(vertical_sources(cfg)) + list(us_state_sources(cfg)) + list(
        wiki_bank_sources(cfg))
    names = list(dict.fromkeys(names))   # nat_* can appear both here (for min_hours) and under national:
    unknown = [n for n in names if n not in known]
    if unknown:
        sys.exit(f"Unknown source(s): {', '.join(unknown)}. Known: {', '.join(known)}")
    out = [known[n] for n in names]
    if allowed_jurisdictions is not None and not only:
        out = [s for s in out if not s.name.startswith(("nat_", "cfd_", "igm_"))
               or not getattr(s, "country", None)  # curated multi-country entries are filtered individually
               or getattr(s, "country", "") == "EU"
               or getattr(s, "country", "") in allowed_jurisdictions]
    return out


def assemble(cfg: dict, data_dir: Path, ctx: Context, covered: dict | None = None) -> list:
    """Master list = every source's latest snapshot (failed sources keep the last good one)."""
    covered = covered_countries(cfg, data_dir, ctx.allowed_jurisdictions) if covered is None else covered
    records = []
    switched_off = {n for n, c in (cfg.get("sources") or {}).items() if (c or {}).get("enabled", True) is False}
    for name in all_sources(cfg):
        if name in switched_off:
            continue  # source turned off in config.yaml: its old snapshot is not shown
        snap = [r for r in load_snapshot(data_dir, name).values()
                if (r.get("jurisdiction") or "").upper() not in ctx.excluded_countries
                and (ctx.allowed_jurisdictions is None
                     or (r.get("jurisdiction") or "").upper() in ctx.allowed_jurisdictions)]
        if name == "eba":  # national register replaces the EU copy where we have one
            snap = [r for r in snap if r.get("jurisdiction") not in covered]
        records.extend(snap)
    from .sources.acceptance_affiliates import apply_business_roles
    records = apply_business_roles(records)
    # Wikidata / Wikipedia banks only fill gaps: drop any the country's official lists already have
    if any(r.get("source") == "wiki_banks" for r in records):
        from .sources.national import match_name
        official = {((r.get("jurisdiction") or "").upper(), match_name(r.get("name", "")))
                    for r in records if r.get("source") != "wiki_banks"}
        before = len(records)
        records = [r for r in records if r.get("source") != "wiki_banks"
                   or ((r.get("jurisdiction") or "").upper(), match_name(r.get("name", ""))) not in official]
        if before != len(records):
            log.info("wiki_banks: %d banks already on official lists left out", before - len(records))
    # While the one-off FCA scan is running, show the UK firms found so far.
    # They are not diffed (no alerts) until the scan completes.
    if not load_snapshot(data_dir, "fca"):
        preview = fca_mod.preview_records(ctx)
        if preview:
            log.info("FCA: showing %d UK firms found so far (scan still running)", len(preview))
            records.extend(preview)
    if any(r.get("source") in ("fintrac", "boc") for r in records):
        log.info("Canada MSB/PSP linking: %s", canada.link(records))
    from .sources import swiss_sro
    swiss_sro.apply(records, swiss_sro.load_cache(data_dir))
    if any(r.get("source") in ("fincen", "fincen_os") or str(r.get("source", "")).startswith("us_") for r in records):
        log.info("US MSB/state licence linking: %s",
                 usa.link(records, contacts.load(data_dir, contacts.WEB_STATE)))
    from . import flags
    log.info("Do-not-contact / competitor flags: %d firms flagged", flags.annotate(records, data_dir))
    return records


def cmd_contacts(args, cfg, data_dir) -> int:
    """Background job: read firms' own websites for email and phone."""
    ctx = make_context(cfg, data_dir)
    t0 = time.monotonic()
    deadline = t0 + args.hours * 3600
    finish_buffer = 5 * 60       # save state and let in-flight requests finish before the command budget
    records = assemble(cfg, data_dir, ctx)
    c = cfg.get("contacts") or {}
    web = contacts.load(data_dir, contacts.WEB_STATE)
    from . import enrich
    # Company details (LinkedIn, headcount, revenue, websites): Wikidata, then Companies House accounts.
    # Both keep their progress in contacts_web.json, so each run carries on where the last one stopped.
    for label, fn, minutes in (("Wikidata", enrich.wikidata, c.get("wikidata_minutes", 30)),
                               ("Companies House", enrich.companies_house, c.get("companies_house_minutes", 75))):
        if not minutes:
            continue
        left = deadline - time.monotonic() - finish_buffer
        if left <= 0:
            log.info("Contact job time budget used; remaining enrichment carries on next run")
            break
        try:
            kw = {"save": lambda: contacts.save(data_dir, web, contacts.WEB_STATE)} if fn is enrich.companies_house else {}
            log.info("%s: %s", label, fn(ctx, records, web, log, min(float(minutes) * 60, left * 0.4), **kw))
        except Exception:
            log.exception("%s company-details lookup failed (carrying on)", label)
        contacts.save(data_dir, web, contacts.WEB_STATE)
    contacts.apply(records, {**web, **contacts.load(data_dir)})  # websites found via registers/Wikidata
    seconds = deadline - time.monotonic() - finish_buffer
    if seconds > 0:
        contacts.crawl(ctx, records, seconds / 3600, log, workers=int(c.get("parallel_sites", 8)),
                       recheck_days=int(c.get("recheck_days", 180)))
    else:
        contacts.save(data_dir, web, contacts.WEB_STATE)
        log.info("Contact job time budget used before the website crawl; progress saved")
    return 0


class SourceTimeout(Exception):
    pass


@contextlib.contextmanager
def time_limit(seconds: float, name: str):
    """Stop a source that runs too long (it keeps its last good list)."""
    if not seconds or not hasattr(signal, "SIGALRM"):
        yield
        return

    def stop(signum, frame):
        raise SourceTimeout(f"{name} took longer than {seconds / 60:.0f} minutes; stopped (last list kept)")
    old = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


# CFD lists built by guessing from company names (GLEIF names containing 'trading', 'markets', ...).
# A saved list that still holds those guesses is removed, so they can't keep showing if the real list
# fails to load. Lists read from a real register never carry the guess wording, so they are kept.
GUESSED_CFD_SNAPSHOTS = ("cfd_bm", "cfd_vc", "cfd_vg", "cfd_mu", "cfd_nz", "igm_cw", "igm_mt")


def retire_guessed_snapshots(data_dir) -> None:
    import gzip
    for name in GUESSED_CFD_SNAPSHOTS:
        p = data_dir / "snapshots" / (name + ".json.gz")
        if not p.exists():
            continue
        try:
            text = gzip.open(p, "rt", encoding="utf-8").read()
        except Exception:
            continue
        if "name suggests" not in text and "not checked" not in text:
            continue
        for path in (p, p.parent / (name + ".settings")):
            if path.exists():
                path.unlink()
        log.info("Removed guessed CFD list %s; it is rebuilt from the register", name)


def prune_status(cfg, data_dir) -> None:
    """Drop data/debug/national_status.json entries for countries no longer configured, so sources
    that were removed don't keep showing as failing."""
    import json
    p = data_dir / "debug" / "national_status.json"
    if not p.exists():
        return
    try:
        d = json.loads(p.read_text())
    except Exception:
        return
    names = {"": "national", "CFD": "cfd", "iGaming": "igaming"}
    keep = {}
    for key, v in d.items():
        m = re.match(r"^([A-Z]{2})(?: \((\w+)\))?$", key)
        sec = names.get(m.group(2) or "") if m else None
        if sec and m.group(1) in (cfg.get(sec) or {}):
            labels = {f.get("label") for f in (cfg[sec][m.group(1)].get("files") or [])}
            keep[key] = {k: x for k, x in v.items() if k == "date" or k in labels}
    if keep != d:
        p.write_text(json.dumps(keep, indent=1, sort_keys=True, ensure_ascii=False))


def coverage_values(data_dir: Path, allowed: set | None = None) -> list:
    """Rows for a human-readable sheet tab showing incomplete register inputs."""
    p = data_dir / "debug" / "national_status.json"
    try:
        report = json.loads(p.read_text()) if p.exists() else {}
    except (OSError, ValueError):
        report = {}
    rows = [["Jurisdiction / vertical", "Register or file", "Coverage state", "Last checked (UTC)"]]
    for country, values in sorted(report.items()):
        base = country.split(" ", 1)[0].upper()
        if allowed is not None and base != "EU" and base not in allowed:
            continue
        checked = values.get("date", "") if isinstance(values, dict) else ""
        for label, state in sorted((values or {}).items()):
            if label == "date":
                continue
            rows.append([country, label, state, checked])
    if len(rows) == 1:
        rows.append(["", "No national-source diagnostics are available yet", "", ""])
    return rows


def cmd_run(args, cfg, data_dir) -> int:
    selected = args.sources
    if selected == "ch_sro_backfill":
        # An explicit Swiss-only backfill can use the runner's headroom.
        # Scheduled checks continue to use their small daily lookup batch.
        selected = "ch_sro"
        sources_cfg = cfg.get("sources", {})
        swiss = {**sources_cfg.get("ch_sro", {}), "directory_lookups_per_run": None, "timeout_minutes": 120}
        cfg = {**cfg, "sources": {**sources_cfg, "ch_sro": swiss}}
    ctx = make_context(cfg, data_dir)
    if selected == "suppliers":
        if args.no_sheets or not sheets.enabled():
            log.error("Supplier refresh requires Google Sheets")
            return 1
        sheets.publish([], [], {}, log, supplier_context=ctx, suppliers_only=True)
        return 0
    retire_guessed_snapshots(data_dir)
    prune_status(cfg, data_dir)
    all_events, problems, warnings, status = [], [], [], []
    due_file = data_dir / "state" / "last_fetch.json"
    last_fetch = json.loads(due_file.read_text()) if due_file.exists() else {}
    tried_file = data_dir / "state" / "last_attempt.json"
    last_try = json.loads(tried_file.read_text()) if tried_file.exists() else {}
    # GitHub stops a job after 3 hours and then nothing is saved, so the run keeps to a time budget:
    # the main sources go first, then the country / vertical lists, least recently tried first; whatever
    # doesn't fit is left for the next run. Any one source is stopped after `source_timeout_minutes`.
    t0 = time.monotonic()
    budget = float(cfg.get("run_budget_minutes", 140)) * 60
    if args.sources == "snapshots":
        sources = []
        status.append("Republished from saved register snapshots")
    else:
        sources = enabled_sources(cfg, selected, ctx.allowed_jurisdictions)
    if not args.sources:
        lists = ("nat_", "cfd_", "igm_", "us_", "wiki_banks")
        sources = [s for s in sources if not s.name.startswith(lists)] + sorted(
            (s for s in sources if s.name.startswith(lists)), key=lambda s: last_try.get(s.name, ""))
    deferred = []
    for src in sources:
        if not args.sources and time.monotonic() - t0 > budget:
            deferred.append(src.name)
            continue
        log.info("── %s", src.label)
        conf = (cfg.get("sources") or {}).get("us_states" if src.name.startswith("us_") else src.name) or {}
        if src.name == "wiki_banks" and "min_hours" not in conf:
            conf = {**conf, "min_hours": (cfg.get("wiki_banks") or {}).get("min_hours", 0)}
        if src.name.startswith(("nat_", "cfd_", "igm_")) and "min_hours" not in conf:
            vert = not src.name.startswith("nat_")
            conf = {**conf, "min_hours": cfg.get("vertical_min_hours" if vert else "national_min_hours",
                                                 cfg.get("cfd_min_hours", 24) if vert else 12)}
        if getattr(src, "min_hours", None):
            conf = {**conf, "min_hours": src.min_hours}       # set in the country's own config block
        min_hours = float(conf.get("min_hours", 0) or 0)
        fp_now = getattr(src, "fingerprint", None)
        fp_saved = data_dir / "snapshots" / f"{src.name}.settings"
        reader_changed = bool(fp_now) and fp_saved.exists() and fp_saved.read_text() != fp_now
        if min_hours and not args.sources and not reader_changed and load_snapshot(data_dir, src.name):
            last = last_fetch.get(src.name, "")
            if last and (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last)).total_seconds() < min_hours * 3600:
                log.info("%s: checked at %s; next check after %g hours", src.name, last[:16], min_hours)
                status.append(f"{src.name}: not due")
                continue
        last_try[src.name] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
        tried_file.parent.mkdir(parents=True, exist_ok=True)
        tried_file.write_text(json.dumps(last_try, indent=1, sort_keys=True))
        limit = float(conf.get("timeout_minutes", cfg.get("source_timeout_minutes", 40))) * 60
        warning_start = len(ctx.source_warnings)
        try:
            with time_limit(limit, src.name):
                recs = src.fetch(ctx)
        except SourceNotReady as e:
            (log.info if getattr(e, "quiet", False) else log.warning)("%s skipped: %s", src.name, e)
            status.append(f"{src.name}: waiting ({e})")
            if not getattr(e, "quiet", False):
                warnings.append(f"{src.label}: unavailable; last known data retained ({e})")
            continue
        except Exception as e:
            log.exception("%s failed", src.name)
            problems.append(f"{src.label}: {e}")
            status.append(f"{src.name}: FAILED")
            continue
        last_fetch[src.name] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
        due_file.parent.mkdir(parents=True, exist_ok=True)
        due_file.write_text(json.dumps(last_fetch, indent=1, sort_keys=True))
        source_warnings = ctx.source_warnings[warning_start:]
        curr = {r.key: r.to_dict() for r in recs if r.jurisdiction not in ctx.excluded_countries
                and (ctx.allowed_jurisdictions is None or r.jurisdiction in ctx.allowed_jurisdictions)}
        prev = load_snapshot(data_dir, src.name)
        if prev and hasattr(src, "prune_snapshot"):
            prev = src.prune_snapshot(prev, ctx)
        if ctx.allowed_jurisdictions is not None:
            prev = {k: r for k, r in prev.items()
                    if (r.get("jurisdiction") or "").upper() in ctx.allowed_jurisdictions}
        fp = getattr(src, "fingerprint", None)
        fp_file = data_dir / "snapshots" / f"{src.name}.settings"
        if fp and prev and (not fp_file.exists() or fp_file.read_text() != fp):
            log.info("%s: settings changed since the last snapshot; starting a fresh baseline", src.name)
            prev = {}
        if fp:
            fp_file.parent.mkdir(parents=True, exist_ok=True)
            fp_file.write_text(fp)
        if getattr(src, "suppress_change_alerts", False):
            # The curated business list is authoritative for its own rows and publishes no licence events.
            _, merged = diff({key: prev[key] for key in curr.keys() & prev.keys()}, curr, ctx.now, False)
            save_snapshot(data_dir, src.name, merged)
            detail = "; ".join(str(w) for w in source_warnings)
            status.append(f"{src.name}: DEGRADED ({detail[:350]})" if detail
                          else f"{src.name}: ok ({len(curr)} evidence entries)")
            warnings.extend(str(w) for w in source_warnings)
            log.info("%s: %d evidence entries", src.name, len(curr))
            continue
        if not prev:
            _, merged = diff({}, curr, ctx.now, src.removal_is_event)
            save_snapshot(data_dir, src.name, merged)
            log.info("%s: baseline saved with %d records (no change alerts on the first run)", src.name, len(curr))
            if source_warnings:
                details = "; ".join(w.get("message", str(w)) if isinstance(w, dict) else str(w)
                                    for w in source_warnings)
                status.append(f"{src.name}: DEGRADED baseline {len(curr)} ({details[:350]})")
                warnings.append(f"{src.label}: partial coverage ({details})")
            else:
                status.append(f"{src.name}: baseline {len(curr)}")
            continue
        try:
            check_drop(prev, curr, float(cfg.get("drop_guard", 0.7)))
        except SuspiciousDrop as e:
            log.error("%s: %s", src.name, e)
            problems.append(f"{src.label}: {e}")
            status.append(f"{src.name}: FAILED (drop guard)")
            continue
        track_services = bool((cfg.get("sources", {}).get(src.name) or {}).get("track_services", True))
        events, merged = diff(prev, curr, ctx.now, src.removal_is_event, track_services)
        if getattr(src, "suppress_change_alerts", False):
            # A customer-acceptance list is not a regulator register. Its
            # additions must never be announced as new gambling licences.
            log.info("%s: policy list updated; licence-style alerts suppressed", src.name)
            events = []
        friendly_labels(events)
        save_snapshot(data_dir, src.name, merged)
        if src.name.startswith("nat_") and getattr(src, "country", "") in EEA_COUNTRIES:
            compare.log_events(data_dir, events, "national")
        elif src.name == "eba":
            covered = covered_countries(cfg, data_dir, ctx.allowed_jurisdictions)
            shadow = [e for e in events if e["jurisdiction"] in covered]
            compare.log_events(data_dir, shadow, "eu")
            if shadow:
                log.info("eba: %d changes in %s logged for comparison only (national register is the source there)",
                         len(shadow), ", ".join(sorted({e["jurisdiction"] for e in shadow})))
            events = [e for e in events if e["jurisdiction"] not in covered]
        all_events.extend(events)
        c = Counter(e["event_label"] for e in events)
        log.info("%s: %d records, %d changes %s", src.name, len(curr), len(events), dict(c))
        if source_warnings:
            details = "; ".join(w.get("message", str(w)) if isinstance(w, dict) else str(w)
                                for w in source_warnings)
            status.append(f"{src.name}: DEGRADED ({details[:350]})")
            warnings.append(f"{src.label}: partial coverage; last known records retained where available ({details})")
        else:
            status.append(f"{src.name}: ok ({len(events)} changes)")

    if all_events:
        append_changes_csv(data_dir, all_events)

    if deferred:
        log.warning("Run time budget used up: %d sources left for the next run (%s)",
                    len(deferred), ", ".join(deferred[:30]) + (" ..." if len(deferred) > 30 else ""))
        status.append(f"{len(deferred)} sources deferred to the next run")
    fl = cfg.get("flags") or {}
    spare = budget + float(cfg.get("run_reserve_minutes", 25)) * 60 - (time.monotonic() - t0)
    if fl.get("enabled", False) and not args.sources and spare > 120:
        try:      # related entities of do-not-contact companies and competitors (GLEIF / Wikidata)
            from . import flags
            flags.expand(ctx, min(float(fl.get("seconds_per_run", 900)), spare - 60), int(fl.get("refresh_days", 30)))
        except Exception:
            log.exception("Do-not-contact related-entity lookup failed (flags from the lists still apply)")
    covered = covered_countries(cfg, data_dir, ctx.allowed_jurisdictions)
    records = assemble(cfg, data_dir, ctx, covered)
    if (cfg.get("contacts") or {}).get("enabled", True) and not args.sources \
            and not args.no_contacts:
        try:
            log.info("Contacts from registers/Wikidata: %s", contacts.enrich_registers(ctx, records, log))
        except Exception:
            log.exception("Contact lookup failed (list still published)")
    log.info("Contact details filled in: %s", contacts.apply(records, contacts.load_all(data_dir)))
    write_licences_csv(data_dir, records)

    if covered:  # keep a CSV copy of the comparison in the repo too
        rows = compare.report(data_dir, covered, load_snapshot(data_dir, "eba"), ctx.now)
        import csv as _csv
        with open(data_dir / "source_check.csv", "w", newline="", encoding="utf-8") as f:
            _csv.writer(f).writerows(rows)

    from .http import BLOCKED
    for host, text in BLOCKED.items():  # what each site's robots.txt actually says, for checking other routes
        try:
            (data_dir / "debug").mkdir(parents=True, exist_ok=True)
            (data_dir / "debug" / f"robots_{host}.txt").write_text(text[:20000])
        except Exception:
            pass
    run_info = {"finished": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M"),
                "sources_status": "; ".join(status), "changes": len(all_events),
                "problems": problems, "warnings": warnings}
    if args.no_sheets:
        log.info("Skipping Google Sheets (--no-sheets)")
    elif sheets.enabled():
        try:
            extra = {"MiCA CASPs (EU-EEA)": sheets.mica_tab(records)}
            if covered:
                extra["Source check"] = compare.report(data_dir, covered, load_snapshot(data_dir, "eba"), ctx.now)
            extra["Coverage"] = coverage_values(data_dir, ctx.allowed_jurisdictions)
            if any(r.get("source") == "fintrac" for r in records):
                try:
                    from . import canada_shortlist
                    log.info("Canada MSB screening columns: %s", canada_shortlist.annotate(
                        records, data_dir, ctx.session, minutes=float(cfg.get("canada_screening_minutes", 6))))
                except Exception as e:
                    warnings.append(f"Canada MSB screening columns not filled: {e}")
                    log.warning("Canada MSB screening columns not filled: %s", e)
            web_search = ctx.source_config("igm_acceptance_affiliates").get("web_search")
            if web_search:
                from .sources.affiliate_web import search_tabs
                extra.update(search_tabs(ctx, records, web_search))
            sheets.publish(records, recent_changes(data_dir, int(cfg.get("sheet_change_rows", 5000))), run_info, log,
                           per_country=bool(cfg.get("sheet_country_tabs", True)), extra_tabs=extra,
                           marks_file=data_dir / "state" / "manual_marks.json", supplier_context=ctx)
        except Exception as e:
            log.exception("Google Sheets update failed")
            problems.append(f"Google Sheets: {e}")
            run_info["problems"] = problems
    else:
        log.info("Google Sheets not configured (GOOGLE_SERVICE_ACCOUNT_JSON / SHEET_ID); CSV written to data/")

    (data_dir / "last_run.json").write_text(json.dumps(run_info, indent=2))

    if notify.telegram_enabled() and not args.no_email:
        notify.telegram_connect(log)
    if notify.enabled() and (all_events or problems) and not args.no_email:
        try:
            notify.send(all_events, problems, log, ctx.today, telegram_config=cfg.get("telegram") or {})
        except Exception:
            log.exception("Alert failed")
    log.info("Done: %s", run_info["sources_status"])
    return 1 if problems else 0


def cmd_seed(args, cfg, data_dir) -> int:
    ctx = make_context(cfg, data_dir)
    try:
        fca_mod.seed(ctx, args.hours)
    except SourceNotReady as e:
        log.error("%s", e)
        return 1
    return 0


def cmd_status(args, cfg, data_dir) -> int:
    ctx = make_context(cfg, data_dir)
    print("FCA seed:", fca_mod.seed_progress(fca_mod.load_state(ctx)))
    for name in all_sources(cfg):
        snap = load_snapshot(data_dir, name)
        act = sum(1 for r in snap.values() if r.get("active"))
        print(f"{name:6} {len(snap):6} records, {act} active")
    return 0


def cmd_doctor(args, cfg, data_dir) -> int:
    ctx = make_context(cfg, data_dir)
    rc = 0
    for src in enabled_sources(cfg, args.sources, ctx.allowed_jurisdictions):
        if src.name == "fca":
            client = fca_mod.FCAClient(ctx, 2)
            firm = client.firm(900562)
            print("\nFCA sample lookup FRN 900562:", json.dumps(firm, indent=1)[:1500])
            continue
        try:
            recs = src.fetch(ctx)
        except Exception as e:
            print(f"\n{src.name}: FAILED – {e}")
            rc = 1
            continue
        types = Counter(r.licence_type for r in recs)
        juris = Counter(r.jurisdiction for r in recs)
        print(f"\n{src.name}: {len(recs)} records")
        print("  types:", dict(types.most_common(10)))
        print("  jurisdictions:", dict(juris.most_common(12)))
        for r in recs[:3]:
            print("  e.g.", json.dumps(r.to_dict(), ensure_ascii=False)[:400])
    return rc


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="regtracker")
    p.add_argument("--config", default=str(ROOT / "config.yaml"))
    p.add_argument("--data", default=str(ROOT / "data"))
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--sources", help="Comma-separated source names, 'ch_sro_backfill' for all due Swiss directory checks, 'suppliers' for supplier tabs only, or 'snapshots' to republish saved records")
    r.add_argument("--no-sheets", action="store_true")
    r.add_argument("--no-email", action="store_true")
    r.add_argument("--no-contacts", action="store_true", help="skip register/Wikidata contact lookups")
    s = sub.add_parser("fca-seed")
    s.add_argument("--hours", type=float, default=5.5)
    d = sub.add_parser("doctor")
    d.add_argument("--sources")
    sub.add_parser("status")
    c = sub.add_parser("contacts")
    c.add_argument("--hours", type=float, default=5.0)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    cfg = load_config(Path(args.config))
    data_dir = Path(args.data)
    os.environ.setdefault("REGTRACKER_DATA", str(data_dir))
    data_dir.mkdir(parents=True, exist_ok=True)
    return {"run": cmd_run, "fca-seed": cmd_seed, "doctor": cmd_doctor,
            "status": cmd_status, "contacts": cmd_contacts}[args.cmd](args, cfg, data_dir)
