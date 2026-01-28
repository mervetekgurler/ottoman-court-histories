# Overview

This folder contains the code and data to demonstrate text extraction from the transliteration of Ahmed Vasıf Efendi's history of the years 1789-1794 by edited and published by Yavuz Bülbül in 2025.

## Contents

* PDF of the transliteration
  * This PDF is publicly available from the Turkish Theses and Dissertations Database maintained by YÖK.
  * I removed the introductory materials as well as the bibliography at the end to only work with the transliteration
* Steps
  * Split PDF into pages
  * Develop a JSON schema for text extraction, paying attention to the subheadings and page numbers
  * Create a one-shot example
  * Prompt Gemini
  * Save the JSON as is
  * Extract JSON to individual text files
  * Testing
    * OCR this with ABBYY FineReader
    * Use the manual HTML splitting for segmentation
    * Compare the results (number of segments, ?)
