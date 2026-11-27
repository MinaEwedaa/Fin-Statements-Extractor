# Fin-Statements-Extractor

Automated EGX financial statement collector, verifier, and Excel exporter.  
Enter one or more EGX stock tickers (e.g. `SWDY`, `MFPC`, `POUL`), Mubasher report URLs, or official Investor Relations URLs, and export a formatted, balance-sheet-verified `.xlsx` workbook covering `Q1–Q4` across `2018–2025`.

---

## Features

- **Mubasher Hybrid Engine (`mubasher_client.py`)**
  - Pulls **Consolidated Financial Statements (IFRS)** (`Q`, `C`, and `A` views, `amountScaleEnum=ONE`) and resolves company metadata (`Company Name`, `Sector`, `Currency`).
  - Computes **Short-Term Debt (`STD`) = `Total Current Liabilities`** and **Long-Term Debt (`LTD`) = `Total Non-Current Liabilities`**.
  - Preserves **3M standalone** figures for `Q1–Q3` and **12M FY cumulative** figures for `Q4` (with `Q1+Q2+Q3+Q4_3M` synthesis for June-fiscal-year companies such as `MHOT`).
  - Automatically flags `Q`-vs-`C` discrepancies and missing quarters for surgical consolidated PDF verification, and skips standalone-only (`المستقلة` / `Non-consolidated`) filings.

- **Bilingual Official PDF Crawler & OCR (`discover.py`, `pdf_extractor.py`, `parse_fs.py`)**
  - Discovers consolidated filings on Mubasher / official IR portals (`ir.feedgfm.com`, company IR pages).
  - Handles digital English/Arabic PDFs plus scanned Arabic financial statements using Windows built-in `ar-SA` WinRT OCR with adaptive high-DPI numeric-column cropping.
  - Recovers missing comparative `Q1–Q3` income statement figures from next-year filings (`comp_is`) and validates Balance Sheet (`Total Assets = Total Liabilities + Total Equity`) and scale matching (`Expected TA / TL`).

- **Single & Multi-Company Excel Export (`pipeline.py`, `build_xlsx.py`, `app.py`)**
  - Accepts single tickers/URLs or multi-line / comma-separated lists and stacks all companies onto one styled Excel worksheet (`Member`, `Company Name`, `Sector`, `Year`, `Quarter`, `Period`, `FX Exposure`, `STD`, `LTD`, `Total Assets`, `Total Liabilities`, `Total Equity`, `Net Income`, `EBIT`, `Net Sales`, `Notes`).
  - Asynchronous `/api/process` + `/api/status/<job_id>` + `/api/download/<job_id>` Flask endpoints avoid HTTP proxy timeouts on large multi-company batches.

---

## Project Structure

```text
fin-statement-exporter/
├── app.py                     # Flask web server & async export API (port 8000)
├── start.py                   # Launcher: frees port 8000, starts Flask, opens browser
├── start.bat                  # Windows launcher for local use
├── start_with_share_link.bat  # Windows launcher: Flask (port 8000) + ngrok tunnel
├── pipeline.py                # Single & multi-company orchestration + surgical PDF flow
├── mubasher_client.py         # Mubasher Tadawuly API client & Q/C/A extraction
├── discover.py                # Official IR & Mubasher PDF filing discovery
├── pdf_extractor.py           # PyMuPDF text extraction + EN/AR OCR fallback
├── parse_fs.py                # Bilingual BS/IS parser & accounting validation
├── build_xlsx.py              # Formatted openpyxl Excel workbook generator
├── templates/
│   └── index.html             # Web UI with live progress & minute-level ETA
├── requirements.txt           # Python dependencies
└── README.md
```

---

## Setup & Running Locally

1. **Install Python dependencies** (Python 3.11+ recommended):
   ```bash
   pip install -r requirements.txt
   ```
   *(For scanned Arabic PDF OCR on Windows, ensure the Windows `ar-SA` OCR language pack is installed in Windows Settings → Time & Language → Language & region → Arabic.)*

2. **Start locally (port `8000`)**:
   - Double-click **`start.bat`**, or run:
     ```bash
     python start.py
     ```
   - Open **[http://127.0.0.1:8000](http://127.0.0.1:8000)** in your browser.

---

## Public Hosting with ngrok

To expose your local backend (`port 8000`) via your configured ngrok domain:

- Double-click **`start_with_share_link.bat`**, or run:
  ```bash
  python app.py
  ngrok http 8000 --url https://criteria-kindness-unfasten.ngrok-free.dev
  ```

---

## Processing Time Guide

- **Clean structured tickers (e.g. `MFPC`, `POUL`, `MOIL`)**: typically **~1 minute per stock**.
- **Stocks requiring scanned PDF OCR verification (e.g. `SWDY`, `MPRC`, `MHOT`)**: typically **~2–5 minutes** depending on how many PDF pages need Arabic/English OCR.
- **Large multi-company batches (e.g. 8 companies, 2018–2025)**: allow **~5–15 minutes** on first run (extracted PDF text is cached locally during the session).
