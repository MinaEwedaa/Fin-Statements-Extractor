import os
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from discover import discover_mubasher_candidates, find_consolidated_pdfs
from mubasher_client import (
    ensure_mubasher_reports,
    extract_mubasher_period_row,
    fetch_mubasher_structured,
    parse_mubasher_input,
    parse_mubasher_num,
    resolve_ir_url_to_ticker,
)
from parse_fs import extract_cur_debt_supplement_from_pdf_text, parse_period
from build_xlsx import build_excel_workbook
from pdf_extractor import extract_text_from_pdf_url


def slugify(s: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", str(s).lower()).strip("_")
    return s if s else "company"


def _infer_company_name(url: str, explicit_company: str | None = None) -> str:
    if explicit_company and explicit_company.strip():
        return explicit_company.strip()
    origin, sym = parse_mubasher_input(url)
    if sym:
        return sym
    parsed_url = urllib.parse.urlparse(url)
    host = parsed_url.netloc or parsed_url.path
    host = re.sub(r"^(?:ir\.|www\.)", "", host, flags=re.IGNORECASE)
    return host.split(".")[0].capitalize() if host else "Company"


def _extract_cached_pdf_text(
    pdf_url: str,
    cache_key: str,
    txt_dir: str,
    max_pages: int,
    progress_cb=None,
    label: str = "",
    stop_on_bs_terminal: bool = False,
    stop_on_bs_is: bool = False,
) -> str | None:
    os.makedirs(txt_dir, exist_ok=True)
    safe_key = re.sub(r"[^A-Za-z0-9_.\-]", "_", cache_key)
    txt_path = os.path.join(txt_dir, f"{safe_key}.txt")
    if os.path.exists(txt_path) and os.path.getsize(txt_path) > 200:
        with open(txt_path, "r", encoding="utf-8") as f:
            return f.read()
    try:
        raw_text = extract_text_from_pdf_url(
            pdf_url,
            max_pages=max_pages,
            progress_cb=progress_cb,
            label=label,
            stop_on_bs_terminal=stop_on_bs_terminal,
            stop_on_bs_is=stop_on_bs_is,
        )
        if raw_text and raw_text.strip():
            with open(txt_path, "w", encoding="utf-8") as f:
                f.write(raw_text)
        return raw_text
    except Exception as e:
        print(f"      [!] Failed extracting {label or cache_key}: {e}")
        return None


def _apply_comparative_is_fallbacks(parsed_by_period: dict[str, dict], years: list[int]) -> None:
    """
    If YYYY-Q{1,2,3} has missing IS or failed date check, fill its 3M standalone Income Statement
    from `(YYYY+1)-Q{1,2,3}` comparative column (e.g., MPRC 2018-Q2 recovered from 2019-Q2).
    """
    for yr in years:
        for q in ("Q1", "Q2", "Q3"):
            per = f"{yr}-{q}"
            next_per = f"{yr + 1}-{q}"
            row = parsed_by_period.get(per)
            next_row = parsed_by_period.get(next_per)
            if not row or not next_row or not next_row.get("comp_is"):
                continue

            if not row.get("date_ok") or row.get("net_sales") is None:
                had_bs = row.get("total_assets") is not None and row.get("date_ok")
                if not row.get("date_ok"):
                    row["std"] = None
                    row["ltd"] = None
                    row["total_assets"] = None
                    row["total_liabilities"] = None
                    row["total_equity"] = None
                comp = next_row["comp_is"]
                row["net_sales"] = comp["net_sales"]
                row["net_income"] = comp["net_income"]
                if comp.get("ebit") is not None:
                    row["ebit"] = comp["ebit"]
                row["ebit_formula"] = None
                bs_note = "BS preserved" if had_bs else "BS unavailable on source"
                row["notes"] = f"3M {per} IS from {next_per} comparative filing; {bs_note}"


def _run_pdf_pipeline_for_company(
    url: str,
    company: str,
    member: str,
    sector: str,
    years: list[int],
    max_pages: int = 22,
    progress_cb=None,
    preloaded_candidates: dict[str, list[str]] | None = None,
    currency: str = "EGP",
) -> list[dict]:
    """Full PDF discovery + extraction + bilingual parse path (used for IR portals & API-outage fallback)."""
    slug = slugify(company)
    base_dir = os.path.dirname(os.path.abspath(__file__))
    txt_dir = os.path.join(base_dir, "work", slug, "text")
    os.makedirs(txt_dir, exist_ok=True)

    if preloaded_candidates is not None:
        cand_links = preloaded_candidates
    else:
        origin, sym = parse_mubasher_input(url)
        if origin and sym:
            cand_links = discover_mubasher_candidates(url, years + [max(years) + 1])
        else:
            single_links = find_consolidated_pdfs(url, years=years)
            for yr in years:
                if f"{yr}-FY" in single_links and f"{yr}-Q4" not in single_links:
                    single_links[f"{yr}-Q4"] = single_links.pop(f"{yr}-FY")
            cand_links = {k: [v] for k, v in single_links.items()}

    # Include max(years)+1 Q1..Q3 only if prior year needs comparative recovery
    all_target_periods = [(y, q, f"{y}-{q}") for y in years for q in ("Q1", "Q2", "Q3", "Q4")]
    needed_extra = []
    next_yr = max(years) + 1
    for q in ("Q1", "Q2", "Q3"):
        per_prev = f"{max(years)}-{q}"
        per_next = f"{next_yr}-{q}"
        if per_prev not in cand_links and per_next in cand_links:
            needed_extra.append((next_yr, q, per_next))

    work_items = all_target_periods + needed_extra
    parsed_by_period: dict[str, dict] = {}

    def process_item(item):
        yr, q, per = item
        urls = cand_links.get(per) or []
        if not urls:
            return per, None, False
        best_parsed = None
        for idx, pdf_url in enumerate(urls[:3]):
            cache_key = per if idx == 0 else f"{per}_cand{idx}"
            raw_text = _extract_cached_pdf_text(
                pdf_url, cache_key, txt_dir, min(max_pages, 16), progress_cb=progress_cb, label=per, stop_on_bs_is=True
            )
            if not raw_text:
                continue
            parsed = parse_period(raw_text, yr, q)
            if best_parsed is None:
                best_parsed = parsed
            if parsed.get("date_ok") and parsed.get("total_assets") is not None:
                return per, parsed, True
        return per, best_parsed, True

    total_found = sum(1 for _, _, per in work_items if per in cand_links)
    done_count = 0
    with ThreadPoolExecutor(max_workers=4) as executor:
        for per, parsed, had_url in executor.map(process_item, work_items):
            if had_url:
                done_count += 1
                if progress_cb:
                    progress_cb(f"[{company}] Extracted {per} ({done_count}/{total_found} PDFs)...")
            if parsed:
                parsed_by_period[per] = parsed

    for yr, q, per in all_target_periods:
        if per not in parsed_by_period:
            parsed_by_period[per] = {
                "year": yr,
                "quarter": q,
                "period": per,
                "date_ok": False,
                "std": None,
                "ltd": None,
                "total_assets": None,
                "total_liabilities": None,
                "total_equity": None,
                "net_income": None,
                "ebit": None,
                "ebit_formula": None,
                "net_sales": None,
                "comp_is": None,
                "notes": "PDF not found on source URL" if per not in cand_links else "Text extraction failed",
            }

    _apply_comparative_is_fallbacks(parsed_by_period, years)

    ordered = []
    for yr, q, per in all_target_periods:
        row = parsed_by_period[per]
        row["company_name"] = company
        row["sector"] = sector
        row["member"] = member or None
        if currency != "EGP" and f"Currency: {currency}" not in (row.get("notes") or ""):
            row["notes"] = f"Currency: {currency}; " + (row.get("notes") or "")
        ordered.append(row)
    return ordered


def collect_company_data(
    url: str,
    company: str | None = None,
    member: str = "",
    sector: str = "",
    years: list[int] | None = None,
    max_pages: int = 22,
    progress_cb=None,
) -> tuple[list[dict], str, str]:
    """
    Collects all periods `(years x Q1..Q4)` for a single company using:
      - Mubasher Hybrid Engine (Structured Q/C/A API + fiscal-aware PDF gap recovery & CurLT verification)
        whenever input is a Mubasher URL or EGX stock ticker, OR
      - Direct Official IR / PDF Crawler + Bilingual OCR Parser otherwise.
    Returns `(ordered_rows, resolved_company_name, resolved_sector)`.
    """
    if years is None:
        years = list(range(2018, 2026))

    origin, sym = parse_mubasher_input(url)
    if not sym:
        resolved_sym = resolve_ir_url_to_ticker(url)
        if resolved_sym:
            origin, sym = "https://english.mubasher.info", resolved_sym
            url = resolved_sym
    if origin and sym:
        if progress_cb:
            progress_cb(f"[{sym}] Fetching structured statements & filings from Mubasher...")
        bundle = fetch_mubasher_structured(
            url, years, company_override=company, sector_override=sector, fetch_reports=False
        )
        if bundle:
            comp_name = bundle["company_name"]
            comp_sector = sector or bundle.get("sector") or ""
            comp_currency = bundle.get("currency") or "EGP"
            slug = slugify(comp_name)
            base_dir = os.path.dirname(os.path.abspath(__file__))
            txt_dir = os.path.join(base_dir, "work", slug, "text")
            os.makedirs(txt_dir, exist_ok=True)

            # Fallback cleanly to PDF mode if Mubasher v2 structured API is down (e.g. HTTP 500 maintenance)
            if not bundle.get("structured_ok"):
                ensure_mubasher_reports(bundle)
                cand_links = discover_mubasher_candidates(
                    url, years + [max(years) + 1], preloaded_reports=bundle.get("reports")
                )
                print(f"      [!] Mubasher structured API unavailable for {sym}; falling back to Mubasher PDF filings.")
                if progress_cb:
                    progress_cb(f"[{sym}] Structured API busy; switching to Mubasher PDF filings...")
                ordered = _run_pdf_pipeline_for_company(
                    url, comp_name, member, comp_sector, years, max_pages=max_pages,
                    progress_cb=progress_cb, preloaded_candidates=cand_links, currency=comp_currency,
                )
                return ordered, comp_name, comp_sector

            # Structured data succeeded -> build base rows + flag any gaps/anomalies
            parsed_by_period: dict[str, dict] = {}
            flags_by_period: dict[str, dict] = {}
            for yr in years:
                for q in ("Q1", "Q2", "Q3", "Q4"):
                    row, flg = extract_mubasher_period_row(bundle, yr, q)
                    parsed_by_period[f"{yr}-{q}"] = row
                    flags_by_period[f"{yr}-{q}"] = flg

            # Detect adjacent-quarter CurLT/ST sudden blank transitions (e.g. MPRC 2023-Q3 when 2023-Q2 had debt & LTD=0)
            period_keys = [f"{yr}-{q}" for yr in years for q in ("Q1", "Q2", "Q3", "Q4")]
            for idx_p, pk in enumerate(period_keys):
                flg = flags_by_period[pk]
                if flg.get("bs_debt_all_blank") and not flg["need_curlt_pdf_check"]:
                    prev_had = idx_p > 0 and flags_by_period[period_keys[idx_p - 1]].get("has_st_or_cur_debt")
                    next_had = idx_p + 1 < len(period_keys) and flags_by_period[period_keys[idx_p + 1]].get("has_st_or_cur_debt")
                    if prev_had or next_had:
                        flg["need_curlt_pdf_check"] = True

            # Only crawl Mubasher report links when at least one period needs surgical PDF work!
            any_pdf_needed = any(
                f["need_full_bs"] or f["need_full_is"] or f["need_curlt_pdf_check"] or f["c_delta_anomaly"]
                for f in flags_by_period.values()
            )
            if any_pdf_needed:
                ensure_mubasher_reports(bundle)
                cand_links = discover_mubasher_candidates(
                    url, years + [max(years) + 1], preloaded_reports=bundle.get("reports")
                )
            else:
                cand_links = {}

            # Identify surgical PDF tasks (only periods missing data, having CurLT blanks with LTD>0, or Q/C anomalies!)
            pdf_tasks = {}
            for per, flg in flags_by_period.items():
                if flg["need_full_bs"] or flg["need_full_is"] or flg["need_curlt_pdf_check"] or flg["c_delta_anomaly"]:
                    raw_cands = list(cand_links.get(per) or [])
                    urls = []
                    if raw_cands:
                        urls.append(raw_cands[0])
                    if flg.get("disc_url") and flg["disc_url"] not in urls:
                        urls.append(flg["disc_url"])
                    for u in raw_cands[1:]:
                        if u not in urls:
                            urls.append(u)
                    if urls:
                        pdf_tasks[per] = urls

                # Also check next-year Q1/Q2/Q3 comparative filing if full IS still missing
                yr_i, q_s = int(per[:4]), per[5:]
                if flg["need_full_is"] and q_s in ("Q1", "Q2", "Q3"):
                    next_per = f"{yr_i + 1}-{q_s}"
                    if next_per not in pdf_tasks and cand_links.get(next_per):
                        pdf_tasks[next_per] = cand_links[next_per]

            # Download & parse ONLY the needed surgical/missing PDFs in parallel
            extracted_parsed: dict[str, dict] = {}
            if pdf_tasks:
                print(f"      [{sym}] Surgical PDF verification/recovery on {len(pdf_tasks)} period(s): {list(pdf_tasks.keys())}")
                if progress_cb:
                    progress_cb(f"[{sym}] Verifying {len(pdf_tasks)} edge/missing period(s) via official PDFs...")

                def _do_surgical(item):
                    per, urls = item
                    yr_p = int(per[:4])
                    q_p = per[5:]
                    flg_p = flags_by_period.get(per) or {}
                    curlt_only = bool(
                        flg_p.get("need_curlt_pdf_check")
                        and not flg_p.get("need_full_bs")
                        and not flg_p.get("need_full_is")
                        and not flg_p.get("c_delta_anomaly")
                    )
                    expected_ta = (parsed_by_period.get(per) or {}).get("total_assets")
                    expected_tl = (parsed_by_period.get(per) or {}).get("total_liabilities")
                    for idx, u in enumerate(urls[:3]):
                        cache_key = per if idx == 0 else f"{per}_cand{idx}"
                        raw_txt = _extract_cached_pdf_text(
                            u, cache_key, txt_dir, max_pages, progress_cb=None, label=f"{sym}-{per}",
                            stop_on_bs_terminal=curlt_only,
                        )
                        if not raw_txt:
                            continue
                        p = parse_period(raw_txt, yr_p, q_p)
                        sup = extract_cur_debt_supplement_from_pdf_text(
                            raw_txt, yr_p, expected_ta=expected_ta, expected_tl=expected_tl
                        )
                        if (curlt_only and sup) or (not curlt_only and (p.get("date_ok") or p.get("comp_is") or sup)):
                            return per, p, sup
                    return per, None, None

                with ThreadPoolExecutor(max_workers=4) as ex:
                    for per, p, sup in ex.map(_do_surgical, pdf_tasks.items()):
                        if p or sup:
                            extracted_parsed[per] = {"parsed": p, "sup": sup}

            # Merge recovered PDF data back into structured rows
            for per, flg in flags_by_period.items():
                row = parsed_by_period[per]
                info = extracted_parsed.get(per) or {}
                p = info.get("parsed")
                sup = info.get("sup")

                # 1. Recover missing BS from official PDF (e.g., MHOT 2023-Q3 & 2024-Q3)
                if flg["need_full_bs"] and p and p.get("date_ok") and p.get("total_assets") is not None:
                    row["std"] = p["std"]
                    row["ltd"] = p["ltd"]
                    row["total_assets"] = p["total_assets"]
                    row["total_liabilities"] = p["total_liabilities"]
                    row["total_equity"] = p["total_equity"]
                    row["date_ok"] = True
                    row["notes"] = f"BS & IS recovered from official {per} PDF" if flg["need_full_is"] else f"BS recovered from official {per} PDF; " + row["notes"]

                # 2. Recover missing IS from official PDF (e.g., MHOT 2023-Q3 & 2024-Q3, MPRC 2018-Q3)
                if flg["need_full_is"] and p and p.get("date_ok") and p.get("net_sales") is not None:
                    row["net_sales"] = p["net_sales"]
                    row["ebit"] = p["ebit"]
                    row["net_income"] = p["net_income"]
                    row["date_ok"] = True
                    if "recovered from official" not in row["notes"]:
                        row["notes"] = f"IS recovered from official {per} PDF; " + row["notes"]

                # 3. Add verified Current Borrowings / CurLT from official PDF if Mubasher left ST_par & CurLT blank
                if flg["need_curlt_pdf_check"] and sup and sup.get("cur_borrowings"):
                    cur_b = sup["cur_borrowings"]
                    if row["std"] is not None:
                        row["std"] += cur_b
                    else:
                        row["std"] = cur_b
                    row["notes"] += f"; STD includes CurLT/ST borrowings ({cur_b:,}) verified from official PDF"

                # 4. Resolve Q2/Q3 Q-vs-C anomalies using official PDF (catches negative Q2 & cascaded Q3 YTD leakage!)
                if flg["c_delta_anomaly"] and p and p.get("date_ok") and p.get("net_sales") is not None:
                    if row["net_sales"] is None or (
                        p["net_sales"] > 0
                        and (
                            row["net_sales"] < 0
                            or abs(row["net_sales"] - p["net_sales"]) > 0.25 * max(abs(row["net_sales"]), 1.0)
                        )
                    ):
                        row["net_sales"] = p["net_sales"]
                        row["ebit"] = p["ebit"]
                        row["net_income"] = p["net_income"]
                        row["notes"] += "; Q anomaly replaced with verified 3M official PDF"

                # Keep comparative IS for next step
                if p and p.get("comp_is"):
                    row["comp_is"] = p["comp_is"]

            # Also copy comp_is for any extra (max_year+1) periods parsed
            next_yr = max(years) + 1
            for q in ("Q1", "Q2", "Q3"):
                per_next = f"{next_yr}-{q}"
                if per_next in extracted_parsed and (extracted_parsed[per_next].get("parsed") or {}).get("comp_is"):
                    parsed_by_period[per_next] = extracted_parsed[per_next]["parsed"]

            # Apply Q1/Q2/Q3 comparative IS fallback (recovers e.g. MPRC 2018-Q2 IS from 2019-Q2!)
            _apply_comparative_is_fallbacks(parsed_by_period, years)

            # Synthesize Q4 12M CY when Q4 only had 3M (e.g., MHOT 2023-Q4 & 2024-Q4 once Q3 is recovered!)
            for yr in years:
                p4 = f"{yr}-Q4"
                r4 = parsed_by_period[p4]
                q4_raw = r4.get("_q_is_raw") or {}
                if r4.get("net_sales") is None and q4_raw:
                    q4_rev = parse_mubasher_num(q4_raw.get("Total revenue")) or parse_mubasher_num(q4_raw.get("Revenue"))
                    q4_ebit = parse_mubasher_num(q4_raw.get("Operating income (EBIT)"))
                    q4_ni = parse_mubasher_num(q4_raw.get("Net Income (loss) after tax")) or parse_mubasher_num(q4_raw.get("Net income (loss)"))
                    q123 = [parsed_by_period[f"{yr}-Q{k}"] for k in (1, 2, 3)]
                    if q4_rev is not None and all(x.get("net_sales") is not None for x in q123):
                        r4["net_sales"] = round(sum(x["net_sales"] for x in q123) + q4_rev)
                        if q4_ebit is not None and all(x.get("ebit") is not None for x in q123):
                            r4["ebit"] = round(sum(x["ebit"] for x in q123) + q4_ebit)
                        if q4_ni is not None and all(x.get("net_income") is not None for x in q123):
                            r4["net_income"] = round(sum(x["net_income"] for x in q123) + q4_ni)
                        r4["date_ok"] = True
                        r4["notes"] = f"FY 12M cumulative CY{yr} (Q1+Q2+Q3+Q4 combining Mubasher 3M & recovered filings)"

            # Clean metadata and clear honest Notes on genuine remaining gaps (e.g. AMER 2025-Q3, MPRC 2018-Q2 BS)
            ordered_rows = []
            for yr in years:
                for q in ("Q1", "Q2", "Q3", "Q4"):
                    per = f"{yr}-{q}"
                    row = parsed_by_period[per]
                    row.pop("_q_is_raw", None)
                    row.pop("_c_is_raw", None)
                    row["company_name"] = comp_name
                    row["sector"] = comp_sector
                    row["member"] = member or None
                    if row["total_assets"] is None and row["net_sales"] is None:
                        row["notes"] = f"{per} statements unavailable on Mubasher or company filings"
                    ordered_rows.append(row)

            return ordered_rows, comp_name, comp_sector

    # Non-Mubasher Official IR Portal or Direct PDF URL
    comp_name = _infer_company_name(url, company)
    ordered_rows = _run_pdf_pipeline_for_company(
        url, comp_name, member, sector, years, max_pages=max_pages, progress_cb=progress_cb
    )
    return ordered_rows, comp_name, sector


def run_pipeline(
    url: str,
    company: str | None = None,
    member: str = "",
    sector: str = "",
    years: list[int] | None = None,
    max_pages: int = 22,
    progress_cb=None,
):
    """Single-company entrypoint (backwards-compatible with app.py / CLI callers)."""
    if years is None:
        years = list(range(2018, 2026))

    ordered_rows, resolved_name, resolved_sector = collect_company_data(
        url=url, company=company, member=member, sector=sector,
        years=years, max_pages=max_pages, progress_cb=progress_cb,
    )

    if progress_cb:
        progress_cb(f"Building Excel workbook for {resolved_name}...")

    excel_stream = build_excel_workbook(
        ordered_rows,
        company_name=resolved_name,
        member=member,
        sector=resolved_sector,
    )
    safe_name = re.sub(r"[^A-Za-z0-9_\-]+", "_", resolved_name).strip("_") or "Company"
    filename = f"{safe_name}_Financial_Statements_{years[0]}_{years[-1]}.xlsx"
    return excel_stream, filename


def parse_multi_sources(raw_input: str) -> list[str]:
    """
    Split user input containing newline-separated (or comma-separated ticker) sources.
    Each line may be a full URL or an EGX ticker like 'POUL', 'GBCO', 'CLHO'.
    """
    lines = []
    for raw_ln in re.split(r"[\r\n]+", raw_input or ""):
        ln = raw_ln.strip()
        if not ln:
            continue
        # Allow comma-separated tickers like "POUL, GBCO, CLHO" (when no URL)
        if "http://" not in ln.lower() and "https://" not in ln.lower() and "," in ln:
            for part in ln.split(","):
                p = part.strip()
                if p:
                    lines.append(p)
        else:
            lines.append(ln)
    return lines


def run_multi_pipeline(
    sources: list[str],
    company: str | None = None,
    member: str = "",
    sector: str = "",
    years: list[int] | None = None,
    max_pages: int = 22,
    progress_cb=None,
):
    """
    Runs all given companies (tickers and/or IR URLs) and combines them into ONE unified
    Excel sheet (`Company_1`..`Company_N` stacked chronologically `2018-Q1..2025-Q4`).
    """
    if years is None:
        years = list(range(2018, 2026))

    if len(sources) == 1:
        return run_pipeline(
            url=sources[0], company=company, member=member, sector=sector,
            years=years, max_pages=max_pages, progress_cb=progress_cb,
        )

    combined_rows = []
    total = len(sources)
    for idx, src in enumerate(sources, start=1):
        if progress_cb:
            progress_cb(f"[{idx}/{total}] Collecting financial statements for {src}...")
        rows, _cname, _csec = collect_company_data(
            url=src,
            company=None,  # Auto-detect per company in batch mode
            member=member,
            sector=sector,
            years=years,
            max_pages=max_pages,
            progress_cb=progress_cb,
        )
        combined_rows.extend(rows)

    if progress_cb:
        progress_cb(f"Building combined Excel workbook ({total} companies, {len(combined_rows)} rows)...")

    excel_stream = build_excel_workbook(
        combined_rows,
        company_name=f"Combined_{total}_Companies",
        member=member,
        sector=sector,
    )
    filename = f"EGX_{total}_Companies_Financial_Statements_{years[0]}_{years[-1]}.xlsx"
    return excel_stream, filename
