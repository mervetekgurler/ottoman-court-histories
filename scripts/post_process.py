#!/usr/bin/env python3
"""
Post-Processing Script
======================
Cleans raw OCR JSONs, fixes structural errors, merges cross-page continuations,
tracks Hijri year markers, and outputs a single events CSV.

Usage:
    python post_process.py --raw path/to/raw_jsons/ --out path/to/clean_jsons/ --csv events.csv --start-year 1166
    python post_process.py --raw path/to/raw_jsons/ --out path/to/clean_jsons/ --csv events.csv --start-year 1166 --work vasif_1752

Fixes applied (per-page pass):
    Case 1 — body key missing entirely:
        Subheading text is appended to the previous event's body. Event is dropped.

    Case 2 — suspect keyword in subheading (madde, nazm, mısra, trailing punctuation):
        Subheading moved to front of body with \\n\\n separator. Subheading set to null.

    Case 3 — null body, not a year marker:
        Same restructure as case 2.

    Case 4 — subheading longer than body AND normal subheading median:
        Same restructure as case 2.

    Case 5 — year marker with body text (model forgot to split the event):
        Event is split into two:
          (a) A clean year marker       {subheading: YEAR_TITLE, body: null}
          (b) An editorial continuation {subheading: "[introduction to year_title_lowercased]", body: <original body>}
        The "[introduction to ...]" prefix marks the inserted event visually and
        prevents is_year_marker_sub() from re-matching it.
"""

import os
import re
import csv
import sys
import json
import argparse
from pathlib import Path
from statistics import median


# ─── Patterns ─────────────────────────────────────────────────────────────────

VEKAYI_PATTERN = re.compile(r"VEK[AÂĀ]Y[İI]", re.IGNORECASE)
SENE_PATTERN   = re.compile(r"sene", re.IGNORECASE)

SUSPECT_PATTERNS = [
    re.compile(r"m[aâ]dde",      re.IGNORECASE),
    re.compile(r"n[aâ]zm",       re.IGNORECASE),
    re.compile(r"n[aâ]z[iıî]m",  re.IGNORECASE),
    re.compile(r"m[iîı]sra",     re.IGNORECASE),
    re.compile(r":$"),
    re.compile(r"\.$"),
    re.compile(r",$"),
    re.compile(r";$"),
]

# Arabic/Ottoman definite article prefix — bodies starting with these are not
# genuine lowercase starts and should not be flagged.
EL_PREFIX_PATTERN = re.compile(r"^e[lŀ][-\u2010\u2011]", re.IGNORECASE)

# Volume/section title markers inserted editorially by the OCR model,
# e.g. "[METİN CİLD-İ SÂNÎ]", "[METİN CİLD-İ SÂLİS]".
# These are structural dividers, not events, and should pass through unchanged.
VOLUME_TITLE_PATTERN = re.compile(r"^\[MET[İI]N\b", re.IGNORECASE)


# ─── Utilities ────────────────────────────────────────────────────────────────

def parse_raw_response(raw):
    """Strip markdown fences and parse JSON. Returns (parsed_dict, error_str)."""
    if raw is None:
        return None, "raw_response is None"

    cleaned = raw.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    try:
        return json.loads(cleaned), None
    except json.JSONDecodeError as e:
        return None, str(e)


def is_year_marker_sub(sub):
    """Return True if a subheading looks like a VEKĀYİ year title.
    Explicitly excludes editorially-inserted [introduction to ...] subheadings.
    """
    if not sub:
        return False
    if sub.startswith("[introduction to "):
        return False
    return (
        VEKAYI_PATTERN.search(sub) and SENE_PATTERN.search(sub)
        or VEKAYI_PATTERN.search(sub) and is_uppercase_title(sub)
    )


def is_uppercase_title(s):
    """≥ 80 % of alphabetic characters are uppercase."""
    letters = [c for c in s if c.isalpha()]
    if not letters:
        return False
    return sum(1 for c in letters if c.isupper()) / len(letters) >= 0.80


def compute_normal_subheading_median(json_files):
    """
    Median subheading length across 'normal' events:
    has both subheading and body, sub shorter than body, not a year marker.
    """
    lengths = []
    for jf in json_files:
        with open(jf, "r", encoding="utf-8") as f:
            wrapper = json.load(f)
        parsed, err = parse_raw_response(wrapper.get("raw_response"))
        if err:
            continue
        for ev in parsed.get("events", []):
            if not isinstance(ev, dict):
                continue
            sub  = ev.get("subheading") or ""
            body = ev.get("body")
            body_empty = body is None or body in ("null", "")
            if sub and not body_empty and not VEKAYI_PATTERN.search(sub) and len(sub) < len(body):
                lengths.append(len(sub))
    return median(lengths) if lengths else 40


# ─── Fix pass ─────────────────────────────────────────────────────────────────

def fix_events(events, normal_subheading_median):
    """
    Fix structural problems in one page's event list.

    Returns (cleaned_events, fix_log) where fix_log is a list of
    (case_key, original_1based_index) tuples.
    """
    if not isinstance(events, list):
        return events, []

    cleaned    = []
    fix_log    = []

    for idx, ev in enumerate(events, start=1):
        if not isinstance(ev, dict):
            cleaned.append(ev)
            continue

        sub  = ev.get("subheading") or ""
        body = ev.get("body")
        body_empty = body is None or body in ("null", "")

        # ── Case 1: body key missing entirely ────────────────────
        if "body" not in ev:
            if cleaned and isinstance(cleaned[-1], dict):
                prev = cleaned[-1].get("body") or ""
                cleaned[-1]["body"] = f"{prev} {sub}".strip()
            fix_log.append(("case1", idx))
            continue  # drop this malformed event

        # ── Case 5: year marker WITH body (model forgot to split) ─
        # Split into a clean year event + a continuation with a derived subheading.
        # The "[introduction to ...]" prefix makes editorially-inserted events
        # visually distinct and prevents is_year_marker_sub() from re-matching them.
        if is_year_marker_sub(sub) and not body_empty:
            cleaned.append({"subheading": sub, "body": None})
            cleaned.append({"subheading": f"[introduction to {sub.lower()}]", "body": body})
            fix_log.append(("case5", idx))
            continue

        # ── Skip clean year markers ───────────────────────────────
        if is_year_marker_sub(sub) and body_empty:
            cleaned.append(ev)
            continue

        # ── Pass through volume title markers unchanged ───────────
        # e.g. body="[METİN CİLD-İ SÂNÎ]" with no subheading.
        # These are structural dividers emitted by the model and should
        # not be restructured by cases 2/3/4.
        if not sub and not body_empty and VOLUME_TITLE_PATTERN.match(body or ""):
            cleaned.append(ev)
            continue

        # ── Cases 2 / 3 / 4: restructure in place ────────────────

        is_suspect = bool(sub) and any(pat.search(sub) for pat in SUSPECT_PATTERNS)
        is_null_body = bool(sub) and body_empty
        is_long_sub = (
            bool(sub)
            and not body_empty
            and len(sub) > len(body or "")
            and len(sub) > normal_subheading_median
        )

        if is_suspect or is_null_body or is_long_sub:
            existing_body = "" if body_empty else (body or "")
            ev["body"]       = f"{sub}\n\n{existing_body}".strip()
            ev["subheading"] = None
            case = "case2" if is_suspect else "case3" if is_null_body else "case4"
            fix_log.append((case, idx))

        cleaned.append(ev)

    return cleaned, fix_log


# ─── Merge continuations + year tracking ──────────────────────────────────────

def merge_continuations(clean_dir, start_year):
    """
    Walk cleaned page files in order. Merge cross-page continuations and
    track year markers.

    Rules:
    - VEKĀYİ year marker (body null/empty): flush current event, increment year,
      do NOT emit the marker as an event.
    - subheading is None: continuation — append body to current event.
    - subheading present: start a new event (flush previous first).

    Returns a list of event dicts: {subheading, body, pages, year}
    """
    clean_dir  = Path(clean_dir)
    page_files = sorted(
        clean_dir.glob("page_*.json"),
        key=lambda p: int(p.stem.split("_")[1])
    )

    merged_events = []
    current_event = None
    current_year  = start_year

    for pf in page_files:
        with open(pf, "r", encoding="utf-8") as f:
            page = json.load(f)

        page_num = page.get("page")
        events   = page.get("events", [])

        for ev in events:
            if not isinstance(ev, dict):
                continue

            sub  = ev.get("subheading")
            body = ev.get("body") or ""

            # ── Year marker ───────────────────────────────────────
            if sub and is_year_marker_sub(sub) and not body.strip():
                if current_event is not None:
                    merged_events.append(current_event)
                    current_event = None
                current_year += 1
                continue

            # ── Volume title marker (e.g. [METİN CİLD-İ SÂNÎ]) ───
            # Structural divider — flush current event, emit as its own
            # standalone event, then reset so the next real event starts fresh.
            if sub is None and VOLUME_TITLE_PATTERN.match(body):
                if current_event is not None:
                    merged_events.append(current_event)
                merged_events.append({
                    "subheading": None,
                    "body":       body,
                    "pages":      [page_num],
                    "year":       current_year,
                })
                current_event = None
                continue

            # ── Continuation (no subheading) ──────────────────────
            if sub is None:
                if current_event is not None:
                    if body:
                        prev = current_event.get("body") or ""
                        current_event["body"] = f"{prev}\n{body}".strip()
                    pages = current_event.setdefault("pages", [])
                    if page_num not in pages:
                        pages.append(page_num)
                else:
                    # Edge case: corpus starts mid-event
                    current_event = {
                        "subheading": None,
                        "body":       body,
                        "pages":      [page_num],
                        "year":       current_year,
                    }
                continue

            # ── New event ─────────────────────────────────────────
            if current_event is not None:
                merged_events.append(current_event)

            current_event = {
                "subheading": sub,
                "body":       body,
                "pages":      [page_num],
                "year":       current_year,
            }

    if current_event is not None:
        merged_events.append(current_event)

    return merged_events


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Post-process raw OCR JSONs into a clean events CSV.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--raw",        required=True,
                        help="Directory of raw page_*.json files (OCR output).")
    parser.add_argument("--out",        required=True,
                        help="Directory to write cleaned page_*.json files.")
    parser.add_argument("--csv",        required=True,
                        help="Output CSV file path for merged events.")
    parser.add_argument("--start-year", required=True, type=int,
                        help="First Hijri year covered by this work (e.g. 1166). "
                             "Each VEKĀYİ marker encountered increments this by 1.")
    parser.add_argument("--work",       default=None,
                        help="Optional work identifier written to the CSV (e.g. vasif_1752).")
    args = parser.parse_args()

    raw_dir   = Path(args.raw)
    clean_dir = Path(args.out)
    csv_path  = Path(args.csv)
    csv_path.parent.mkdir(parents=True, exist_ok=True)

    if not raw_dir.exists():
        print(f"ERROR: --raw directory not found: {raw_dir}", file=sys.stderr)
        sys.exit(1)

    clean_dir.mkdir(parents=True, exist_ok=True)

    raw_files = sorted(
        raw_dir.glob("page_*.json"),
        key=lambda p: int(p.stem.split("_")[1])
    )
    if not raw_files:
        print(f"ERROR: No page_*.json files found in {raw_dir}", file=sys.stderr)
        sys.exit(1)

    # ── Phase 1: per-page fix pass ────────────────────────────────
    print(f"Computing normal subheading median…", file=sys.stderr)
    normal_median = compute_normal_subheading_median(raw_files)
    print(f"  median = {normal_median} chars", file=sys.stderr)

    parse_errors = []
    fix_log      = []

    for jf in raw_files:
        with open(jf, "r", encoding="utf-8") as f:
            wrapper = json.load(f)

        parsed, err = parse_raw_response(wrapper.get("raw_response"))
        if err:
            parse_errors.append({"file": jf.name, "error": err})
            continue

        events, fixed = fix_events(parsed.get("events", []), normal_median)
        if fixed:
            fix_log.append({"file": jf.name, "fixed": fixed})

        clean = {"page": parsed.get("page"), "events": events}
        out_path = clean_dir / jf.name
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)

    # ── Phase 1 summary ───────────────────────────────────────────
    print(f"\n✅ Processed {len(raw_files)} pages → {clean_dir}/")

    if parse_errors:
        print(f"\n❌ Parse errors ({len(parse_errors)}):")
        for e in parse_errors:
            print(f"  - {e['file']}: {e['error']}")
    else:
        print("✅ No parse errors")

    case_labels = {
        "case1": "Malformed events (body key missing)",
        "case2": "Suspect keyword in subheading",
        "case3": "Null body, non-year",
        "case4": "Subheading longer than body and median",
        "case5": "Year marker with body text (split into two events)",
    }
    for case_key, label in case_labels.items():
        files = []
        for item in fix_log:
            idxs = [i for (c, i) in item["fixed"] if c == case_key]
            if idxs:
                files.append({"file": item["file"], "idxs": idxs})
        if files:
            total = sum(len(x["idxs"]) for x in files)
            print(f"\n🔧 {label} ({total} events across {len(files)} files):")
            for x in files:
                print(f"  - {x['file']}: events {x['idxs']}")

    # ── Phase 2: merge continuations ──────────────────────────────
    print(f"\nMerging continuations (start year: {args.start_year})…", file=sys.stderr)
    merged_events = merge_continuations(clean_dir, args.start_year)

    with_year    = sum(1 for e in merged_events if e.get("year"))
    without_year = sum(1 for e in merged_events if not e.get("year"))
    print(f"\n✅ Merged events: {len(merged_events)}")
    print(f"   With year:    {with_year}")
    if without_year:
        print(f"   ⚠️  Without year: {without_year}  (events before first VEKĀYİ marker)")

    # ── Phase 3: write CSV ────────────────────────────────────────
    fieldnames = ["event_id", "subheading", "body", "pages", "year"]
    if args.work:
        fieldnames = ["work"] + fieldnames

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for i, ev in enumerate(merged_events, start=1):
            row = {
                "event_id":  i,
                "subheading": ev.get("subheading") or "",
                "body":       ev.get("body") or "",
                "pages":      ",".join(map(str, ev.get("pages", []))),
                "year":       ev.get("year") or "",
            }
            if args.work:
                row["work"] = args.work
            writer.writerow(row)

    print(f"\n✅ Saved {len(merged_events)} events → {csv_path}")


if __name__ == "__main__":
    main()
