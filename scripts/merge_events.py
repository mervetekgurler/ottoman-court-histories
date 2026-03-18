#!/usr/bin/env python3
"""
merge_events.py — Merge two adjacent event rows in a post-processed CSV.

Usage:
    python merge_events.py --csv events.csv --upper 195 --lower 196
    python merge_events.py --csv events.csv --upper 195 --lower 196 --out fixed.csv

Row numbers are 1-based (matching your spreadsheet row numbers, excluding the header).
The upper row absorbs the lower row:
  - subheading  : kept from upper row
  - body        : upper body + newline + lower subheading + blank line + lower body
  - filename_pages / model_pages : union of both, deduplicated, order preserved
  - year        : kept from upper row (must match — script warns if they differ)
  - work        : kept from upper row
The lower row is deleted.

If --out is omitted, the input CSV is overwritten.
"""

import csv
import sys
import argparse
from pathlib import Path


def merge_pages(a, b):
    """Merge two comma-separated page strings, preserving order, deduplicating."""
    seen = set()
    result = []
    for part in (a + "," + b).split(","):
        part = part.strip()
        if part and part not in seen:
            seen.add(part)
            result.append(part)
    return ",".join(result)


def main():
    parser = argparse.ArgumentParser(
        description="Merge two event rows in a post-processed CSV.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--csv",   required=True, help="Path to the events CSV file.")
    parser.add_argument("--upper", required=True, type=int,
                        help="1-based row number of the upper event (will be kept).")
    parser.add_argument("--lower", required=True, type=int,
                        help="1-based row number of the lower event (will be absorbed).")
    parser.add_argument("--out",   default=None,
                        help="Output path. Defaults to overwriting the input file.")
    args = parser.parse_args()

    csv_path = Path(args.csv)
    out_path = Path(args.out) if args.out else csv_path

    if not csv_path.exists():
        print(f"ERROR: File not found: {csv_path}", file=sys.stderr)
        sys.exit(1)

    if args.upper >= args.lower:
        print(f"ERROR: --upper ({args.upper}) must be less than --lower ({args.lower})",
              file=sys.stderr)
        sys.exit(1)

    # ── Read CSV ──────────────────────────────────────────────────────────────
    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        rows = list(reader)

    total = len(rows)
    upper_idx = args.upper  # whatever you see in data wrangler
    lower_idx = args.lower

    if upper_idx < 0 or upper_idx >= total:
        print(f"ERROR: --upper row {args.upper} out of range (CSV has {total} data rows)",
              file=sys.stderr)
        sys.exit(1)
    if lower_idx < 0 or lower_idx >= total:
        print(f"ERROR: --lower row {args.lower} out of range (CSV has {total} data rows)",
              file=sys.stderr)
        sys.exit(1)

    upper = rows[upper_idx]
    lower = rows[lower_idx]

    # ── Warn if years differ ──────────────────────────────────────────────────
    if upper.get("year") != lower.get("year"):
        print(f"WARNING: year mismatch — upper={upper.get('year')!r}, "
              f"lower={lower.get('year')!r}. Using upper row's year.", file=sys.stderr)

    # ── Build merged body ─────────────────────────────────────────────────────
    upper_body   = upper.get("body", "").strip()
    lower_sub    = lower.get("subheading", "").strip()
    lower_body   = lower.get("body", "").strip()

    parts = [upper_body]
    if lower_sub:
        parts.append(lower_sub)
    if lower_body:
        parts.append(lower_body)
    merged_body = "\n\n".join(p for p in parts if p)

    # ── Merge page columns ────────────────────────────────────────────────────
    merged_filename_pages = merge_pages(
        upper.get("filename_pages", ""), lower.get("filename_pages", "")
    )
    merged_model_pages = merge_pages(
        upper.get("model_pages", ""), lower.get("model_pages", "")
    )

    # ── Apply to upper row ────────────────────────────────────────────────────
    rows[upper_idx] = dict(upper)
    rows[upper_idx]["body"]            = merged_body
    rows[upper_idx]["filename_pages"]  = merged_filename_pages
    rows[upper_idx]["model_pages"]     = merged_model_pages

    # ── Delete lower row ──────────────────────────────────────────────────────
    del rows[lower_idx]

    # ── Write output ──────────────────────────────────────────────────────────
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"✅ Merged row {args.lower} into row {args.upper}.")
    print(f"   CSV now has {len(rows)} rows → {out_path}")


if __name__ == "__main__":
    main()
