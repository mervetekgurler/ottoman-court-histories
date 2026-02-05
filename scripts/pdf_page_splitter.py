#!/usr/bin/env python3
"""
PDF Page Splitter

This script splits a PDF into individual pages, saving each page as a separate PDF file.
The files are saved in a folder named 'transliteration_pages'.
You can specify a directory to save the output folder. If not provided, it saves in the current working directory.
It allows specifying a starting page number for naming the output files. If not provided, it defaults to 1.

Usage:
    python pdf_page_splitter.py <input_pdf> [-s <starting_page_number>] -o /path/to/output_directory

Examples:
# Create transliteration_pages in current directory (default)
    python pdf_page_splitter.py document.pdf

# Create transliteration_pages in a specific directory
    python pdf_page_splitter.py document.pdf -o /path/to/output

# Combine with custom starting page number
    python pdf_page_splitter.py document.pdf -s 10 -o /path/to/output

# Or using long form arguments
    python pdf_page_splitter.py document.pdf --start 5 --output ~/Documents
"""
import os
import argparse
from pypdf import PdfReader, PdfWriter


def extract_pdf_pages(pdf_path, starting_page_num=1, output_dir="."):
    """
    Extract all pages from a PDF and save them as individual PDF files.
    
    Parameters:
    -----------
    pdf_path : str
        Path to the input PDF file
    starting_page_num : int, default=1
        The starting page number for naming the output files
    output_dir : str, default="."
        Directory where the transliteration_pages folder will be created
        
    Returns:
    --------
    str
        Path to the output folder containing the individual page PDFs
        
    Example:
    --------
    >>> extract_pdf_pages("document.pdf", starting_page_num=5)
    # This will create files: page_5.pdf, page_6.pdf, page_7.pdf, etc.
    """
    
    # Create the full path for the output folder
    output_folder = os.path.join(output_dir, "transliteration_pages")
    
    # Create output folder if it doesn't exist
    if not os.path.exists(output_folder):
        os.makedirs(output_folder)
    
    # Read the PDF
    reader = PdfReader(pdf_path)
    total_pages = len(reader.pages)
    
    print(f"Processing {total_pages} pages from '{pdf_path}'...")
    
    # Extract each page
    for page_index in range(total_pages):
        # Create a new PDF writer for each page
        writer = PdfWriter()
        
        # Add the current page to the writer
        writer.add_page(reader.pages[page_index])
        
        # Calculate the output page number
        output_page_num = starting_page_num + page_index
        
        # Create output filename
        output_filename = f"page_{output_page_num}.pdf"
        output_path = os.path.join(output_folder, output_filename)
        
        # Write the page to a new PDF file
        with open(output_path, 'wb') as output_file:
            writer.write(output_file)
            
    return output_folder


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Extract all pages from a PDF into individual PDF files"
    )
    parser.add_argument(
        "pdf_path",
        help="Path to the input PDF file"
    )
    parser.add_argument(
        "-s", "--start",
        type=int,
        default=1,
        dest="starting_page_num",
        help="Starting page number for naming output files (default: 1)"
    )
    parser.add_argument(
        "-o", "--output",
        type=str,
        default=".",
        dest="output_dir",
        help="Directory where the transliteration_pages folder will be created (default: current directory)"
    )
    
    args = parser.parse_args()
    
    # Run the extraction
    extract_pdf_pages(args.pdf_path, args.starting_page_num, args.output_dir)
