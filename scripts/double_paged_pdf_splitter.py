#!/usr/bin/env python3
"""
Double-Paged PDF Splitter

This script splits double-page scanned PDFs into single pages using pypdf
It takes an input PDF, splits each page in half, and saves the result in place (default)
or to a new file if the output path is specified.
It can also split a specified number of pages, starting from the first page, instead of the entire PDF.

Please note that this code relies on finding the midpoint of the page width to split pages.
If the pages are not uniformly double-paged or have varying sizes, the results may not be as expected.
Also, the left page is assumed to be the first half of the split, and the right page the second half.

Usage:
    python double_paged_pdf_splitter.py <input_pdf> -o <output_pdf> -p <num_pages>

Example:
    python double_paged_pdf_splitter.py input.pdf -o output.pdf -p 10
"""

import argparse
import copy
import os
import tempfile
from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject

def _reading_order_key(page):
    """
    Return a key that orders pages in natural reading order.

    The centre point of the mediabox is transformed according to the page’s
    `/Rotate` entry.  PDF rotation values are *clockwise*, so the point
    must be rotated clockwise by the given amount; the returned tuple is
    ``(visual‑x, –visual‑y)`` so that smaller x (left‑most) comes first and,
    on a tie, larger y (top‑most) comes first.
    """
    m = page.mediabox
    x_c = (float(m.left) + float(m.right)) / 2.0
    y_c = (float(m.bottom) + float(m.top)) / 2.0

    rot = (int(page.get("/Rotate") or 0) % 360)
    # rotate the centre point clockwise
    if rot == 90:
        rx, ry = y_c, -x_c
    elif rot == 180:
        rx, ry = -x_c, -y_c
    elif rot == 270:
        rx, ry = -y_c, x_c
    else:                        # rot == 0
        rx, ry = x_c, y_c

    return (rx, -ry)


def split_page_in_half(page):
    """
    Split a single page object in two and return the two halves in reading order.

    The returned pair is guaranteed to be (left‑half, right‑half) for a vertical
    split, or (top‑half, bottom‑half) for a horizontal split.  Rotation and
    reversed cropboxes are handled correctly.
    """
    # choose the “active” box – cropbox if it exists, mediabox otherwise
    media_box = page.cropbox or page.mediabox

    # normalise coordinates so that left<right and bottom<top
    x0, x1 = sorted([float(media_box.left), float(media_box.right)])
    y0, y1 = sorted([float(media_box.bottom), float(media_box.top)])
    width = x1 - x0
    height = y1 - y0

    # two independent copies
    p1 = copy.deepcopy(page)
    p2 = copy.deepcopy(page)

    if width >= height:
        # vertical split in PDF coordinates
        mid_x = (x0 + x1) / 2.0
        box1 = RectangleObject([x0, y0, mid_x, y1])
        box2 = RectangleObject([mid_x, y0, x1, y1])
    else:
        # horizontal split – top half first
        mid_y = (y0 + y1) / 2.0
        box1 = RectangleObject([x0, mid_y, x1, y1])
        box2 = RectangleObject([x0, y0, x1, mid_y])

    p1.mediabox = p1.cropbox = box1
    p2.mediabox = p2.cropbox = box2

    # sort by visual reading order (accounts for rotation)
    pages = sorted((p1, p2), key=_reading_order_key)
    return pages[0], pages[1]


def parse_args():
    parser = argparse.ArgumentParser(
        description="Split double-page scanned PDF into single pages.")
    parser.add_argument("input", help="Path to input PDF")
    parser.add_argument("-o", "--output",
                        help="Path to output PDF (default: replace input in place)")
    parser.add_argument("-p", "--pages", type=int,
                        help="Number of pages to split (default: all pages)")
    return parser.parse_args()

def main():
    args = parse_args()

    input_pdf = args.input
    output_pdf = args.output or input_pdf

    reader = PdfReader(input_pdf)
    writer = PdfWriter()

    total_pages = len(reader.pages)
    max_pages = min(args.pages, total_pages) if args.pages else total_pages

    for i in range(max_pages):
        page = reader.pages[i]
        left_page, right_page = split_page_in_half(page)
        writer.add_page(left_page)
        writer.add_page(right_page)

    if output_pdf == input_pdf:
        fd, tmp_path = tempfile.mkstemp(suffix=".pdf")
        os.close(fd)
        with open(tmp_path, "wb") as f:
            writer.write(f)
        os.replace(tmp_path, input_pdf)
        print(f"Replaced input PDF in place: {input_pdf}")
    else:
        with open(output_pdf, "wb") as f:
            writer.write(f)
        print(f"Saved split PDF to: {output_pdf}")

if __name__ == "__main__":
    main()