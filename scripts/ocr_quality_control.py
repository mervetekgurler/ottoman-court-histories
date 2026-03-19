#!/usr/bin/env python3
"""
OCR Quality Control Script
===========================
Runs completeness and quality checks on LLM-based OCR output JSONs.

Usage:
    python ocr_quality_control.py --pdf path/to/doc.pdf --json path/to/output_dir/
    python ocr_quality_control.py --pdf path/to/doc.pdf --json path/to/output_dir/ --expected-years 6
    python ocr_quality_control.py --pdf path/to/doc.pdf --json path/to/output_dir/ --output report.txt
    python ocr_quality_control.py --pdf path/to/doc.pdf --json path/to/output_dir/ --expected-years 6 --year-pattern "12\\d{2}"
"""

import os
import re
import sys
import json
import argparse
from pathlib import Path
from statistics import mean, median
from pypdf import PdfReader


# ─── Patterns ─────────────────────────────────────────────────────────────────

# Default year marker pattern. Can be replaced at runtime via --year-pattern.
YEAR_PATTERN = re.compile(r"V[EAÂĀ][KĶ][AÂĀ]Y[İI]", re.IGNORECASE)
SENE_PATTERN = re.compile(r" sene", re.IGNORECASE)

SUSPECT_PATTERNS = [
    (re.compile(r"\bm[aâ]dde\s*[:.،]?\s*$",      re.IGNORECASE), "contains 'madde' in terminal position"),
    (re.compile(r"n[aâ]zm",       re.IGNORECASE), "contains 'nazm'"),
    (re.compile(r"n[aâ]z[iıî]m",  re.IGNORECASE), "contains 'nazım'"),
    (re.compile(r"m[iîı]sra",     re.IGNORECASE), "contains 'mısra'"),
    (re.compile(r"[sş][iîı]['\u2018\u2019]?[iy]?[iîı]r", re.IGNORECASE), "contains 'şiir'"),
    (re.compile(r"b[eé]yt", re.IGNORECASE), "contains 'beyt'"),
    (re.compile(r":$"),                             "ends with ':'"),
    (re.compile(r"\.$"),                            "ends with '.'"),
    (re.compile(r",$"),                             "ends with ','"),
    (re.compile(r";$"),                             "ends with ';'"),
]

# Manuscript page marker patterns.
# Each entry is a compiled regex that matches one style of in-text page marker.
# Add new patterns here as you encounter them in other works.
#   [125b], [3a]          → bracket + number + recto/verso letter
#   [M1 323], [M2 2]      → bracket + volume prefix + space + number
#   (14b), (3a)           → parenthesis + number + recto/verso letter
MS_PAGE_PATTERNS = [
    re.compile(r"\[\d{1,4}[ab]\]"),           # [125b], [3a]
    re.compile(r"\[M\d+\s+\d+\]"),            # [M1 323], [M2 2]
    re.compile(r"\[Ü\d+\s+\d+[ab]\]"),        # [Ü2 3b], [Ü1  3a  –  Ü2  3a], [Ü4  120a]
    re.compile(r"\(\d{1,4}[ab]\)"),           # (14b), (3a)
]


# Matches body that starts with a lowercase letter, optionally preceded by
# one or two leading punctuation/diacritic chars (e.g. ʻ, ', ")
# Arabic/Persian script subheading detector — mirrors post_process.py logic.
ARABIC_SCRIPT_ONLY_PATTERN = re.compile(
    r'^[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF\s\W]+$'
)

LOWERCASE_BODY_PATTERN = re.compile(r"^[\'\'\"\ʻ\u02BB\u02BC]?\s*[a-zğüşıöçâîûêäëöü]")

# Arabic/Ottoman definite article prefix — bodies starting with these are not
# genuine lowercase starts (el-Yevm, el-Hâletü, etc.).
# expanded to include ez- and be- like ez-Kadim or be-Hikmet
EL_PREFIX_PATTERN = re.compile(r"^(e[lz]|be)[-\u2010\u2011]", re.IGNORECASE)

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


def diagnose_parse_error(raw):
    """Inspect a raw_response string that failed JSON parsing and return
    a (cause, fix) tuple describing the problem and how to fix it.
    """
    if raw is None:
        return "raw_response is None", "Re-run OCR for this page."

    cleaned = raw.strip()

    # Check for fence issues
    has_open_fence  = cleaned.startswith("```")

    # Check for fence glued to last } without newline: }``` — check this first
    # because it also has no proper closing fence on its own line.
    # Match only when } or ] appears at end of a line immediately before ```
    if has_open_fence and re.search(r'[}\]][ \t]*```', cleaned):
        return (
            "Closing ``` fence is on the same line as the last JSON character (missing newline).",
            r"Insert a newline before the closing ```: change }``` to }\n```"
        )

    has_close_fence = any(line.strip().startswith("```") for line in cleaned.splitlines()[1:])

    if has_open_fence and not has_close_fence:
        return (
            "Opening ``` fence present but no closing fence found.",
            "Add a newline + ``` at the end of raw_response."
        )

    # Try stripping fences and parsing to get a JSON-level error
    if has_open_fence:
        lines = cleaned.splitlines()
        lines = lines[1:]  # remove opening fence
        lines = [l for l in lines if not l.strip().startswith("```")]  # remove closing
        inner = "\n".join(lines).strip()
    else:
        inner = cleaned

    try:
        json.loads(inner)
        return (
            "Unknown parse error (JSON is valid after fence stripping — check fence format).",
            "Inspect the raw_response manually."
        )
    except json.JSONDecodeError as e:
        # Escape all control characters for display so they are visible
        def escape_ctrl(s):
            return ''.join(
                f'\\x{ord(c):02x}' if (ord(c) < 0x20 or ord(c) == 0x7f) else c
                for c in s
            )

        snippet_raw = inner[max(0, e.pos - 60):e.pos + 40]
        snippet = escape_ctrl(snippet_raw)

        if "Invalid control character" in e.msg and e.pos < len(inner):
            char = inner[e.pos]
            char_hex = f'\\x{ord(char):02x}'
            # Find how far back into an open string we are (to name it)
            before = inner[max(0, e.pos - 200):e.pos]
            # Count unmatched quotes to determine if we are inside a string
            in_string = before.count('"') % 2 == 1
            location = "inside a JSON string value" if in_string else "in JSON structure"
            cause = (
                f"Unescaped control character {char_hex} (decimal {ord(char)}) "
                f"at position {e.pos}, {location}. "
                f"Near: ...{snippet}..."
            )
            names = {0x0a: "newline (LF)", 0x0d: "carriage return (CR)",
                     0x09: "tab", 0x00: "null byte"}
            char_name = names.get(ord(char), f"control char {char_hex}")

            # Check for over-escaped closing quote: if the two chars just before
            # the control character are backslash + quote (\"), the string was
            # never closed.  \" is an escaped quote (literal ") inside the string,
            # not a string terminator.  In the outer JSON file this shows up as
            # \\\" (three chars) — one backslash too many.
            two_before = inner[e.pos - 2:e.pos] if e.pos >= 2 else ""
            if two_before == '\\"':
                fix = (
                    'Too many backslashes before the closing quote: `\\"` is an '
                    'escaped quote (keeps the string open) rather than a string '
                    'terminator, so the string is never closed before the newline. '
                    'In the outer JSON file, remove the extra backslash — '
                    'change `\\\\\\"` to `\\"` — so the string closes properly.'
                )
            else:
                fix = (
                    f"A literal {char_name} appears inside a JSON string — "
                    f"it must be escaped. Replace the literal character with its "
                    f"JSON escape sequence (e.g. a real newline → \\n, "
                    f"a real tab → \\t, a CR → \\r)."
                )
        else:
            cause = f"JSON parse error at position {e.pos}: {e.msg}. Near: ...{snippet}..."
            fix = "Fix the malformed JSON — check for unescaped quotes, trailing commas, or truncated output."

        return cause, fix


def load_json_files(json_dir):
    """Return sorted list of page_*.json files in json_dir."""
    return sorted(Path(json_dir).glob("page_*.json"))


def describe(vals):
    if not vals:
        return {}
    return {
        "count":  len(vals),
        "mean":   round(mean(vals), 1),
        "median": round(median(vals), 1),
        "min":    min(vals),
        "max":    max(vals),
    }

def is_uppercase_title(s):
    """Return True if the string is predominantly uppercase (≥ 80% of its letters are uppercase)."""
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

def iqr_bounds(nums):
    if len(nums) < 4:
        return None
    s = sorted(nums)
    mid = len(s) // 2
    q1 = median(s[:mid])
    q3 = median(s[mid:] if len(s) % 2 == 0 else s[mid + 1:])
    iqr = q3 - q1
    return (q1 - 1.5 * iqr, q3 + 1.5 * iqr)

# ─── Check 1: Page coverage ───────────────────────────────────────────────────

def check_page_coverage(pdf_path, json_files):
    """Compare PDF page count against number of JSON files found."""
    results = {"pdf_pages": None, "json_count": len(json_files), "missing_pages": []}

    reader = PdfReader(pdf_path)
    results["pdf_pages"] = len(reader.pages)

    existing = set()
    for jf in json_files:
        m = re.search(r"page_(\d+)\.json", jf.name)
        if m:
            existing.add(int(m.group(1)))

    if existing:
        expected = set(range(min(existing), max(existing) + 1))
        results["missing_pages"] = sorted(expected - existing)

    return results


# ─── Check 1b: Page number mismatches ───────────────────────────────────────────

def check_page_number_mismatches(json_files):
    """Compare the page number embedded in each filename (page_N.json)
    against the page number the OCR model reported inside the JSON.
    Mismatches suggest the model lost track of which page it was processing.
    """
    mismatches = []
    for jf in json_files:
        filename_page = int(re.search(r'page_(\d+)', jf.name).group(1))
        with open(jf, 'r', encoding='utf-8') as f:
            wrapper = json.load(f)
        parsed, err = parse_raw_response(wrapper.get('raw_response'))
        if err:
            continue
        model_page = parsed.get('page')
        if model_page is not None and model_page != filename_page:
            mismatches.append({
                "file":          jf.name,
                "filename_page": filename_page,
                "model_page":    model_page,
            })
    return mismatches


# ─── Check 2: Null responses ──────────────────────────────────────────────────

def check_null_responses(json_files):
    """Find files where raw_response is null."""
    null_files = []
    for jf in json_files:
        txt = jf.read_text(encoding="utf-8")
        if '"raw_response": null' in txt or '"raw_response":null' in txt:
            data = json.loads(txt)
            null_files.append({"file": jf.name, "page": data.get("page", "unknown")})
    return null_files


# ─── Check 3: Schema validation ───────────────────────────────────────────────

def check_schema(json_files):
    """
    Validate JSON structure and event schema.
    Returns dicts for: not_json, missing_page, invalid_events_list, files_with_issues.
    """
    not_json, missing_page, invalid_events_list, files_with_issues = [], [], [], []

    for jf in json_files:
        with open(jf, "r", encoding="utf-8") as f:
            wrapper = json.load(f)

        raw = wrapper.get("raw_response")
        if raw is None:
            continue

        parsed, err = parse_raw_response(raw)
        if err:
            cause, fix = diagnose_parse_error(raw)
            not_json.append({"file": jf.name, "cause": cause, "fix": fix})
            continue

        if "page" not in parsed:
            missing_page.append(jf.name)

        events = parsed.get("events")
        if not isinstance(events, list):
            invalid_events_list.append(jf.name)
            continue

        for ev in events:
            if not isinstance(ev, dict) or "subheading" not in ev or "body" not in ev:
                files_with_issues.append(jf.name)
                break

    return {
        "not_json":            not_json,
        "missing_page":        missing_page,
        "invalid_events_list": invalid_events_list,
        "files_with_issues":   files_with_issues,
    }


# ─── Check 3b: Arabic/Persian-script-only subheadings ──────────────────────────

def check_arabic_script_subheadings(json_files):
    """Flag events whose subheading consists entirely of Arabic/Persian script.
    These are almost always inline Quranic or literary quotes that the model
    misidentified as section headings.
    """
    flagged = []
    for jf in json_files:
        with open(jf, 'r', encoding='utf-8') as f:
            wrapper = json.load(f)
        parsed, err = parse_raw_response(wrapper.get('raw_response'))
        if err:
            continue
        hits = []
        for idx, ev in enumerate(parsed.get('events', []), start=1):
            if not isinstance(ev, dict):
                continue
            sub = ev.get('subheading') or ''
            if is_arabic_script_only(sub):
                hits.append({'event_index': idx, 'subheading': sub})
        if hits:
            flagged.append({'file': jf.name, 'hits': hits})
    return flagged


# ─── Check 4: Consecutive null subheadings ───────────────────────────────────

def check_consecutive_nulls(json_files):
    """Flag files where two events in a row both have null subheadings."""
    flagged = []
    for jf in json_files:
        with open(jf, "r", encoding="utf-8") as f:
            wrapper = json.load(f)

        parsed, err = parse_raw_response(wrapper.get("raw_response"))
        if err:
            continue

        events = parsed.get("events", [])
        for i in range(len(events) - 1):
            curr, nxt = events[i], events[i + 1]
            if (isinstance(curr, dict) and isinstance(nxt, dict) and
                    curr.get("subheading") is None and nxt.get("subheading") is None):
                flagged.append({"file": jf.name, "event_pair": (i + 1, i + 2)})
    return flagged


# ─── Check 5a: Year markers (when --expected-years is given) ─────────────────

def check_year_markers(json_files, expected_count):
    """
    Find events matching the VEKĀYİ year pattern (subheading only, no body).
    Compares found count against expected_count.

    Year marker detection requires VEKAYI pattern AND either ≥80% uppercase letters
    or the substring " sene" (case-insensitive), to avoid false positives from
    subheadings that happen to contain the word "vekāyı" in a non-title context.
    Also reports VEKĀYİ-pattern events that mistakenly have body text.
    """
    found = []
    year_with_body = []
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
            if YEAR_PATTERN.search(sub) and (SENE_PATTERN.search(sub) or is_uppercase_title(sub)):
                if body_empty:
                    found.append({"file": jf.name, "page": parsed.get("page"), "subheading": sub})
                elif is_uppercase_title(sub) or SENE_PATTERN.search(sub):
                    year_with_body.append({
                        "file":       jf.name,
                        "page":       parsed.get("page"),
                        "subheading": sub,
                        "body_start": body[:120],
                    })

    return {"found": found, "expected": expected_count, "year_with_body": year_with_body}

# ─── Check 5b: Subheading-only events (when no --expected-years) ─────────────

def check_subheading_only_events(json_files):
    """
    Find ALL events where body is empty/null regardless of subheading content.
    Separates VEKĀYİ-matching ones from non-matching ones.
    """
    year_type, other_type, year_with_body = [], [], []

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
            if YEAR_PATTERN.search(sub) and (SENE_PATTERN.search(sub) or is_uppercase_title(sub)):
                if body_empty:
                    year_type.append({"file": jf.name, "page": parsed.get("page"), "subheading": sub})
                elif is_uppercase_title(sub) or SENE_PATTERN.search(sub):
                    year_with_body.append({
                        "file":       jf.name,
                        "page":       parsed.get("page"),
                        "subheading": sub,
                        "body_start": body[:120],
                    })
            elif body_empty:
                other_type.append({"file": jf.name, "page": parsed.get("page"), "subheading": sub})

    return {"year_like": year_type, "other": other_type, "year_with_body": year_with_body}

# ─── Check 6: Suspect subheadings ────────────────────────────────────────────

def check_suspect_subheadings(json_files):
    """
    Flag events whose subheadings match SUSPECT_PATTERNS
    (madde, nazm, nazım, mısra, or ending punctuation).
    """
    flagged = []
    for jf in json_files:
        with open(jf, "r", encoding="utf-8") as f:
            wrapper = json.load(f)

        parsed, err = parse_raw_response(wrapper.get("raw_response"))
        if err:
            continue

        hits = []
        for idx, ev in enumerate(parsed.get("events", []), start=1):
            if not isinstance(ev, dict):
                continue
            sub = ev.get("subheading")
            if not sub:
                continue
            reasons = [label for pat, label in SUSPECT_PATTERNS if pat.search(sub)]
            if reasons:
                hits.append({
                    "event_index": idx,
                    "subheading":  sub,
                    "reasons":     reasons,
                })

        if hits:
            flagged.append({"file": jf.name, "hits": hits})

    return flagged


# ─── Check 7: Lowercase body starts ──────────────────────────────────────────

def check_lowercase_body_starts(json_files):
    """
    Flag events who have subheadings but whose body text still begins with a lowercase letter.
    """
    flagged = []
    for jf in json_files:
        with open(jf, "r", encoding="utf-8") as f:
            wrapper = json.load(f)

        parsed, err = parse_raw_response(wrapper.get("raw_response"))
        if err:
            continue

        hits = []
        for idx, ev in enumerate(parsed.get("events", []), start=1):
            if not isinstance(ev, dict):
                continue
            body = ev.get("body")
            if not isinstance(body, str) or body in ("null", ""):
                continue
            if not ev.get("subheading"):
                continue
            if LOWERCASE_BODY_PATTERN.match(body) and not EL_PREFIX_PATTERN.match(body):
                hits.append({
                    "event_index": idx,
                    "subheading":  ev.get("subheading"),
                    "body_start":  body[:80],
                })

        if hits:
            flagged.append({"file": jf.name, "hits": hits})

    return flagged


# ─── Check 8: High event counts ──────────────────────────────────────────────

def check_high_event_counts(json_files, threshold=5):
    """Flag files with >= threshold events."""
    flagged = []
    for jf in json_files:
        with open(jf, "r", encoding="utf-8") as f:
            wrapper = json.load(f)

        parsed, err = parse_raw_response(wrapper.get("raw_response"))
        if err:
            continue

        events = parsed.get("events", [])
        if len(events) >= threshold:
            year_markings = [
                ev.get("subheading")
                for ev in events
                if isinstance(ev, dict) and ev.get("body") is None and ev.get("subheading")
            ]
            flagged.append({
                "file":          jf.name,
                "count":         len(events),
                "year_markings": year_markings,
            })
    return flagged


# ─── Check 9: Subheading distribution & long-subheading anomalies ────────────

def check_subheading_distributions(json_files):
    """
    Bucket subheadings into: year markers, null-body non-year (problem type 1),
    subheading longer than body (problem type 2), and normal.
    Returns buckets + stats on normal subheadings.
    """
    all_subs = []

    for jf in json_files:
        with open(jf, "r", encoding="utf-8") as f:
            wrapper = json.load(f)

        parsed, err = parse_raw_response(wrapper.get("raw_response"))
        if err:
            continue

        for idx, ev in enumerate(parsed.get("events", []), start=1):
            if not isinstance(ev, dict):
                continue
            sub = ev.get("subheading")
            if not sub:
                continue
            body = ev.get("body")
            body_empty = body is None or body in ("null", "")
            sub_len  = len(sub)
            body_len = len(body or "")
            is_year  = (bool(YEAR_PATTERN.search(sub))
                        and (SENE_PATTERN.search(sub) or is_uppercase_title(sub))
                        and body_empty)

            all_subs.append({
                "file":         jf.name,
                "event_index":  idx,
                "subheading":   sub,
                "sub_len":      sub_len,
                "body_len":     body_len,
                "body_empty":   body_empty,
                "is_year":      is_year,
            })

    year_markers    = [s for s in all_subs if s["is_year"]]
    null_body       = [s for s in all_subs if s["body_empty"] and not s["is_year"]]
    longer_than_body = [
        s for s in all_subs
        if not s["body_empty"] and not s["is_year"] and s["sub_len"] > s["body_len"]
    ]
    normal = [
        s for s in all_subs
        if not s["body_empty"] and not s["is_year"] and s["sub_len"] <= s["body_len"]
    ]

    normal_sub_lens = [s["sub_len"] for s in normal]
    normal_sub_stats = describe(normal_sub_lens)
    normal_body_stats = describe([s["body_len"] for s in normal])

    # Flag very long null-body subheadings (> 3× median normal sub length)
    med = median(normal_sub_lens) if normal_sub_lens else 0
    for s in null_body:
        s["very_long"] = s["sub_len"] > 3 * med if med else False
    for s in longer_than_body:
        s["very_long"] = s["sub_len"] > med if med else False

    return {
        "total":            len(all_subs),
        "year_markers":     year_markers,
        "null_body":        null_body,
        "longer_than_body": longer_than_body,
        "normal":           normal,
        "normal_sub_stats": normal_sub_stats,
        "normal_body_stats": normal_body_stats,
    }


# ─── Check 10: Token usage ────────────────────────────────────────────────────

def check_token_usage(json_files, pdf_page_count):
    """
    Analyze output token counts and flag statistical outliers.
    Offer some insight into why these outliers might be occurring.
    Given that each page is processed independently, we expect the token counts to be roughly similar across pages, so outliers may indicate OCR issues or unusual content.
    Or they might be 
        the first or last page of a volume or the entire source (short), 
        a page with poetry (less text due to layout), 
        a page with multiple manuscript pages (more text from the original source)
    """

    def has_poetry(parsed):
        markers = ["Beyt", "Mısra", "Kıt'a", "Kıtʿa", "Rubâ'î", "Rubâʿî", "Nazm"]
        for ev in (parsed or {}).get("events", []):
            if isinstance(ev, dict) and isinstance(ev.get("body"), str):
                if any(m in ev["body"] for m in markers):
                    return True
        return False

    def has_multi_ms_pages(parsed):
        pages = set()
        for ev in (parsed or {}).get("events", []):
            if isinstance(ev, dict) and isinstance(ev.get("body"), str):
                for pat in MS_PAGE_PATTERNS:
                    pages.update(pat.findall(ev["body"]))
        return len(pages) > 1

    CILD_PATTERN = re.compile(r"cil[dt]", re.IGNORECASE)

    def has_new_volume(parsed):
        """Return True if any subheading contains cild/cilt (volume transition marker)."""
        for ev in (parsed or {}).get("events", []):
            if isinstance(ev, dict):
                sub = ev.get("subheading") or ""
                if CILD_PATTERN.search(sub):
                    return True
        return False

    # Build page_num → Path index so we can look up the previous page
    page_file_index = {}
    for jf in json_files:
        m = re.search(r"page_(\d+)\.json", jf.name)
        if m:
            page_file_index[int(m.group(1))] = jf

    output_tokens, missing_usage = [], []

    for jf in json_files:
        with open(jf, "r", encoding="utf-8") as f:
            wrapper = json.load(f)

        usage = wrapper.get("usage")
        if not isinstance(usage, dict):
            missing_usage.append(jf.name)
            continue

        out_tok = usage.get("output_tokens")
        if out_tok is not None:
            output_tokens.append((jf.name, out_tok))

    out_values = [v for _, v in output_tokens]
    stats = describe(out_values)
    bounds = iqr_bounds(out_values)

    low_outliers, high_outliers = [], []
    if bounds:
        lo, hi = bounds
        for name, val in output_tokens:
            if val < lo or val > hi:
                page_m = re.search(r"page_(\d+)\.json", name)
                page_num = int(page_m.group(1)) if page_m else None

                with open(Path(jf.parent) / name if not Path(name).is_absolute()
                          else name, "r", encoding="utf-8") as f:
                    wrapper = json.load(f)
                parsed, _ = parse_raw_response(wrapper.get("raw_response"))

                flags = []
                if page_num == 1:               flags.append("FIRST PAGE")
                if page_num == pdf_page_count:  flags.append("LAST PAGE")
                if has_poetry(parsed):          flags.append("POETRY")
                if has_multi_ms_pages(parsed):  flags.append("MULTI-MS-PAGES")
                if has_new_volume(parsed):      flags.append("NEW VOLUME")
                # check if the *next* page is a volume transition (making this page END OF VOLUME)
                next_jf = page_file_index.get(page_num + 1) if page_num else None
                if next_jf:
                    with open(next_jf, "r", encoding="utf-8") as f:
                        next_wrapper = json.load(f)
                    next_parsed, _ = parse_raw_response(next_wrapper.get("raw_response"))
                    if has_new_volume(next_parsed):
                        flags.append("END OF VOLUME")

                entry = {"file": name, "tokens": val, "flags": flags}
                if val < lo:
                    low_outliers.append(entry)
                else:
                    high_outliers.append(entry)

    return {
        "stats":         stats,
        "low_outliers":  low_outliers,
        "high_outliers": high_outliers,
        "missing_usage": missing_usage,
    }


# ─── Report renderer ──────────────────────────────────────────────────────────

def render_report(args, json_files, results):
    lines = []
    w = lines.append
    SEP  = "=" * 65
    SEP2 = "─" * 65

    def page_num_key(item):
        m = re.search(r"page_(\d+)\.json", item["file"])
        return int(m.group(1)) if m else 0

    def skip_id(file, event_index):
        m = re.search(r"page_(\d+)\.json", file)
        page = m.group(1) if m else "?"
        return f"{page}:{event_index}"
    
    def fname_key(filename):
        m = re.search(r"page_(\d+)\.json", filename)
        return int(m.group(1)) if m else 0

    w(SEP)
    w("  OCR QUALITY CONTROL REPORT")
    w(SEP)
    w(f"  PDF : {args.pdf}")
    w(f"  JSON: {args.json_dir}")
    if args.expected_years is not None:
        w(f"  Expected year markers: {args.expected_years}")
    w("")

    # ── 1. Page coverage ──────────────────────────────────────────
    w("1. PAGE COVERAGE")
    w(SEP2)
    cov = results["coverage"]
    if cov["pdf_pages"] is None:
        w("  ⚠️  Could not read PDF (pypdf not installed). Skipping page count check.")
        w(f"  Found {cov['json_count']} JSON files.")
    else:
        n_pdf, n_json = cov["pdf_pages"], cov["json_count"]
        if n_pdf == n_json:
            w(f"  ✅  All {n_pdf} pages have a JSON file.")
        elif n_json > n_pdf:
            w(f"  ⚠️  More JSON files ({n_json}) than PDF pages ({n_pdf}).")
        else:
            missing = n_pdf - n_json
            w(f"  ❌  {missing} page(s) missing  (PDF: {n_pdf}, JSON files: {n_json})")
        if cov["missing_pages"]:
            w(f"      Missing page numbers: {cov['missing_pages']}")
    w("")

    # ── 2. Null responses ─────────────────────────────────────────
    w("2. NULL RESPONSES")
    w(SEP2)
    nulls = results["null_responses"]
    if not nulls:
        w(f"  ✅  All {len(json_files)} files have a non-null raw_response.")
    else:
        w(f"  ❌  {len(nulls)} file(s) with null raw_response:")
        for item in sorted(nulls, key=page_num_key):
            w(f"      - {item['file']}  (page {item['page']})")
    w("")

    # ── 3. Schema validation ──────────────────────────────────────
    w("3. SCHEMA VALIDATION")
    w(SEP2)
    sc = results["schema"]
    all_ok = not any(sc.values())
    if all_ok:
        w(f"  ✅  All files passed basic schema validation.")
    else:
        if sc["not_json"]:
            w(f"  ❌  Not valid JSON ({len(sc['not_json'])} file(s)):")
            for item in sorted(sc["not_json"], key=lambda x: fname_key(x["file"])):
                w(f"      - {item['file']}")
                w(f"          Cause: {item['cause']}")
                w(f"          Fix:   {item['fix']}")
        if sc["missing_page"]:
            w(f"  ❌  Missing 'page' field ({len(sc['missing_page'])} file(s)):")
            for f in sorted(sc["missing_page"], key=fname_key):
                w(f"      - {f}")
        if sc["invalid_events_list"]:
            w(f"  ❌  'events' is not a list ({len(sc['invalid_events_list'])} file(s)):")
            for f in sorted(sc["invalid_events_list"], key=fname_key):
                w(f"      - {f}")
        if sc["files_with_issues"]:
            w(f"  ⚠️   Events missing 'subheading' or 'body' key ({len(sc['files_with_issues'])} file(s)):")
            for f in sorted(sc["files_with_issues"], key=fname_key):
                w(f"      - {f}")
    w("")

    # ── 3b. Page number mismatches ─────────────────────────────
    w("3b. PAGE NUMBER MISMATCHES  (filename vs model-reported)")
    w(SEP2)
    pm = results["page_mismatches"]
    if not pm:
        w("  \u2705  All model-reported page numbers match their filenames.")
    else:
        w(f"  \u26a0\ufe0f   {len(pm)} mismatch(es) found:")
        for m in sorted(pm, key=lambda x: x["filename_page"]):
            w(f"      {m['file']}  "
              f"filename={m['filename_page']} / model reported={m['model_page']}")
    w("")

    # ── 4. Consecutive null subheadings ──────────────────────────
    w("4. CONSECUTIVE NULL SUBHEADINGS")
    w(SEP2)
    cons = results["consecutive_nulls"]
    if not cons:
        w("  ✅  No files with two consecutive null subheadings.")
    else:
        w(f"  ⚠️   {len(cons)} instance(s) found:")
        for item in sorted(cons, key=page_num_key):
            w(f"      - {item['file']}  (events {item['event_pair'][0]} and {item['event_pair'][1]})")
    w("")

    # ── 5. Year markers ───────────────────────────────────────────
    w("5. YEAR MARKERS")
    w(SEP2)
    if args.expected_years is not None:
        ym = results["year_markers"]
        found, expected = ym["found"], ym["expected"]
        icon = "✅" if len(found) == expected else "❌"
        w(f"  {icon}  Found {len(found)} year marker(s), expected {expected}.")
        for m in sorted(found, key=lambda x: x["page"] if isinstance(x["page"], int) else 0):
            w(f"      page {str(m['page']).rjust(4)}: {m['subheading']!r}")
        if ym["year_with_body"]:
            w("")
            w(f"  ❌  {len(ym['year_with_body'])} year marker(s) mistakenly have body text:")
            for m in sorted(ym["year_with_body"], key=lambda x: x["page"] if isinstance(x["page"], int) else 0):
                w(f"      page {str(m['page']).rjust(4)}: {m['subheading']!r}")
                w(f"        body starts: {m['body_start']!r}")
        else:
            w("  ✅  No year markers with unexpected body text.")
    else:
        so = results["subheading_only"]
        w("  (No --expected-years given; listing all subheading-only events instead.)")
        w("")
        if so["year_like"]:
            w(f"  Possible year markers — VEKĀYİ pattern ({len(so['year_like'])}):")
            for m in sorted(so["year_like"], key=lambda x: x["page"] if isinstance(x["page"], int) else 0):
                w(f"      page {str(m['page']).rjust(4)}: {m['subheading']!r}")
        else:
            w("  No VEKĀYİ-pattern events found.")
        w("")
        if so["other"]:
            w(f"  Other subheading-only events ({len(so['other'])}):")
            for m in sorted(so["other"], key=lambda x: x["page"] if isinstance(x["page"], int) else 0):
                sub_preview = (m["subheading"][:80] + "…") if len(m["subheading"]) > 80 else m["subheading"]
                w(f"      page {str(m['page']).rjust(4)}: {sub_preview!r}")
        else:
            w("  No other subheading-only events found.")
        w("")
        if so["year_with_body"]:
            w(f"  ❌  {len(so['year_with_body'])} VEKĀYİ-pattern marker(s) mistakenly have body text:")
            for m in sorted(so["year_with_body"], key=lambda x: x["page"] if isinstance(x["page"], int) else 0):
                w(f"      page {str(m['page']).rjust(4)}: {m['subheading']!r}")
                w(f"        body starts: {m['body_start']!r}")
        else:
            w("  ✅  No VEKĀYİ-pattern markers with unexpected body text.")
    w("")

    # ── 6. Suspect subheadings ────────────────────────────────────
    w("6. SUSPECT SUBHEADINGS  (madde / nazm / mısra / trailing punctuation)")
    w(SEP2)
    susp = results["suspect_subheadings"]
    if not susp:
        w("  ✅  No suspect subheadings found.")
    else:
        total_hits = sum(len(r["hits"]) for r in susp)
        w(f"  ⚠️   {total_hits} hit(s) across {len(susp)} file(s):")
        for r in sorted(susp, key=page_num_key):
            w(f"      {r['file']}  ({len(r['hits'])} hit(s))")
            for h in r["hits"]:
                sub_preview = (h["subheading"][:80] + "…") if len(h["subheading"]) > 80 else h["subheading"]
                w(f"        Event {h['event_index']}  [skip id: {skip_id(r['file'], h['event_index'])}]: {sub_preview!r}")
                w(f"          Reason(s): {', '.join(h['reasons'])}")
    w("")

    # ── 6b. Arabic/Persian-script-only subheadings ─────────────
    w("6b. ARABIC/PERSIAN-SCRIPT SUBHEADINGS  (likely misidentified inline quotes)")
    w(SEP2)
    arab = results["arabic_script_subs"]
    if not arab:
        w("  \u2705  No Arabic/Persian-script-only subheadings found.")
    else:
        total_hits = sum(len(r['hits']) for r in arab)
        w(f"  \u26a0\ufe0f   {total_hits} hit(s) across {len(arab)} file(s):")
        for r in sorted(arab, key=page_num_key):
            w(f"      {r['file']}  ({len(r['hits'])} hit(s))")
            for h in r['hits']:
                preview = (h['subheading'][:80] + '\u2026') if len(h['subheading']) > 80 else h['subheading']
                w(f"        Event {h['event_index']}  [skip id: {skip_id(r['file'], h['event_index'])}]: {preview!r}")
    w("")

    # ── 7. Lowercase body starts ──────────────────────────────────
    w("7. LOWERCASE BODY STARTS")
    w(SEP2)
    lc = results["lowercase_body"]
    if not lc:
        w("  ✅  No events with a lowercase-starting body.")
    else:
        total_hits = sum(len(r["hits"]) for r in lc)
        w(f"  ⚠️   {total_hits} hit(s) across {len(lc)} file(s):")
        for r in sorted(lc, key=page_num_key):
            w(f"      {r['file']}  ({len(r['hits'])} hit(s))")
            for h in r["hits"]:
                sub_label = f"sub: {h['subheading']!r}" if h["subheading"] else "no subheading"
                w(f"        Event {h['event_index']}  [skip id: {skip_id(r['file'], h['event_index'])}]  ({sub_label})")
                w(f"          Body starts: {h['body_start']!r}")
    w("")

    # ── 8. High event counts ──────────────────────────────────────
    w("8. HIGH EVENT COUNTS  (≥ 5 events per page)")
    w(SEP2)
    hec = results["high_event_counts"]
    if not hec:
        w("  ✅  No pages with 5 or more events.")
    else:
        w(f"  ⚠️   {len(hec)} file(s):")
        for item in sorted(hec, key=page_num_key):
            if item["year_markings"]:
                w(f"      - {item['file']}  ({item['count']} events, incl. year marking(s): {item['year_markings']})")
            else:
                w(f"      - {item['file']}  ({item['count']} events)")
    w("")

    # ── 9. Subheading distributions ───────────────────────────────
    w("9. SUBHEADING DISTRIBUTION ANALYSIS")
    w(SEP2)
    dist = results["subheading_dist"]
    w(f"  Total non-null subheadings : {dist['total']}")
    w(f"  Year markers               : {len(dist['year_markers'])}")
    w(f"  Null-body non-year  ⚠️      : {len(dist['null_body'])}")
    w(f"  Subheading > body   ⚠️      : {len(dist['longer_than_body'])}")
    w(f"  Normal (sub ≤ body)        : {len(dist['normal'])}")
    w("")
    ns = dist["normal_sub_stats"]
    nb = dist["normal_body_stats"]
    if ns:
        w(f"  Normal subheading length — mean: {ns['mean']}, median: {ns['median']}, "
          f"min: {ns['min']}, max: {ns['max']}")
        w(f"  Normal body length       — mean: {nb['mean']}, median: {nb['median']}, "
          f"min: {nb['min']}, max: {nb['max']}")

    if dist["null_body"]:
        w("")
        w("  Problem type 1 — null body, non-year subheadings:")
        for s in sorted(dist["null_body"], key=page_num_key):
            flag = "  🔴 VERY LONG" if s.get("very_long") else ""
            preview = (s["subheading"][:80] + "…") if len(s["subheading"]) > 80 else s["subheading"]
            w(f"      {s['file']}  [skip id: {skip_id(s['file'], s['event_index'])}]  | sub_len: {s['sub_len']}{flag}")
            w(f"        {preview!r}")

    if dist["longer_than_body"]:
        w("")
        w("  Problem type 2 — subheading longer than body:")
        for s in sorted(dist["longer_than_body"], key=page_num_key):
            flag = "  🔴 VERY LONG" if s.get("very_long") else ""
            preview = (s["subheading"][:80] + "…") if len(s["subheading"]) > 80 else s["subheading"]
            w(f"      {s['file']}  [skip id: {skip_id(s['file'], s['event_index'])}]  | sub_len: {s['sub_len']} > body_len: {s['body_len']}{flag}")
            w(f"        {preview!r}")
    w("")

    # ── 10. Token usage ───────────────────────────────────────────
    w("10. OUTPUT TOKEN ANALYSIS")
    w(SEP2)
    tok = results["tokens"]
    st = tok["stats"]
    if st:
        w(f"  Output tokens — mean: {st['mean']}, median: {st['median']}, "
          f"min: {st['min']}, max: {st['max']}  (n={st['count']})")
    else:
        w("  No output token data found.")

    if tok["missing_usage"]:
        w(f"  ❌  Missing usage block in {len(tok['missing_usage'])} file(s):")
        for f in tok["missing_usage"]:
            w(f"      - {f}")

    if tok["high_outliers"]:
        w(f"\n  High outliers ({len(tok['high_outliers'])}):")
        for item in sorted(tok["high_outliers"], key=page_num_key):
            flag_str = f"  [{', '.join(item['flags'])}]" if item["flags"] else ""
            w(f"      - {item['file']}: {item['tokens']}{flag_str}")
    else:
        w("  ✅  No high token outliers.")

    if tok["low_outliers"]:
        w(f"\n  Low outliers ({len(tok['low_outliers'])}):")
        for item in sorted(tok["low_outliers"], key=page_num_key):
            flag_str = f"  [{', '.join(item['flags'])}]" if item["flags"] else ""
            w(f"      - {item['file']}: {item['tokens']}{flag_str}")
    else:
        w("  ✅  No low token outliers.")

    w("")
    w(SEP)
    # w("  END OF REPORT")
    # w(SEP)

     # ── 11. MUST-CHECK PAGES ──────────────────────────────────────
    # Cross-reference all checks and score each page by how many
    # distinct problem signals it carries. Pages with 2+ signals
    # are surfaced as priority manual review candidates.
    #
    # Signals and their weights:
    #   consecutive_nulls   — 1 pt per run of consecutive pairs
    #                         (a page with 5 consecutive pairs = 5 pts)
    #   high_event_count    — 1 pt base, +1 if ≥ 7 events
    #   dist_null_body      — 1 pt (body is null but not a year marker)
    #   dist_longer         — 1 pt (subheading longer than body)
    #   dist_very_long      — +1 extra if flagged VERY LONG
    #   consecutive_nulls   — 1 pt per run of consecutive pairs
    #                         (a page with 5 consecutive pairs = 5 pts)
    #   high_event_count    — 1 pt base, +1 if ≥ 7 events
    #   dist_null_body      — 1 pt (body is null but not a year marker)
    #   dist_longer         — 1 pt (subheading longer than body)
    #   dist_very_long      — +1 extra if flagged VERY LONG
    #   suspect_subheading  — 2 pts per file with any suspect subheading hit
    #   token_low_outlier   — 1 pt; +2 extra if page also has MULTI-MS-PAGES
    #   token_high_outlier  — 1 pt
    #   year_with_body      — 10 pts (requires manual intervention)
    #   schema_issue        — 10 pts (requires manual intervention)

    scores = {}   # page_N.json → {"score": int, "reasons": [str]}

    def add(fname, reason, pts=1):
        if fname not in scores:
            scores[fname] = {"score": 0, "reasons": []}
        scores[fname]["score"] += pts
        scores[fname]["reasons"].append(reason)

    # consecutive nulls — count how many pairs each file accumulates
    null_run_counts = {}
    for item in results["consecutive_nulls"]:
        null_run_counts[item["file"]] = null_run_counts.get(item["file"], 0) + 1
    for fname, n in null_run_counts.items():
        add(fname, f"{n} consecutive-null pair(s)", pts=n)

    # high event counts
    for item in results["high_event_counts"]:
        pts = 2 if item["count"] >= 7 else 1
        add(item["file"], f"{item['count']} events", pts=pts)

    # subheading distribution problems
    for s in results["subheading_dist"]["null_body"]:
        pts = 2 if s.get("very_long") else 1
        label = "null-body subheading (VERY LONG)" if s.get("very_long") else "null-body subheading"
        add(s["file"], label, pts=pts)

    for s in results["subheading_dist"]["longer_than_body"]:
        pts = 2 if s.get("very_long") else 1
        label = "subheading > body (VERY LONG)" if s.get("very_long") else "subheading > body"
        add(s["file"], label, pts=pts)

    # arabic script subheadings — 1 pt per event, strong signal
    for r in results["arabic_script_subs"]:
        add(r["file"], f"{len(r['hits'])} Arabic/Persian-script subheading(s)", pts=len(r["hits"]))

    # suspect subheadings — strong structural signal, 2 pts per file
    for r in results["suspect_subheadings"]:
        add(r["file"], f"{len(r['hits'])} suspect subheading(s)", pts=2)

    # token outliers — low outlier with MULTI-MS-PAGES is more concerning
    # (truncated page) than high outlier with MULTI-MS-PAGES (expected verbose)
    for item in results["tokens"]["low_outliers"]:
        pts = 3 if "MULTI-MS-PAGES" in item["flags"] else 1
        label = f"low token outlier ({item['tokens']})"
        if "MULTI-MS-PAGES" in item["flags"]:
            label += " + MULTI-MS-PAGES"
        add(item["file"], label, pts=pts)
    for item in results["tokens"]["high_outliers"]:
        add(item["file"], f"high token outlier ({item['tokens']})")

    # year markers with body text — requires manual intervention
    yw = (results.get("year_markers") or {}).get("year_with_body") or \
         (results.get("subheading_only") or {}).get("year_with_body") or []
    for item in yw:
        add(item["file"], "year marker has body text", pts=10)

    # schema issues — requires manual intervention
    # not_json entries are dicts {file, cause, fix}; others are plain filenames
    for item in results["schema"]["not_json"]:
        add(item["file"], f"schema: not valid JSON — {item['cause'][:60]}", pts=5)
    for key in ("missing_page", "invalid_events_list", "files_with_issues"):
        for fname in results["schema"][key]:
            add(fname, f"schema: {key.replace('_', ' ')}", pts=10)

    # Filter to pages with score >= 2 (more than one signal), sort by score desc
    must_check = sorted(
        [(f, d) for f, d in scores.items() if d["score"] >= 2],
        key=lambda x: (-x[1]["score"], fname_key(x[0]))
    )

    w("")
    w(SEP)
    w("  CONCLUSION: MUST-CHECK PAGES")
    w(SEP)
    if not must_check:
        w("  ✅  No pages with multiple compounding issues.")
    else:
        w(f"  {len(must_check)} page(s) flagged for priority manual review")
        w(f"  (scored by number and severity of compounding problems):")
        w("")
        for fname, d in must_check:
            w(f"  [{d['score']:2d} pts]  {fname}")
            for reason in d["reasons"]:
                w(f"            • {reason}")
    w("")
    w(SEP)
    w("  END OF REPORT")
    w(SEP)

    return "\n".join(lines)


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Run quality checks on LLM OCR output JSONs.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--pdf",            required=True,  help="Path to the original PDF file.")
    parser.add_argument("--json",           required=True,  dest="json_dir",
                        help="Directory containing page_*.json output files.")
    parser.add_argument("--expected-years", type=int, default=None,
                        help="Expected number of VEKĀYİ year markers. "
                             "If omitted, year-pattern check is skipped and all "
                             "subheading-only events are listed instead.")
    parser.add_argument("--year-pattern",  default=None,
                        help="Optional regex to replace the default VEKĀYİ year marker "
                             "pattern. When provided, this regex fully replaces the "
                             "built-in pattern for all year marker detection. "
                             "Example: --year-pattern '12\\\\d{2}' to match 1200-1299.")
    parser.add_argument("--output",         default=None,
                        help="Write report to this file instead of stdout.")
    args = parser.parse_args()

    # ── Override year pattern if requested ────────────────────────
    if args.year_pattern:
        global YEAR_PATTERN
        try:
            YEAR_PATTERN = re.compile(args.year_pattern, re.IGNORECASE)
            print(f"Using custom year pattern: {args.year_pattern!r}", file=sys.stderr)
        except re.error as e:
            print(f"ERROR: Invalid --year-pattern regex: {e}", file=sys.stderr)
            sys.exit(1)

    # ── Validate inputs ──────────────────────────────────────────
    pdf_path = Path(args.pdf)
    json_dir = Path(args.json_dir)

    if not pdf_path.exists():
        print(f"ERROR: PDF not found: {pdf_path}", file=sys.stderr)
        sys.exit(1)
    if not json_dir.exists():
        print(f"ERROR: JSON directory not found: {json_dir}", file=sys.stderr)
        sys.exit(1)

    json_files = load_json_files(json_dir)
    if not json_files:
        print(f"ERROR: No page_*.json files found in {json_dir}", file=sys.stderr)
        sys.exit(1)

    print(f"Running checks on {len(json_files)} JSON files…", file=sys.stderr)

    # ── Run all checks ───────────────────────────────────────────
    coverage    = check_page_coverage(pdf_path, json_files)
    pdf_pages   = coverage.get("pdf_pages") or len(json_files)

    results = {
        "coverage":            coverage,
        "page_mismatches":     check_page_number_mismatches(json_files),
        "null_responses":      check_null_responses(json_files),
        "schema":              check_schema(json_files),
        "arabic_script_subs":  check_arabic_script_subheadings(json_files),
        "consecutive_nulls":   check_consecutive_nulls(json_files),
        "suspect_subheadings": check_suspect_subheadings(json_files),
        "lowercase_body":      check_lowercase_body_starts(json_files),
        "high_event_counts":   check_high_event_counts(json_files),
        "subheading_dist":     check_subheading_distributions(json_files),
        "tokens":              check_token_usage(json_files, pdf_pages),
    }

    # Year check: one of two modes
    if args.expected_years is not None:
        results["year_markers"]     = check_year_markers(json_files, args.expected_years)
        results["subheading_only"]  = None
    else:
        results["year_markers"]     = None
        results["subheading_only"]  = check_subheading_only_events(json_files)

    # ── Render & output ──────────────────────────────────────────
    report = render_report(args, json_files, results)

    if args.output:
        Path(args.output).write_text(report, encoding="utf-8")
        print(f"Report written to {args.output}", file=sys.stderr)
    else:
        print(report)


if __name__ == "__main__":
    main()
