#!/usr/bin/env python3
"""
PDF Page Range Extractor

This script extracts a specified page range from a PDF file and saves it as a new PDF.
It handles the conversion between 1-based page numbering (used in PDF readers like Adobe)
and 0-based indexing (used by pypdf).

Usage:
    python pdf_page_extractor.py <input_pdf> <start_page> <end_page> <output_pdf>

Example:
    python pdf_page_extractor.py input.pdf 154 540 output.pdf
"""

import argparse
import sys
from pathlib import Path
from pypdf import PdfReader, PdfWriter


def extract_page_range(input_pdf_path, start_page, end_page, output_pdf_path):
    """
    Extract a page range from a PDF and save to a new file.
    
    Args:
        input_pdf_path (str): Path to the input PDF file
        start_page (int): Starting page number (1-based, as shown in PDF readers)
        end_page (int): Ending page number (1-based, inclusive)
        output_pdf_path (str): Path where the output PDF will be saved
    
    Returns:
        bool: True if successful, False otherwise
    """
    try:
        # Validate input file exists
        if not Path(input_pdf_path).exists():
            print(f"Error: Input file '{input_pdf_path}' does not exist.")
            return False
        
        # Load the PDF
        print(f"Loading PDF: {input_pdf_path}")
        reader = PdfReader(input_pdf_path)
        total_pages = len(reader.pages)
        print(f"Total pages in PDF: {total_pages}")
        
        # Validate page range
        if start_page < 1 or end_page < 1:
            print("Error: Page numbers must be greater than 0.")
            return False
        
        if start_page > total_pages or end_page > total_pages:
            print(f"Error: Page range exceeds total pages ({total_pages}).")
            return False
        
        if start_page > end_page:
            print("Error: Start page must be less than or equal to end page.")
            return False
        
        # Convert to 0-based indexing for pypdf
        start_index = start_page - 1
        end_index = end_page - 1
        
        print(f"Extracting pages {start_page} to {end_page} ({end_page - start_page + 1} pages)...")
        
        # Create a new PDF with the specified pages
        writer = PdfWriter()
        for page_num in range(start_index, end_index + 1):
            writer.add_page(reader.pages[page_num])
        
        # Create output directory if it doesn't exist
        output_path = Path(output_pdf_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        
        # Save the new PDF
        with open(output_pdf_path, "wb") as output_file:
            writer.write(output_file)
        
        print(f"Successfully saved to: {output_pdf_path}")
        return True
        
    except Exception as e:
        print(f"Error: {str(e)}")
        return False


def main():
    parser = argparse.ArgumentParser(
        description="Extract a page range from a PDF file.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  Extract pages 154-540 from input.pdf:
    python pdf_page_extractor.py input.pdf 154 540 output.pdf
  
  Extract a single page:
    python pdf_page_extractor.py input.pdf 10 10 page_10.pdf
        """
    )
    
    parser.add_argument(
        "input_pdf",
        help="Path to the input PDF file"
    )
    parser.add_argument(
        "start_page",
        type=int,
        help="Starting page number (1-based, as shown in PDF readers)"
    )
    parser.add_argument(
        "end_page",
        type=int,
        help="Ending page number (1-based, inclusive)"
    )
    parser.add_argument(
        "output_pdf",
        help="Path for the output PDF file"
    )
    
    args = parser.parse_args()
    
    # Extract the pages
    success = extract_page_range(
        args.input_pdf,
        args.start_page,
        args.end_page,
        args.output_pdf
    )
    
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()