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

def split_page_in_half(page):
    if page.cropbox:
        media_box = page.cropbox # this is for scanned PDFs that have a cropbox set to the actual content area, which is common for book scans
    else:
        media_box = page.mediabox # fallback to mediabox if cropbox is not set, which is more common for regular PDFs. This should still work for scanned PDFs that don't have a cropbox, but may include extra whitespace around the content.
    x0, y0, x1, y1 = map(float, [media_box.left, media_box.bottom, media_box.right, media_box.top])
    width = x1 - x0
    height = y1 - y0
    # Always split along the longer side (for double-page scans)
    if width >= height:
        # Split vertically (left/right)
        mid_x = (x0 + x1) / 2.0
        left_box = RectangleObject([x0, y0, mid_x, y1])
        right_box = RectangleObject([mid_x, y0, x1, y1])
        left_page = copy.copy(page)
        left_page.mediabox = left_box
        left_page.cropbox = left_box
        right_page = copy.copy(page)
        right_page.mediabox = right_box
        right_page.cropbox = right_box
    else:
        # Split horizontally (top/bottom) (should not happen for book scans, but just in case)
        mid_y = (y0 + y1) / 2.0
        left_box = RectangleObject([x0, mid_y, x1, y1])
        right_box = RectangleObject([x0, y0, x1, mid_y])
        left_page = copy.copy(page)
        left_page.mediabox = left_box
        left_page.cropbox = left_box
        right_page = copy.copy(page)
        right_page.mediabox = right_box
        right_page.cropbox = right_box
    return left_page, right_page

def parse_args():
    parser = argparse.ArgumentParser(description="Split double-page scanned PDF into single pages.")
    parser.add_argument("input", help="Path to input PDF")
    parser.add_argument("-o", "--output", help="Path to output PDF (default: replace input in place)")
    parser.add_argument("-p", "--pages", type=int, help="Number of pages to split (default: all pages)")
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
        # write to temp, then replace original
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