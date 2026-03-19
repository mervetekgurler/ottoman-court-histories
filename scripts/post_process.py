#!/usr/bin/env python3
"""
Post-Processing Script
======================
Cleans raw OCR JSONs, fixes structural errors, merges cross-page continuations,
tracks Hijri year markers, and outputs a single events CSV.

Usage:
    python post_process.py --raw path/to/raw_jsons/ --out path/to/clean_jsons/ --csv events.csv --start-year 1166
    python post_process.py --raw path/to/raw_jsons/ --out path/to/clean_jsons/ --csv events.csv --start-year 1166 --work vasif_1752
    python post_process.py --raw path/to/raw_jsons/ --out path/to/clean_jsons/ --csv events.csv --start-year 1190 --year-mode from-marker

    # No-year mode: use when year markers repeat or are ambiguous.
    python post_process.py --raw ... --out ... --csv ... --no-year

    # Skip-list: prevent specific events from being restructured by any of cases 2/3/4.
    # Copy [skip id: PAGE:INDEX] values from the QC report into a plain text file.
    # Lines starting with # are comments. Example:
    #   285:2
    #   93:1
    python post_process.py --raw ... --out ... --csv ... --start-year 1190 --skip skip.txt

    # Exclude pages: skip specific pages entirely (e.g. a table of contents).
    # Accepts individual pages and ranges, comma-separated.
    # Examples: --exclude-pages 374-385
    #           --exclude-pages 374-385,400,412
    python post_process.py --raw ... --out ... --csv ... --start-year 1190 --exclude-pages 374-385

    Work name is inferred from the --raw folder name; override with --work.
    --year-mode mid (default): work starts mid-year, first marker = start_year+1.
    --year-mode from-marker:   work has intro material, first marker = start_year.
    --no-year and --start-year/--year-mode are mutually exclusive.

    subheading_note handling:
    If an event has a subheading_note field, it is appended to the body using the
    separator '[NOTE: ...]'. If body is null, the note becomes the entire body.
    Events with a subheading_note are exempt from cases 2/3/4 restructuring.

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

    Case 7 — subheading consists entirely of Arabic/Persian script:
        Almost certainly an inline Quranic or literary quote misidentified as a
        heading. Same restructure as cases 2/3/4: subheading moved to front of
        body, subheading set to null so it merges as a continuation.
        Runs before the note-exempt bypass so Arabic-script subheadings are
        always demoted even when a subheading_note is present.

    Case 8 — body starts with a lowercase letter (mid-sentence continuation):
        The event is a false split — the body continues a sentence from the
        preceding event. Same restructure as cases 2/3/4: subheading moved
        to front of body, subheading set to null so the merge pass folds it
        into the previous event.
        Exceptions: bodies starting with el-/ez-/be- prefixes are genuine
        sentence starts and are not demoted. Skip-list entries and
        note-bearing events are also exempt.

    Case 6 — clean year marker immediately followed by a subheading-null event:
        The following event's subheading is set to "[introduction to year_title_lowercased]".
        This mirrors the Case 5 output format for the case where the model correctly
        nulled the year marker body but forgot to give the next event its own subheading.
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

VEKAYI_PATTERN = re.compile(r"V[EAÂĀ][KĶ][AÂĀ]Y[İI]", re.IGNORECASE)
SENE_PATTERN   = re.compile(r"sene", re.IGNORECASE)

SUSPECT_PATTERNS = [
    re.compile(r"\bm[aâ]dde\s*[:.،]?\s*$",      re.IGNORECASE),
    re.compile(r"n[aâ]zm",       re.IGNORECASE),
    re.compile(r"n[aâ]z[iıî]m",  re.IGNORECASE),
    re.compile(r"m[iîı]sra",     re.IGNORECASE),
    re.compile(r"[sş][iîı]['\u2018\u2019]?[iy]?[iîı]r", re.IGNORECASE), # şiir, şi'r, şi'ir, siir, si'r
    re.compile(r"b[eé]yt", re.IGNORECASE), # beyt
    re.compile(r":$"),
    re.compile(r"\.$"),
    re.compile(r",$"),
    re.compile(r";$"),
]

# Arabic/Ottoman definite article prefix — bodies starting with these are not
# genuine lowercase starts and should not be flagged.
# expanded to include ez- and be- like ez-Kadim or be-Hikmet
EL_PREFIX_PATTERN = re.compile(r"^(e[lz]|be)[-\u2010\u2011]", re.IGNORECASE)

# Lowercase body start — indicates the body continues mid-sentence.
# Character class contains ONLY lowercase Ottoman/Latin letters.
LOWERCASE_BODY_PATTERN = re.compile(
    r"^[\u0027\u2018\u2019\u201C\u02BB\u02BC]?\s*"
    r"[a-z\u011F\u00FC\u015F\u0131\u00F6\u00E7"
    r"\u00E2\u00EE\u00FB\u017C\u017E\u015B\u0144\u00F3\u0107]"
)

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


def parse_exclude_pages(spec):
    """Parse a comma-separated list of pages/ranges into a set of ints.
    e.g. '374-385,400,412' -> {374,375,...,385,400,412}
    """
    result = set()
    if not spec:
        return result
    for part in spec.split(','):
        part = part.strip()
        if '-' in part:
            a, b = part.split('-', 1)
            result.update(range(int(a), int(b) + 1))
        else:
            result.add(int(part))
    return result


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


def is_arabic_script_only(s):
    if not s:
        return False
    # Strip leading manuscript page markers like [28b], [M1 5] etc.
    stripped = re.sub(r'^\[[^\]]*\]\s*', '', s)
    has_arabic = bool(re.search(r'[\u0600-\u06FF]', stripped))
    has_latin  = bool(re.search(r'[A-Za-z\u011F\u00FC\u015F\u0131\u00F6\u00E7\u00E2\u00EE\u00FB\u011E\u00DC\u015E\u0130\u00D6\u00C7\u00C2\u00CE\u00DB]', stripped))
    return has_arabic and not has_latin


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

def fix_events(events, normal_subheading_median, skip_indices=None):
    """
    Fix structural problems in one page's event list.

    Returns (cleaned_events, fix_log) where fix_log is a list of
    (case_key, original_1based_index) tuples.

    skip_indices: a set of 1-based event indices (ints) within this page that
    should bypass cases 2/3/4 restructuring. Copy [skip id: PAGE:INDEX] values
    from the QC report.

    subheading_note: if an event carries this field, its text is merged into the
    body as '[NOTE: <text>]' before any restructuring check. Events with a
    subheading_note are then exempt from cases 2/3/4 (the note signals the
    subheading is genuine even when body is null).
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

        # ── subheading_note: merge into body before any restructuring ────
        note = ev.get("subheading_note") or ""
        if note:
            if body_empty:
                ev["body"] = f"[NOTE: {note}]"
            else:
                ev["body"] = f"{body}\n\n[NOTE: {note}]"
            # Re-evaluate body_empty after note merge
            body   = ev["body"]
            body_empty = False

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

        # ── Case 7: Arabic/Persian-script-only subheading ─────────
        # Must run before the note-exempt bypass so Arabic-script subheadings
        # are always demoted even when a subheading_note is present.
        # The note text was already merged into ev["body"] above, so it is
        # preserved correctly after demotion.
        if bool(sub) and is_arabic_script_only(sub):
            existing_body = "" if body_empty else (body or "")
            ev["body"]       = f"{sub}\n\n{existing_body}".strip()
            ev["subheading"] = None
            fix_log.append(("case7", idx))
            cleaned.append(ev)
            continue

        # ── Skip-list / note-exempt: bypass restructuring ─────────────
        # Skip-list protects from all of cases 2/3/4.
        # Note presence exempts from cases 3/4 but NOT case 2 (suspect keyword).
        is_suspect = bool(sub) and any(pat.search(sub) for pat in SUSPECT_PATTERNS)
        skip_listed = bool(skip_indices and idx in skip_indices)
        if skip_listed or (note and not is_suspect):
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

    # ── Case 8: lowercase body start (mid-sentence continuation) ────────
    # Second pass over cleaned so it sees the final subheading/body state
    # after cases 2/3/4/7 have already fired.
    for i, ev in enumerate(cleaned):
        if not isinstance(ev, dict):
            continue
        sub  = ev.get("subheading") or ""
        body = ev.get("body") or ""
        if not sub or not body:
            continue
        if is_year_marker_sub(sub):
            continue
        if skip_indices and (i + 1) in skip_indices:
            continue
        if ev.get("subheading_note"):
            continue
        if (LOWERCASE_BODY_PATTERN.match(body)
                and not EL_PREFIX_PATTERN.match(body)):
            ev["body"]       = f"{sub}\n\n{body}".strip()
            ev["subheading"] = None
            fix_log.append(("case8", i + 1))

    # ── Case 6: year marker immediately followed by a null-subheading event ──
    # If the model correctly emitted {subheading: YEAR_TITLE, body: null} but
    # then gave the very next event no subheading, assign it the same
    # "[introduction to year_title_lowercased]" label that Case 5 would have
    # produced had the body been attached to the year marker directly.
    for i, ev in enumerate(cleaned):
        if not isinstance(ev, dict):
            continue
        sub = ev.get("subheading") or ""
        body = ev.get("body")
        body_empty = body is None or body in ("null", "")
        if is_year_marker_sub(sub) and body_empty:
            # Look at the immediately following event
            if i + 1 < len(cleaned):
                nxt = cleaned[i + 1]
                if isinstance(nxt, dict) and not nxt.get("subheading"):
                    nxt["subheading"] = f"[introduction to {sub.lower()}]"
                    fix_log.append(("case6", i + 2))  # 1-based index of the next event

    return cleaned, fix_log


# ─── Merge continuations + year tracking ──────────────────────────────────────

def merge_continuations(clean_dir, start_year=None, year_mode="mid", no_year=False, excluded_pages=None):
    """
    Walk cleaned page files in order. Merge cross-page continuations and
    track year markers.

    Rules:
    - VEKĀYİ year marker (body null/empty): flush current event, update year,
      do NOT emit the marker as an event.
    - subheading is None: continuation — append body to current event.
    - subheading present: start a new event (flush previous first).

    year_mode controls how the first marker is handled:
    - 'mid' (default): year starts at start_year; each marker increments by 1.
      Use when the corpus begins mid-year and the first marker is year 2.
    - 'from-marker': year starts at start_year; the first marker sets the year
      to start_year (no increment); subsequent markers increment normally.
      Use when the corpus opens with introductory material and the first marker
      refers to start_year itself.
    In both modes, pre-marker events carry start_year.

    no_year=True: instead of integer years, each event's 'year' field holds the
    raw subheading text of the most recent year marker. Events before the first
    marker are backfilled with that first marker text once it is seen.

    excluded_pages: set of filename page numbers to skip entirely.

    Returns a list of event dicts: {subheading, body, filename_pages, model_pages, year}
    # filename_pages = PDF page numbers from filenames (physical, authoritative)
    # model_pages    = page numbers reported by the OCR model (for manuscript citation)
    """
    clean_dir  = Path(clean_dir)
    page_files = sorted(
        clean_dir.glob("page_*.json"),
        key=lambda p: int(p.stem.split("_")[1])
    )

    merged_events     = []
    page_mismatches   = []
    current_event     = None
    current_year      = start_year   # integer (normal mode); None in no-year mode
    current_marker    = None         # raw marker text (no-year mode)
    first_marker_seen = False

    for pf in page_files:
        with open(pf, "r", encoding="utf-8") as f:
            page = json.load(f)

        filename_page = int(pf.stem.split("_")[1])
        if excluded_pages and filename_page in excluded_pages:
            continue
        model_page    = page.get("page")
        if model_page is not None and model_page != filename_page:
            page_mismatches.append((filename_page, model_page))
        events        = page.get("events", [])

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
                if no_year:
                    if not first_marker_seen:
                        for e in merged_events:
                            e["year"] = sub
                    current_marker = sub
                else:
                    if year_mode == "from-marker" and not first_marker_seen:
                        # First marker declares start_year itself — don't increment.
                        pass
                    else:
                        current_year += 1
                first_marker_seen = True
                continue

            # ── Volume title marker (e.g. [METİN CİLD-İ SÂNÎ]) ───
            # Structural divider — flush current event, emit as its own
            # standalone event, then reset so the next real event starts fresh.
            if sub is None and VOLUME_TITLE_PATTERN.match(body):
                if current_event is not None:
                    merged_events.append(current_event)
                merged_events.append({
                    "subheading":     None,
                    "body":           body,
                    "filename_pages": [filename_page],
                    "model_pages":    [model_page],
                    "year":           current_marker if no_year else current_year,
                })
                current_event = None
                continue

            # ── Continuation (no subheading) ──────────────────────
            if sub is None:
                if current_event is not None:
                    if body:
                        prev = current_event.get("body") or ""
                        current_event["body"] = f"{prev}\n{body}".strip()
                    fn_pages = current_event.setdefault("filename_pages", [])
                    if filename_page not in fn_pages:
                        fn_pages.append(filename_page)
                    md_pages = current_event.setdefault("model_pages", [])
                    if model_page not in md_pages:
                        md_pages.append(model_page)
                else:
                    # Edge case: corpus starts mid-event
                    current_event = {
                        "subheading":     None,
                        "body":           body,
                        "filename_pages": [filename_page],
                        "model_pages":    [model_page],
                        "year":           current_marker if no_year else current_year,
                    }
                continue

            # ── New event ─────────────────────────────────────────
            if current_event is not None:
                merged_events.append(current_event)

            current_event = {
                "subheading":     sub,
                "body":           body,
                "filename_pages": [filename_page],
                "model_pages":    [model_page],
                "year":           current_marker if no_year else current_year,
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
    parser.add_argument("--start-year", required=False, type=int, default=None,
                        help="First Hijri year covered by this work (e.g. 1166). "
                             "Each VEKĀYİ marker encountered increments this by 1. "
                             "Mutually exclusive with --no-year.")
    parser.add_argument("--no-year",    action="store_true",
                        help="Disable integer year tracking. The 'year' column will "
                             "contain the raw year-marker subheading text instead. "
                             "Events before the first marker are backfilled with that "
                             "first marker text. Mutually exclusive with --start-year.")
    parser.add_argument("--skip",       default=None,
                        help="Optional plain-text file of PAGE:EVENT_INDEX pairs to skip "
                             "(one per line, # for comments). Copy [skip id:] values "
                             "from the QC report. Events at those positions bypass "
                             "cases 2/3/4 restructuring.")
    parser.add_argument("--exclude-pages", default=None,
                        help="Pages to skip entirely, e.g. '374-385' or '374-385,400'. "
                             "Accepts individual numbers and ranges, comma-separated.")
    parser.add_argument("--work",       default=None,
                        help="Work identifier for the CSV 'work' column. "
                             "Defaults to the folder name of --raw if not specified.")
    parser.add_argument("--year-mode",  default="mid", choices=["mid", "from-marker"],
                        help="'mid' (default): corpus starts mid-year; first VEKĀYİ marker "
                             "increments to start_year+1. "
                             "'from-marker': corpus has intro material before the first marker; "
                             "first marker sets the year to start_year (no increment). "
                             "In both modes, pre-marker events carry start_year.")
    parser.add_argument("--year-pattern", default=None,
                        help="Optional regex to replace the default VEKĀYİ year marker "
                             "pattern. When provided, this regex fully replaces the "
                             "built-in pattern for all year marker detection. "
                             "Example: --year-pattern '12\\\\d{2}' to match 1200-1299.")
    args = parser.parse_args()

    # ── Override year pattern if requested ────────────────────────────────────
    if args.year_pattern:
        global VEKAYI_PATTERN
        try:
            VEKAYI_PATTERN = re.compile(args.year_pattern, re.IGNORECASE)
            print(f"Using custom year pattern: {args.year_pattern!r}", file=sys.stderr)
        except re.error as e:
            print(f"ERROR: Invalid --year-pattern regex: {e}", file=sys.stderr)
            sys.exit(1)

    if args.no_year and args.start_year is not None:
        parser.error("--no-year and --start-year are mutually exclusive.")
    if not args.no_year and args.start_year is None:
        parser.error("One of --start-year or --no-year is required.")

    # ── Load skip list ────────────────────────────────────────────────────────
    skip_lookup = {}  # {page_num (int): set of 1-based event indices (int)}
    if args.skip:
        skip_path = Path(args.skip)
        if not skip_path.exists():
            print(f"ERROR: --skip file not found: {skip_path}", file=sys.stderr)
            sys.exit(1)
        with open(skip_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                try:
                    page_s, idx_s = line.split(":")
                    skip_lookup.setdefault(int(page_s), set()).add(int(idx_s))
                except ValueError:
                    print(f"WARNING: Skipping malformed skip entry: {line!r}", file=sys.stderr)
        total_skips = sum(len(v) for v in skip_lookup.values())
        print(f"Loaded skip list: {total_skips} entr{'y' if total_skips == 1 else 'ies'} across {len(skip_lookup)} page(s)", file=sys.stderr)

    excluded_pages = parse_exclude_pages(args.exclude_pages)
    if excluded_pages:
        print(f"Excluding {len(excluded_pages)} page(s): "
              f"{sorted(excluded_pages)}", file=sys.stderr)

    raw_dir   = Path(args.raw)
    work_name = args.work or raw_dir.resolve().name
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
        if int(jf.stem.split("_")[1]) in excluded_pages:
            continue

        with open(jf, "r", encoding="utf-8") as f:
            wrapper = json.load(f)

        parsed, err = parse_raw_response(wrapper.get("raw_response"))
        if err:
            parse_errors.append({"file": jf.name, "error": err})
            continue

        filename_page_num = int(jf.stem.split("_")[1])
        skip_indices_for_page = skip_lookup.get(filename_page_num, set())
        events, fixed = fix_events(parsed.get("events", []), normal_median, skip_indices=skip_indices_for_page)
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
        "case6": "Year marker followed by subheading-null event (label assigned)",
        "case7": "Arabic/Persian-script-only subheading (demoted to body)",
        "case8": "Lowercase body start (mid-sentence continuation, demoted to body)",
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
    if args.no_year:
        print(f"\nMerging continuations (no-year mode)…", file=sys.stderr)
    else:
        print(f"\nMerging continuations (start year: {args.start_year}, mode: {args.year_mode})…", file=sys.stderr)
    merged_events = merge_continuations(
        clean_dir, args.start_year, args.year_mode, no_year=args.no_year,
        excluded_pages=excluded_pages
    )

    with_year    = sum(1 for e in merged_events if e.get("year"))
    without_year = sum(1 for e in merged_events if not e.get("year"))
    print(f"\n✅ Merged events: {len(merged_events)}")
    print(f"   With year:    {with_year}")
    if without_year:
        print(f"   ⚠️  Without year: {without_year}")

    # ── Phase 3: write CSV ────────────────────────────────────────
    fieldnames = ["work", "subheading", "body", "filename_pages", "model_pages", "year"]

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for i, ev in enumerate(merged_events, start=1):
            row = {
                "work":           work_name,
                "subheading":     ev.get("subheading") or "",
                "body":           ev.get("body") or "",
                "filename_pages": ",".join(map(str, ev.get("filename_pages", []))),
                "model_pages":    ",".join(str(p) for p in ev.get("model_pages", []) if p is not None),
                "year":           ev.get("year") or "",
            }
            writer.writerow(row)

    print(f"\n✅ Saved {len(merged_events)} events → {csv_path}")


if __name__ == "__main__":
    main()