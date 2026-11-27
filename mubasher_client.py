import re
import time
import urllib.parse
import requests

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def parse_mubasher_num(val) -> float | None:
    """Parse Mubasher numeric strings including accounting negatives '(1,234.00)'."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "")
    if not s or s in ("-", "—", "–", "--"):
        return None
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1].strip()
    try:
        return float(s)
    except ValueError:
        return None


IR_DOMAIN_TO_TICKER = {
    "elsewedyelectric": "SWDY",
    "madinetmasr": "MASR",
    "misrhotels": "MHOT",
    "cleopatrahospitals": "CLHO",
    "gb-corporation": "GBCO",
    "gbcorp": "GBCO",
    "ghabbour": "GBCO",
    "cpoultry": "POUL",
    "cairopoultry": "POUL",
    "maridive": "MOIL",
    "empc": "MPRC",
    "amergroup": "AMER",
    "amer-group": "AMER",
    "elkahera": "ELKA",
    "cairohousing": "ELKA",
    "mopco": "MFPC",
    "edita": "EFID",
    "juhayna": "JUFO",
    "talaatmoustafa": "TMGH",
    "tmg": "TMGH",
    "palmhills": "PHDC",
    "emaarmisr": "EMFD",
    "orascom": "ORAS",
    "aboukir": "ABUK",
    "sidpec": "SKPC",
    "fawry": "FWRY",
    "efgholding": "HRHO",
    "efghermes": "HRHO",
    "cibeg": "COMI",
    "telecomegypt": "ETEL",
    "easterncompany": "EAST",
    "domty": "DOMT",
    "ibnsina": "ISPH",
    "rameda": "RMDA",
    "ekholding": "EKHO",
    "ezzsteel": "ESRS",
    "egyptalum": "EGAL",
    "sodic": "OCDI",
    "taqa": "TAQA",
}


def resolve_ir_url_to_ticker(source: str) -> str | None:
    """Resolve known EGX official IR portal URLs (e.g. ir.elsewedyelectric.com) to their EGX ticker."""
    src = (source or "").strip()
    if not src.lower().startswith(("http://", "https://")):
        return None
    host = (urllib.parse.urlparse(src).netloc or "").lower()
    if not host or "mubasher.info" in host:
        return None
    for key, sym in IR_DOMAIN_TO_TICKER.items():
        if key in host:
            return sym
    return None


def parse_mubasher_input(source: str) -> tuple[str, str] | tuple[None, None]:
    """
    If `source` is a Mubasher URL or an EGX ticker symbol (e.g. 'POUL', 'SWDY.CA'),
    return (origin, symbol). Otherwise return (None, None).
    """
    src = (source or "").strip()
    if not src:
        return None, None

    if src.lower().startswith(("http://", "https://")):
        parsed = urllib.parse.urlparse(src)
        host = (parsed.netloc or "").lower()
        if "mubasher.info" not in host:
            return None, None
        m = re.search(r"/stocks/([^/?#]+)", parsed.path or "", re.IGNORECASE)
        if not m:
            return None, None
        sym = urllib.parse.unquote(m.group(1)).strip().upper()
        sym = re.sub(r"\.(?:CA|EGX)$", "", sym, flags=re.IGNORECASE)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        return origin, sym

    # Bare ticker support: e.g. 'POUL', 'GBCO.CA', 'SWDY'
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9]{1,8}(?:\.(?:CA|EGX))?", src, re.IGNORECASE):
        sym = re.sub(r"\.(?:CA|EGX)$", "", src.upper(), flags=re.IGNORECASE)
        return "https://english.mubasher.info", sym

    return None, None


def create_mubasher_session(origin: str = "https://english.mubasher.info") -> requests.Session:
    """Authenticate an anonymous guest session with Mubasher Tadawuly API."""
    s = requests.Session()
    s.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": origin,
        "Referer": origin + "/",
    })
    for host in dict.fromkeys([origin, "https://english.mubasher.info"]):
        try:
            r = s.post(
                f"{host}/api/v1/tadawuly/auth/tadawuly/guest-login",
                json={"email": "guest@mubasher.info", "countryCode": None, "mobileNo": None},
                timeout=20,
            )
            if r.ok:
                tok = ((r.json() or {}).get("data") or {}).get("token")
                if tok:
                    s.headers["Authorization"] = f"Bearer {tok}"
                    s._mub_origin = host
                    return s
        except Exception:
            continue
    s._mub_origin = origin
    return s


def _get_json_retry(session: requests.Session, url: str, params: dict | None = None, attempts: int = 3) -> dict | None:
    """GET JSON with small backoff on transient errors / 5xx."""
    for idx in range(attempts):
        try:
            r = session.get(url, params=params, timeout=25)
            if r.ok:
                payload = r.json()
                if isinstance(payload, dict) and payload.get("status") in (None, 200) and payload.get("data") is not None:
                    return payload
                # If API returned status 500 JSON wrapper, brief retry then return payload
                if idx < attempts - 1 and isinstance(payload, dict) and payload.get("status") == 500:
                    time.sleep(0.6 * (idx + 1))
                    continue
                return payload if isinstance(payload, dict) else None
        except Exception:
            if idx < attempts - 1:
                time.sleep(0.5 * (idx + 1))
    return None


def _infer_sector_from_activity(main_activity: str) -> str:
    """Extract readable sector label from Mubasher `mainActivity` prose."""
    if not main_activity:
        return ""
    m = re.search(
        r"operates\s+(?:within|in)\s+the\s+([^.,;]+?)\s+sector(?:\s+focusing\s+on\s+([^.,;]+))?",
        main_activity,
        re.IGNORECASE,
    )
    if not m:
        return ""
    sec = m.group(1).strip()
    sub = (m.group(2) or "").strip()
    low = sec.lower()
    if "food" in low and "beverage" in low:
        return "Food, Beverage & Tobacco"
    if "health care" in low:
        return "Health Care Equipment & Services"
    if "automobile" in low:
        return "Automobiles & Components"
    if "real estate" in low:
        return "Real Estate"
    if "media" in low:
        return "Media & Entertainment"
    if "consumer services" in low and ("hotel" in sub.lower() or "resort" in sub.lower()):
        return "Consumer Services (Hotels & Resorts)"
    if "transportation" in low and ("marine" in sub.lower() or "port" in sub.lower()):
        return "Transportation & Marine Services"
    if "capital goods" in low:
        return "Capital Goods & Electrical Equipment"
    if "material" in low or "chemical" in low:
        return "Basic Resources & Chemicals"
    return sec.title()


def _flatten_nodes_disjoint(nodes: list, out: dict | None = None, path: tuple = ()) -> dict:
    """
    Flatten Mubasher hierarchical financial statement rows into `out[name] = values`.
    Keeps parent aggregate nodes consistently over same-named child leaves unless the
    existing entry is completely empty (ensures deterministic totals across year ranges).
    """
    if out is None:
        out = {}
    for n in nodes or []:
        name = (n.get("name") or "").strip()
        vals = n.get("values")
        if name and isinstance(vals, list):
            if name not in out:
                out[name] = vals
            else:
                old_cnt = sum(1 for v in out[name] if parse_mubasher_num(v) is not None)
                new_cnt = sum(1 for v in vals if parse_mubasher_num(v) is not None)
                if old_cnt == 0 and new_cnt > 0:
                    out[name] = vals
        if n.get("children"):
            _flatten_nodes_disjoint(n["children"], out, path + (name,))
    return out


def _extract_stmt_columns(payload: dict | None) -> dict[str, dict]:
    """Convert Mubasher `v2/financials/{stmt}` response tree into `{YYYY-Q#: rec}`."""
    if not isinstance(payload, dict):
        return {}
    tree = payload.get("data")
    if isinstance(tree, dict):
        tree = tree.get("rows") or []
    if not isinstance(tree, list) or not tree:
        return {}

    flat = _flatten_nodes_disjoint(tree)
    years = flat.get("Calendar Year", [])
    qtrs = flat.get("Calendar Period", [])
    from_dates = flat.get("From Date", [])
    to_dates = flat.get("To Date", [])
    plengths = flat.get("Period Length", [])
    disclosures = flat.get("Disclosure URL", [])

    n_cols = max(len(years), len(qtrs))
    out = {}
    for i in range(n_cols):
        y = years[i] if i < len(years) else None
        q = qtrs[i] if i < len(qtrs) else None
        if not y:
            continue
        if not q:
            q_norm = "Q4"
        else:
            qs = str(q).strip()
            if len(qs) == 2 and qs[1].upper() == "Q":
                q_norm = f"Q{qs[0]}"
            elif qs.upper() in ("FY", "ANNUAL", "12M", "4Q", "FYR"):
                q_norm = "Q4"
            else:
                q_norm = qs.upper()
        period = f"{y}-{q_norm}"
        rec = {
            "__from": from_dates[i] if i < len(from_dates) else None,
            "__to": to_dates[i] if i < len(to_dates) else None,
            "__len": plengths[i] if i < len(plengths) else None,
            "__url": disclosures[i] if i < len(disclosures) else None,
        }
        for k, vals in flat.items():
            if i < len(vals):
                rec[k] = vals[i]
        out[period] = rec
    return out


def _merge_period_views(dst: dict[str, dict], src: dict[str, dict]) -> None:
    """Merge API chunk period records without letting null fields overwrite populated ones."""
    for per, rec in (src or {}).items():
        if per not in dst:
            dst[per] = dict(rec)
            continue
        cur = dst[per]
        for k, v in rec.items():
            if v not in (None, "", "-", "--") or k not in cur:
                cur[k] = v


def _fetch_statement_view(
    session: requests.Session,
    origin: str,
    cid: int,
    stmt: str,
    view_type: str,
    target_years: set[int],
) -> tuple[dict[str, dict], bool]:
    """
    Fetch all target periods for one statement (`income-statement` or `balance-sheet`)
    and `viewType` (`Q`, `C`, `A`) using safe 12-period chunks from `initialData`.
    Returns `(records_by_period, api_ok)`.
    """
    init = _get_json_retry(
        session,
        f"{origin}/api/v1/tadawuly/companyFinancials/{cid}/financials/initialData",
        params={"viewType": view_type},
    )
    all_periods = ((init or {}).get("data") or {}).get("periods") or []
    if not all_periods:
        return {}, False

    year_strs = {str(y) for y in target_years}
    periods = [p for p in all_periods if any(ys in str(p) for ys in year_strs)]
    if not periods:
        return {}, True

    merged = {}
    any_ok = False
    for start in range(0, len(periods), 12):
        sub = periods[start : start + 12]
        frm, to = sub[-1], sub[0]
        p = _get_json_retry(
            session,
            f"{origin}/api/v1/tadawuly/companyFinancials/v2/financials/{stmt}",
            params={
                "companyId": cid,
                "from": frm,
                "to": to,
                "viewType": view_type,
                "amountScaleEnum": "ONE",
                "periodBasis": "C",
            },
        )
        cols = _extract_stmt_columns(p)
        if not cols and frm != to:
            p2 = _get_json_retry(
                session,
                f"{origin}/api/v1/tadawuly/companyFinancials/v2/financials/{stmt}",
                params={
                    "companyId": cid,
                    "from": to,
                    "to": frm,
                    "viewType": view_type,
                    "amountScaleEnum": "ONE",
                    "periodBasis": "C",
                },
            )
            cols = _extract_stmt_columns(p2)
        if cols:
            any_ok = True
            _merge_period_views(merged, cols)
    return merged, any_ok


def fetch_mubasher_reports_list(session: requests.Session, origin: str, cid: int) -> list[dict]:
    """Fetch all pages of `profile/reports` PDF metadata for companyId."""
    reports = []
    for pg in range(10):
        payload = _get_json_retry(
            session,
            f"{origin}/api/v1/tadawuly/companyProfiles/{cid}/profile/reports",
            params={"size": 100, "page": pg},
        )
        data = ((payload or {}).get("data")) or {}
        content = data.get("content") or []
        reports.extend(content)
        if pg + 1 >= data.get("totalPages", 1) or not content:
            break
    return reports


def fetch_mubasher_structured(
    source_url: str,
    years: list[int],
    company_override: str | None = None,
    sector_override: str | None = None,
    fetch_reports: bool = True,
) -> dict | None:
    """
    Fetch complete company metadata, structured `Q`/`C`/`A` financials (`amountScaleEnum=ONE`),
    and report PDF metadata from Mubasher.
    Returns dict with keys:
      symbol, cid, origin, company_name, sector, currency, views, reports, structured_ok
    or None if source is not a Mubasher URL/ticker or companyId could not be resolved.
    """
    origin, symbol = parse_mubasher_input(source_url)
    if not origin or not symbol:
        return None

    session = create_mubasher_session(origin)
    active_origin = getattr(session, "_mub_origin", origin)

    hdr_payload = _get_json_retry(
        session,
        f"{active_origin}/api/v1/tadawuly/companyProfiles/symbol/{urllib.parse.quote(symbol)}/header",
    )
    hdr = (hdr_payload or {}).get("data") or {}
    cid = hdr.get("id")
    if not cid:
        # Try alternate origin (english <-> www)
        alt_origin = "https://english.mubasher.info" if "www." in active_origin else "https://www.mubasher.info"
        session = create_mubasher_session(alt_origin)
        active_origin = getattr(session, "_mub_origin", alt_origin)
        hdr_payload = _get_json_retry(
            session,
            f"{active_origin}/api/v1/tadawuly/companyProfiles/symbol/{urllib.parse.quote(symbol)}/header",
        )
        hdr = (hdr_payload or {}).get("data") or {}
        cid = hdr.get("id")
        if not cid:
            return None

    # Fetch profile/info (optional enrichment for Sector Auto)
    info_payload = _get_json_retry(
        session,
        f"{active_origin}/api/v1/tadawuly/companyProfiles/{cid}/profile/info",
        attempts=2,
    )
    pinfo = (info_payload or {}).get("data") or {}

    base_desc = (hdr.get("symbolDescription") or pinfo.get("symbolDescription") or symbol).strip()
    company_name = company_override or (f"{base_desc} ({symbol})" if symbol not in base_desc.upper() else base_desc)
    sector = sector_override or _infer_sector_from_activity(pinfo.get("mainActivity") or "")
    currency = (hdr.get("currency") or pinfo.get("currency") or "EGP").strip().upper()

    target_years = set(years) | {max(years) + 1} if years else set(range(2018, 2027))
    views = {}
    any_stmt_ok = False
    for vt in ("Q", "C", "A"):
        is_map, ok_is = _fetch_statement_view(session, active_origin, cid, "income-statement", vt, target_years)
        bs_map, ok_bs = _fetch_statement_view(session, active_origin, cid, "balance-sheet", vt, target_years)
        views[vt] = {"is": is_map, "bs": bs_map}
        if ok_is or ok_bs:
            any_stmt_ok = True

    reports = fetch_mubasher_reports_list(session, active_origin, cid) if fetch_reports else []

    return {
        "symbol": symbol,
        "cid": cid,
        "origin": active_origin,
        "company_name": company_name,
        "sector": sector,
        "currency": currency,
        "views": views,
        "reports": reports,
        "structured_ok": any_stmt_ok,
    }


def ensure_mubasher_reports(bundle: dict) -> list[dict]:
    """Lazily populate `bundle['reports']` only when a company actually needs PDF filings."""
    if not bundle or bundle.get("reports"):
        return bundle.get("reports") or []
    cid = bundle.get("cid")
    origin = bundle.get("origin") or "https://english.mubasher.info"
    if not cid:
        return []
    session = create_mubasher_session(origin)
    active_origin = getattr(session, "_mub_origin", origin)
    reports = fetch_mubasher_reports_list(session, active_origin, cid)
    bundle["reports"] = reports
    return reports


def extract_mubasher_period_row(
    bundle: dict,
    year: int,
    quarter: str,
) -> tuple[dict, dict]:
    """
    Build one normalized pipeline row for `(year, quarter)` from a `bundle` returned by
    `fetch_mubasher_structured()`.
    Returns `(row_dict, flags_dict)` where `flags_dict` tells `pipeline.py` whether
    a surgical PDF cross-check or fallback is needed:
      - need_full_pdf: BS or IS missing entirely
      - need_is_pdf_check: Q vs C delta anomalous or negative revenue
      - need_curlt_pdf_check: Total short-term debt & CurLT both blank while LTD > 0 (or Disclosure URL exists)
      - bs_url / is_url: direct Disclosure URL if attached
    """
    per = f"{year}-{quarter}"
    currency = bundle.get("currency", "EGP")
    views = bundle.get("views") or {}
    q_is_map = (views.get("Q") or {}).get("is") or {}
    q_bs_map = (views.get("Q") or {}).get("bs") or {}
    c_is_map = (views.get("C") or {}).get("is") or {}
    c_bs_map = (views.get("C") or {}).get("bs") or {}
    a_is_map = (views.get("A") or {}).get("is") or {}
    a_bs_map = (views.get("A") or {}).get("bs") or {}

    bs = c_bs_map.get(per) or q_bs_map.get(per) or (a_bs_map.get(per) if quarter == "Q4" else None) or {}
    is_q = q_is_map.get(per) or {}
    is_c = c_is_map.get(per) or {}
    is_a = a_is_map.get(per) if quarter == "Q4" else None

    # --- Balance Sheet extraction (Consolidated IFRS: STD = Total Current Liab, LTD = Total Non-Current Liab) ---
    std = ltd = ta = tl = te = None
    bs_identity_ok = True
    if bs:
        ta = parse_mubasher_num(bs.get("Total Assets"))
        tl = parse_mubasher_num(bs.get("Total liabilities"))
        te = parse_mubasher_num(bs.get("Total equity"))

        std = parse_mubasher_num(bs.get("Total current liabilities"))
        ltd = parse_mubasher_num(bs.get("Total noncurrent liabilities"))

        if std is not None and ltd is None and tl is not None:
            ltd = max(0.0, tl - std)
        elif ltd is not None and std is None and tl is not None:
            std = max(0.0, tl - ltd)
        if tl is None and std is not None and ltd is not None:
            tl = std + ltd

        if ta is not None and tl is not None and te is not None:
            if abs((tl + te) - ta) > max(1000.0, 0.005 * abs(ta)):
                bs_identity_ok = False

    # --- Income Statement extraction (Q1-Q3 = 3M standalone; Q4 = 12M FY cumulative) ---
    is_src = (is_c or is_a or {}) if quarter == "Q4" else is_q
    rev = ebit = ni = None
    ebit_formula = None
    ebit_note = None
    if is_src:
        rev = parse_mubasher_num(is_src.get("Total revenue"))
        if rev is None:
            rev = parse_mubasher_num(is_src.get("Revenue"))
        ebit = parse_mubasher_num(is_src.get("Operating income (EBIT)"))
        if ebit is None:
            ebit = parse_mubasher_num(is_src.get("Operating profit"))
        ni = parse_mubasher_num(is_src.get("Net Income (loss) after tax"))
        if ni is None:
            ni = parse_mubasher_num(is_src.get("Net income (loss)"))
        if ebit is None:
            cogs = parse_mubasher_num(is_src.get("Cost of revenue")) or parse_mubasher_num(is_src.get("Cost of goods sold"))
            opex = (
                parse_mubasher_num(is_src.get("Total operating expense"))
                or parse_mubasher_num(is_src.get("Selling/General/Admin. Expenses, Total"))
                or parse_mubasher_num(is_src.get("Operating expenses"))
            )
            if rev is not None and cogs is not None and opex is not None:
                rev_v, cogs_v, opex_v = round(rev), round(abs(cogs)), round(abs(opex))
                ebit = rev_v - cogs_v - opex_v
                ebit_formula = f"={rev_v}-{cogs_v}-{opex_v}"
                ebit_note = "EBIT calculated (=Revenue - COGS - Operating expense)"
            elif ni is not None:
                int_exp = (
                    parse_mubasher_num(is_src.get("Interest expense"))
                    or parse_mubasher_num(is_src.get("Interest expense, net"))
                    or parse_mubasher_num(is_src.get("Finance costs"))
                    or 0.0
                )
                tax_exp = (
                    parse_mubasher_num(is_src.get("Income tax"))
                    or parse_mubasher_num(is_src.get("Income taxes"))
                    or 0.0
                )
                if int_exp != 0.0 or tax_exp != 0.0:
                    ni_v, fin_v, tax_v = round(ni), round(abs(int_exp)), round(abs(tax_exp))
                    ebit = ni_v + fin_v + tax_v
                    ebit_formula = f"={ni_v}+{fin_v}+{tax_v}"
                    ebit_note = "EBIT calculated (=Net income + interest expense + income tax)"

    # Sanity check Q2/Q3 against C cumulative deltas (catches Mubasher Q sign/restatement glitches!)
    c_delta_anomaly = False
    if quarter in ("Q2", "Q3") and is_q and is_c and rev is not None:
        prev_per = f"{year}-Q{int(quarter[1]) - 1}"
        prev_c = c_is_map.get(prev_per) or {}
        rc = parse_mubasher_num(is_c.get("Total revenue")) or parse_mubasher_num(is_c.get("Revenue"))
        rp = parse_mubasher_num(prev_c.get("Total revenue")) or parse_mubasher_num(prev_c.get("Revenue"))
        if rc is not None and rp is not None:
            c_delta = rc - rp
            if abs(c_delta - rev) > max(5000.0, 0.02 * max(abs(rc), 1.0)):
                c_delta_anomaly = True
            # Case: Mubasher Q corrupted sign/subtraction (e.g. SWDY 2025-Q2 negative when 6M-3M is huge positive or Q2=-99% of Q1!)
            elif rev < 0 and (c_delta > 0 or (rp > 0 and abs(rev) > 0.75 * abs(rp))):
                c_delta_anomaly = True
            # Propagate to Q3 when Q2's cumulative revenue was itself corrupted (<85% of Q1 C, e.g. SWDY 2025-Q2 C=499M vs Q1=59.4B)
            elif quarter == "Q3":
                q1_c = c_is_map.get(f"{year}-Q1") or {}
                r1 = parse_mubasher_num(q1_c.get("Total revenue")) or parse_mubasher_num(q1_c.get("Revenue"))
                if r1 is not None and r1 > 0 and rp < 0.85 * r1:
                    c_delta_anomaly = True

    notes = []
    if currency != "EGP":
        notes.append(f"Currency: {currency}")
    if is_src:
        notes.append("FY 12M cumulative (Q4)" if quarter == "Q4" else "3M standalone")
    elif quarter == "Q4" and is_q:
        notes.append("Pending 12M FY synthesis (Q4 3M present, cumulative Q4 missing)")
    if std is not None or ltd is not None:
        notes.append("Consolidated (IFRS); STD = Total Current Liabilities; LTD = Total Non-Current Liabilities")
    if ebit_note:
        notes.append(ebit_note)
    if not bs_identity_ok:
        notes.append("WARNING: BS TL+TE != TA check flagged")

    row = {
        "year": year,
        "quarter": quarter,
        "period": per,
        "date_ok": bool(bs or is_src),
        "std": round(std) if std is not None else None,
        "ltd": round(ltd) if ltd is not None else None,
        "total_assets": round(ta) if ta is not None else None,
        "total_liabilities": round(tl) if tl is not None else None,
        "total_equity": round(te) if te is not None else None,
        "net_income": round(ni) if ni is not None else None,
        "ebit": round(ebit) if ebit is not None else None,
        "ebit_formula": ebit_formula,
        "net_sales": round(rev) if rev is not None else None,
        "comp_is": None,
        "notes": "; ".join(notes),
        "_q_is_raw": is_q,
        "_c_is_raw": is_c,
    }

    disc_url = (bs.get("__url") or (is_c or {}).get("__url") or is_q.get("__url")) or None
    is_incomplete_q4_only = bool(quarter == "Q4" and is_q and not is_src)
    flags = {
        "need_full_bs": not bool(bs and ta is not None),
        "need_full_is": not bool(is_src and rev is not None) and not is_incomplete_q4_only,
        "need_curlt_pdf_check": False,
        "bs_debt_all_blank": False,
        "has_st_or_cur_debt": bool(std is not None or ltd is not None),
        "c_delta_anomaly": bool(c_delta_anomaly or (rev is not None and rev < 0 and not is_c)),
        "disc_url": disc_url,
    }
    return row, flags
