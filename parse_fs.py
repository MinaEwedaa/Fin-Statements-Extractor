import re

ARABIC_DIGITS = str.maketrans({
    "\u0660": "0", "\u0661": "1", "\u0662": "2", "\u0663": "3", "\u0664": "4",
    "\u0665": "5", "\u0666": "6", "\u0667": "7", "\u0668": "8", "\u0669": "9",
    "\u066C": ",", "\u066B": ".",
})

ARABIC_LETTER_NORM = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه",
})


def normalize_text(txt: str) -> str:
    """Normalize Arabic-Indic digits and decimal/thousands punctuation."""
    if not txt:
        return ""
    return txt.translate(ARABIC_DIGITS)


def norm_ar_letters(txt: str) -> str:
    """Unify Alef (أ/إ/آ -> ا), Alef Maksura (ى -> ي), and Ta Marbuta (ة -> ه)."""
    return (txt or "").translate(ARABIC_LETTER_NORM)


def parse_number(token: str) -> float | None:
    if not token:
        return None

    s = token.strip()
    if s in ("-", "—", "–", "--"):
        return 0.0

    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    elif s.startswith("-"):
        neg = True
        s = s[1:].strip()

    s = re.sub(r"\s+", "", s)
    if not re.match(r"^[\d,.]+$", s) or not re.search(r"\d", s):
        return None

    if s.count(".") > 1:
        s = s.replace(".", "")
    elif "." in s and "," in s:
        if s.count(",") >= 2 or re.match(r"^\d{1,3}\.\d{3},\d{3}", s) or re.search(r"\.\d{3}$", s):
            s = s.replace(".", "").replace(",", "")
        else:
            s = s.replace(",", "")
    elif "." in s and "," not in s:
        if re.match(r"^\d{1,3}\.\d{3}$", s):
            s = s.replace(".", "")

    s = s.replace(",", "")
    try:
        val = float(s)
        return -val if neg else val
    except ValueError:
        return None


NOTE_CELL_RE = re.compile(
    r"^(?:[\(\)«»\'\"\.\-\s]*\d{1,2}(?:[-/]\d{1,2})?(?:-[A-Za-z])?[\(\)«»\'\"\.\-\s]*){1,3}$"
    r"|^\(\d{1,2}\)\(\d{2,4}\)$"
)


def extract_row_numbers(line: str) -> list[float]:
    parts = line.split("|") if "|" in line else re.split(r"\s{2,}", line)
    nums = []
    for idx, part in enumerate(parts):
        p = part.strip()
        if not p:
            continue

        if idx > 0 and NOTE_CELL_RE.match(p):
            continue

        if re.fullmatch(r"[-—–]{1,2}", p):
            nums.append(0.0)
            continue

        p_num = p.strip("/\"'\u00AB\u00BB؛، ")
        if "|" in line:
            p_clean_cell = re.sub(r"(?<=\d)\s*[)رذز]\s*(?=\d)", "", p_num)
            if re.fullmatch(r"\(?[\d,.\s،]+\)?", p_clean_cell) and re.search(r"\d", p_clean_cell):
                p_clean = re.sub(r"[\s،]+", "", p_clean_cell)
                val = parse_number(p_clean)
                if val is not None:
                    nums.append(val)
                    continue

        for m in re.finditer(r"\(?\d[\d,.]*\)?|(?<!\w)[—–-](?!\w)", p_num):
            val = parse_number(m.group(0))
            if val is not None:
                nums.append(val)

    while len(nums) >= 3 and abs(nums[0]) <= 1000 and nums[0].is_integer() and any(abs(n) >= 10_000 for n in nums[1:]):
        nums.pop(0)

    return nums


def detect_unit_multiplier(text: str) -> int:
    head = norm_ar_letters(text[:4500])
    if re.search(r"in\s+millions|L\.?E\.?\s*\'?000,?000|(?:القيمه|المبالغ|الارقام)\s*بالمليون", head, re.IGNORECASE):
        return 1_000_000
    if re.search(
        r"in\s+thousands|L\.?E\.?\s*\'?000|EGP\s*\'?000|\(000\)|(?:القيمه|المبالغ|الارقام)\s*بالالف|\(\s*بالالف\s*\)",
        head,
        re.IGNORECASE,
    ):
        return 1_000
    return 1


def detect_currency(text: str) -> str:
    head = "\n".join(norm_ar_letters(text).splitlines()[:25])[:2500]
    if re.search(r"(?:المعادل|equivalent).*(?:دولار|dollar|USD)", head, re.IGNORECASE):
        return "EGP"
    if re.search(r"\bU\.?S\.?\s*D(?:ollars?)?\b|in\s+dollars|بالدولار(?:\s*الامريكي)?", head, re.IGNORECASE):
        return "USD"
    return "EGP"


def _collapse_ocr_years(txt: str) -> str:
    return re.sub(r"\b([12])[\s,،]+(0\d{2})\b", r"\1\2", txt)


def detect_period_year_in_pdf(text: str, expected_year: int, expected_quarter: str) -> bool:
    head = _collapse_ocr_years(norm_ar_letters(text[:9000]))
    q_month_patterns = {
        "Q1": r"3|03|march|مارس",
        "Q2": r"6|06|june|يوني[وه]",
        "Q3": r"9|09|september|سبتمبر",
        "Q4": r"12|december|ديسمبر",
    }
    q_month = q_month_patterns.get(expected_quarter, "")
    pat1 = rf"(?:{q_month})[\s/\-,\.]*{expected_year}|{expected_year}[\s/\-,\.]*(?:{q_month})"
    if re.search(pat1, head, re.IGNORECASE):
        return True
    pat2 = (
        rf"31[/\-]0?3[/\-]{expected_year}|30[/\-]0?6[/\-]{expected_year}|"
        rf"30[/\-]0?9[/\-]{expected_year}|31[/\-]12[/\-]{expected_year}|"
        rf"{expected_year}[/\-]0?[369][/\-](?:30|31)|{expected_year}[/\-]12[/\-]31"
    )
    return bool(re.search(pat2, head))


def split_pages(raw_text: str) -> list[str]:
    norm = normalize_text(raw_text)
    pages = re.split(r"=== PAGE \d+ \[(?:TEXT|OCR)\] ===", norm)
    return [p.strip() for p in pages if p.strip()]


def _filter_consolidated_preference(pages: list[str]) -> list[str]:
    """
    Consolidated Financial Statements (IFRS) only:
    - If Consolidated pages exist, keep only Consolidated pages.
    - If the PDF is explicitly Standalone / Non-Consolidated only, return [] so it is skipped.
    """
    cons = [
        p for p in pages
        if re.search(r"\bconsolidat|المجمعه|المجمع", norm_ar_letters(p), re.IGNORECASE)
        and not re.search(r"non[\s\-]*consolidat|\bseparate\b|\bstandalone\b|غير\s+مجمعه|المستقله", norm_ar_letters(p), re.IGNORECASE)
    ]
    if cons:
        return cons
    non_standalone = [
        p for p in pages
        if not re.search(r"non[\s\-]*consolidat|\bseparate\b|\bstandalone\b|غير\s+مجمعه|المستقله", norm_ar_letters(p), re.IGNORECASE)
    ]
    return non_standalone


_NON_STATEMENT_PAGE_RE = re.compile(
    r"table\s*of\s*contents|المحتويات|\bالفهرس\b|notes\s*to\s*the|we\s+have\s+(?:reviewed|audited|carried\s+out)|scope\s+of\s+limited\s+review|"
    r"basis\s+for\s+(?:qualified|conclusion)|independent\s+auditor|"
    r"تقرير\s*(?:مراقب\s*الحسابات|(?:ال)?فحص\s*(?:ال)?محدود)(?!\s*[\"\u00AB]?\s*(?:مرفق|عليه|معها))|"
    r"بالمخالف[هة]|يتعين\s*(?:اتخاذ|اجراء|متابع[هة]|مو[ا]فاتنا)|الاستنتاج\s*المتحفظ|وفي\s*ضوء\s*فحصنا|عقد\s*اتفاق|"
    r"الايضاحات\s*(?:المتمم[هة]|المنمم[هة])(?:\s+للقوائم)?|الايضلحات\s*المتمم[هة]|"
    r"ملخص\s*(?:لل)?سياسات|السياسات\s*المحاسبي[هة]\s*(?:الهام[هة]|المطبق[هة])|الارتباطات\s*الراسمالي[هة]|معيار\s*المحاسب[هة]\s*المصري",
    re.IGNORECASE,
)


def find_bs_pages(pages: list[str]) -> list[str]:
    bs = []
    for p in pages:
        pn = norm_ar_letters(p)
        has_bs_header = re.search(
            r"finan[ci1l]+a[l1][\s._]*pos[i1l]+t[i1l]+on|balance[\s._]*sheet|[قف]ا[ئنىي]م[هة]\s*المركز\s*المال|"
            r"[قف]لم[هة]\s*ال[مع]ركز\s*الم[ال]*[يى]|لمب[هة]\s*الركز\s*الم[لي]+|فقم[هة]\s*لركز\s*لس[لي]+",
            pn,
            re.IGNORECASE,
        )
        has_bs_body = bool(
            re.search(r"(?:اجم[ال]*[يي]|مجمو[ع]?|اج[مع]ا[لئ][يي]?)\s*(?:الاصول|الاممول)", pn)
            and re.search(r"(?:مجمو[ع]?|اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|إمل|ادل)\s*(?:ح[قك]وق\s*الملكيه|حلوى\s*الملك[هة]|الالتز[ا]?مات|الالئزام[اتك]|لرامك)", pn)
        ) or bool(
            re.search(r"الاصول\s*(?:الثابت|غير\s*المتداول[هة]|المتداول[هة])", pn)
            and re.search(r"(?:قروض|فررص)\s*من\s*(?:البنوك|اليئوك)|اقساط\s*قروض", pn)
            and sum(c.isdigit() for c in p) > 100
        )
        has_cont_liab = bool(
            re.search(r"تابع\s*[-–]?\s*[قف]ا[ئنىي]م[هة]\s*المركز\s*المال", pn)
            or (
                re.search(r"(?:الالتز[ا]?|ام)ات\s*(?:[غع]ير\s*)?المتدا[\sول]*[هة]?", pn)
                and re.search(r"مخصصات|[قك]روض|فررص|دائنون|موردون|مرردون|مجمو[ع]?\s*(?:الالتز[ا]?مات|ح[قك]وق\s*الملكيه)", pn)
            )
        )
        is_bs_cand = bool(has_bs_header or has_bs_body or has_cont_liab)
        if _NON_STATEMENT_PAGE_RE.search(pn) and not (has_bs_body or has_cont_liab):
            continue
        if is_bs_cand:
            bs.append(p)
    return _filter_consolidated_preference(bs)


def find_is_pages(pages: list[str]) -> list[str]:
    is_list = []
    for p in pages:
        pn = norm_ar_letters(p)
        if _NON_STATEMENT_PAGE_RE.search(pn) or re.search(
            r"statement\s*of\s*(?:other\s*)?comprehensive\s*income|قائمه\s*الدخل\s*الشامل|فروق\s*العمل[هة]\s*الناتج[هة]|اجمالي\s*الدخل\s*الشامل|"
            r"statement\s*of\s*changes\s*in|statement\s*of\s*cash\s*flows|قائمه\s*التدفقات",
            pn,
            re.IGNORECASE,
        ):
            continue
        has_is_header = re.search(
            r"(?:consolidated|interim|condensed)?\s*(?:statement\s*of\s*(?:consolidated\s*)?(?:income|profit\s*or\s*loss)|income\s*statement)|"
            r"[قف]ا[ئنىي]م[هة]\s*(?:الدخل|الارباح\s*(?:او|و)\s*الخسا[ئىي]ر)",
            pn,
            re.IGNORECASE,
        )
        has_is_body = bool(
            re.search(r"(?:صا?ف[يي]|اج[مع]ا[لئ][يي]?)\s*(?:المبيعات|ا[ي ]*رادات\s*النش[اطظ]+)|الم[بي]{1,3}عات/\s*ال[ا\s]*[ي ]*ر\s*ادات", pn)
            and re.search(r"تكلف[هة]\s*(?:المبيعات|الايرادات|النش[اطظ]+)|مجمل\s*الرب[حج]", pn)
        )
        if has_is_header or has_is_body:
            is_list.append(p)
    return _filter_consolidated_preference(is_list)


def match_line_value(lines: list[str], patterns: list[str], col_idx: int = 0, min_abs: float = 100) -> float | None:
    for line in lines:
        ln_norm = norm_ar_letters(line)
        for pat in patterns:
            if re.search(pat, ln_norm, re.IGNORECASE):
                nums = extract_row_numbers(line)
                if nums and (col_idx < len(nums) if col_idx >= 0 else abs(col_idx) <= len(nums)):
                    val = nums[col_idx]
                    if min_abs > 0 and val != 0 and abs(val) < min_abs:
                        continue
                    return val
    return None


def _detect_bs_col_idx(bs_lines: list[str], raw_text: str, year: int) -> int:
    """
    Identify column index of `year` on the Balance Sheet (typically 0 on WinRT RTL/English LTR,
    or last numeric column on Arabic [TEXT] LTR where prior year is left and current year is right).
    """
    head = _collapse_ocr_years(" ".join(norm_ar_letters(ln) for ln in bs_lines[:14]))
    m_cur = re.search(rf"\b{year}\b", head)
    m_prev = re.search(rf"\b{year - 1}\b", head)
    if m_cur and m_prev:
        if m_prev.start() < m_cur.start():
            # Prior year printed BEFORE current year -> current year is rightmost (-1)!
            return -1
        return 0
    return 0


def _detect_is_columns(is_lines: list[str], year: int, quarter: str) -> tuple[int, int | None]:
    """
    Determine `(cur_col_idx, comp_col_idx)` for 3M standalone (Q1-Q3) or 12M FY (Q4),
    supporting 2-column statements as well as both English (duration-grouped) and
    Arabic (year-grouped) 4-column Q2/Q3 statements.
    """
    header_block = _collapse_ocr_years(norm_ar_letters(" ".join(is_lines[:16])))
    if quarter in ("Q1", "Q4"):
        m_cur = re.search(rf"\b{year}\b", header_block)
        m_prev = re.search(rf"\b{year - 1}\b", header_block)
        if m_cur and m_prev and m_prev.start() < m_cur.start():
            return -1, 0
        return 0, 1

    # Q2 / Q3 4-column detection
    # English style: "Six months 2024 | 2023 | Three months 2024 | 2023" -> cur=2, comp=3
    if re.search(r"(?:six|nine)\s+months.*?(?:three)\s+months", header_block, re.IGNORECASE):
        return 2, 3

    # Arabic 4-column (e.g. "من 2019/1/1 ... | من 2019/4/1 ... | من 2018/1/1 ... | من 2018/4/1 ...")
    # Tolerate OCR'd header years (e.g. 2019 -> 1019, 2018/7/1 -> 202876, or glued dates like 201811 / 201761)
    rows_4 = sum(1 for ln in is_lines if len(extract_row_numbers(ln)) >= 4)
    yr_cur_ocr = rf"(?:{year}|1{str(year)[1:]})"
    has_ar_3m_start = bool(re.search(rf"{yr_cur_ocr}[/\-]0?[47][/\-]0?1|0?1[/\-]0?[47][/\-]{yr_cur_ocr}", header_block))
    has_ar_ytd_start = bool(re.search(rf"{yr_cur_ocr}[/\-]0?1[/\-]0?1|0?1[/\-]0?1[/\-]{yr_cur_ocr}", header_block))
    has_ar_date_kw = bool(re.search(r"من\s+\d|حتى\s+\d|جنيه\s+مصري|\d\s+(?:من|ن|هن|حتي|حتى)", header_block))
    has_prev_yr = bool(re.search(rf"(?<!\d)(?:{year - 1}|1{str(year - 1)[1:]})", header_block))
    if (has_ar_3m_start and has_ar_ytd_start) or (rows_4 >= 2 and (has_ar_3m_start or (has_ar_date_kw and (has_ar_ytd_start or has_prev_yr)))):
        m_cur_3m = re.search(rf"{yr_cur_ocr}[/\-]0?[47][/\-]0?1|0?1[/\-]0?[47][/\-]{yr_cur_ocr}", header_block)
        m_prev = re.search(rf"(?<!\d)(?:{year - 1}|1{str(year - 1)[1:]})", header_block)
        m_cur_ytd = re.search(rf"{yr_cur_ocr}[/\-]0?1[/\-]0?1|0?1[/\-]0?1[/\-]{yr_cur_ocr}|(?<!\d){yr_cur_ocr}", header_block)
        if m_prev and m_cur_ytd:
            if m_prev.start() < m_cur_ytd.start():
                return -2, 0
            return 1, -1
        if m_cur_3m and m_prev and m_cur_3m.start() < m_prev.start():
            return 1, -1
        return 1, -1

    if re.search(r"1/1/20\d{2}.*?(?:1/4/20\d{2}|1/7/20\d{2})", header_block):
        return 2, 3

    # Default for 2-col Q2/Q3 (e.g. June-FY Misr Hotels where Sep 30 is Q1 YTD=3M)
    m_cur = re.search(rf"\b{year}\b", header_block)
    m_prev = re.search(rf"\b{year - 1}\b", header_block)
    if m_cur and m_prev and m_prev.start() < m_cur.start():
        return -1, 0
    return 0, 1


def _split_bs_sections(bs_lines: list[str]):
    """
    Splits Balance Sheet lines into `(non_current_liab_lines, current_liab_lines)`.
    Handles Arabic Alef-hamza variants, Current-before-Non-Current order,
    and continuation pages ('تابع - قائمة المركز المالي').
    """
    non_curr = []
    curr = []
    section = None

    for ln in bs_lines:
        low = norm_ar_letters(ln.lower())
        nums = extract_row_numbers(ln)

        # Continuation page or top section markers without numbers
        if re.search(r"\bnon[\s\-—–]*current\s+liabilit|(?:الالتز[ا]?|ام)ات\s*[|\s]*[غع]ير\s*المتدا[\sول]*[هة]?", low):
            if nums and re.search(r"^(?:total|lotal|tota1|اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجمو[ع]?)\b", low):
                if section == "non_curr":
                    section = None
                continue
            section = "non_curr"
            continue

        if re.search(r"\bcurrent\s+liabilit|(?:الالتز[ا]?|ام)ات\s*[|\s]*المتدا[\sول]*[هة]?", low):
            if nums and re.search(r"^(?:total|lotal|tota1|اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجمو[ع]?)\b", low):
                if section == "curr":
                    section = None
                continue
            # Do not flip non_curr -> curr right after Total Equity if 'غير' dropped from 'امات | المتدا لة'
            if section == "non_curr" and not non_curr and "التز" not in low:
                continue
            section = "curr"
            continue

        if not nums:
            if re.match(r"^(?:liabilit|lisbilit|uabilit|الالتز[ا]?مات)\b", low):
                section = "non_curr"
                continue
            if re.search(r"^(?:shareholders|equity|assets|ح[قك]وق\s*الملكيه|الاصول)\b", low):
                section = None
                continue

        if section == "non_curr":
            if re.search(r"(?:total|lotal|tota1|اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجموع)\s+(?:non[\s\-—–]*current\s+liabilit|الالتز[ا]?مات\s+[غع]ير\s+المتداوله)", low) and nums:
                section = None
                continue
            if re.search(r"(?:total|اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجموع)\s+(?:liabilit|الالتز[ا]?مات|ح[قك]وق\s*الملكيه)", low):
                section = None
                continue
            non_curr.append(ln)
        elif section == "curr":
            if re.search(r"(?:total|lotal|tota1|اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجموع)\s+(?:current\s+liabilit|الالتز[ا]?مات\s+المتداوله)", low) and nums:
                section = None
                continue
            if re.search(r"(?:total|اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجموع)\s+(?:liabilit|الالتز[ا]?مات|ح[قك]وق\s*الملكيه)", low):
                section = None
                continue
            curr.append(ln)
        elif re.search(r"(?:total\s+equity\b(?!\s+and)|(?:اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجموع)\s+ح[قك]وق\s+الملكيه\b(?!\s+و))", low) and nums:
            section = "non_curr"

    return non_curr, curr


def _sum_matching_lines(lines: list[str], patterns: list[str], col_idx: int = 0, exclude_patterns: list[str] | None = None) -> float | None:
    total = 0.0
    matched_any = False
    for line in lines:
        ln_norm = norm_ar_letters(line)
        if exclude_patterns and any(re.search(ep, ln_norm, re.IGNORECASE) for ep in exclude_patterns):
            continue
        for pat in patterns:
            if re.search(pat, ln_norm, re.IGNORECASE):
                nums = extract_row_numbers(line)
                if nums and (col_idx < len(nums) if col_idx >= 0 else abs(col_idx) <= len(nums)):
                    total += nums[col_idx]
                    matched_any = True
                break
    return total if matched_any else None


# Normalized (Alef/Ya unified) Arabic + English debt & provisions patterns
CURR_DEBT_PATTERNS = [
    r"loans\s+and\s+bor[row]+ings",
    r"short[\s\-]*term\s+(?:loans?|borrowings?|debt)",
    r"current\s+portion\s+of\s+(?:long[\s\-]*term\s+)?(?:loans?|borrowings?|debt|lease)",
    r"banks?\s+(?:facilities|overdraft)|bank\s+overdraft",
    r"credit\s+(?:banks|facilities)",
    r"short[\s\-]*term\s+lease\s+liabilit|current\s+lease\s+liabilit|\blease\s+liabilit",
    r"^loans?\b|^borrowings?\b",
    r"^provisions?\b|provisions?\s*\|",
    r"بنوك\s*سحب\s*عل[يى]\s*المكشوف",
    r"[قك]روض\s*(?:من\s*البنوك\s*)?قصيره\s*الاجل",
    r"[قك]روض\s*متوسطه\s*الاجل\s*(?:من\s*البنوك)?",
    r"(?:الجزء\s*(?:الجاري|المتداول|المستحق(?:\s*خلال\s*الس[نئ][هة]\s*التال[يى][هة])?)|اقساط\s*[قك]روض).*?(?:[قك]روض|طويل[هة]\s*الاجل|خلال\s*الس[نئ][هة]|خلال\s*العام)",
    r"خلال\s*الس[نئ][هة]\s*التال[يى][هة].*?(?:[قك]روض|طويل[هة]\s*الاجل)",
    r"[قك]روض\s*(?:من\s*البنوك\s*)?قصير[هة]\s*الاجل",
    r"[قك]روض\s*متوسط[هة]\s*الاجل",
    r"[قك]رض\s*مشترك",
    r"تسهيلات\s*ائتمانيه",
    r"بنوك\s*دائنه",
    r"مخصص\s*الاحلال\s*والتجديد|^مخصصات\b|مخصصات\s*\|",
    r"التز[ا]?مات\s*(?:عقود\s*)?ت[ا]?جير|التز[ا]?مات\s*عقود\s*ايجار",
    r"نظام\s*حوافز\s*العاملين",
]

NON_CURR_DEBT_PATTERNS = [
    r"loans\s+and\s+bor[row]+ings",
    r"non[\s\-]*current\s+portion\s+of\s+(?:loans?|borrowings?|debt)",
    r"long[\s\-]*term\s+loans?",
    r"^loans?\b|^borrowings?\b",
    r"long[\s\-]*term\s+lease\s+liabilit|lease\s+liabilit",
    r"[قك]روض\s*(?:من\s*البنوك\s*)?طوي[لذ][هة]\s*الاجل",
    r"الجزء\s*[غع]ير\s*المتداول\s*من\s*ال[قك]روض",
    r"[قك]رض\s*مشترك",
    r"التز[ا]?مات\s*(?:عقود\s*)?ت[ا]?جير|التز[ا]?مات\s*عقود\s*ايجار",
]

EXCLUDE_DEBT_PATTERNS = [
    r"ضريبي[هة]|deferred\s+tax|ايرادات\s*مؤجله|deferred\s+revenue",
    r"مخصص\s*اهلاك|مخصص\s*اضمحلال|provision\s+for\s+impairment",
]


def parse_period(raw_text: str, year: int, quarter: str) -> dict:
    pages = split_pages(raw_text)
    bs_pages = find_bs_pages(pages)
    is_pages = find_is_pages(pages)

    bs_text = "\n".join(bs_pages)
    is_text = "\n".join(is_pages)

    mult = detect_unit_multiplier(bs_text + "\n" + is_text)
    currency = detect_currency(bs_text + "\n" + is_text)
    first_pages_text = "\n".join(pages[:8])
    date_ok = detect_period_year_in_pdf(first_pages_text + "\n" + bs_text[:2000] + "\n" + is_text[:2000], year, quarter)

    bs_lines = [ln.strip() for ln in bs_text.splitlines() if ln.strip()]
    is_lines = [ln.strip() for ln in is_text.splitlines() if ln.strip()]

    bs_col = _detect_bs_col_idx(bs_lines, raw_text, year)

    # --- Balance Sheet (Consolidated IFRS: STD = Total Current Liabilities, LTD = Total Non-Current Liabilities) ---
    bs_min = 1000 if mult == 1 else 1

    tot_curr_liab = match_line_value(bs_lines, [
        r"(?:total|lotal|tota1)\s+current\s+liabilit",
        r"^current\s+liabilit(?:ies|ics)\s*\|",
        r"(?:اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجموع)\s+(?:الالتز[ا]?مات|الإلتزامات)\s+المتدا[ول]+[هة]?",
    ], col_idx=bs_col, min_abs=bs_min)

    tot_non_curr_liab = match_line_value(bs_lines, [
        r"(?:total|lotal|tota1)\s+non[\s\-—–]*current\s+liabilit",
        r"^non[\s\-—–]*current\s+liabilit(?:ies|ics)\s*\|",
        r"(?:اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجموع)\s+(?:الالتز[ا]?مات|الإلتزامات)\s+[غع]ير\s+المتدا[ول]+[هة]?",
    ], col_idx=bs_col, min_abs=bs_min)

    tl = match_line_value(bs_lines, [
        r"^total\s+liabilit(?:ies|ics)\b",
        r"total\s+liabilit(?:ies|ics)\s*\|",
        r"(?:اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجموع)\s+الالتز[ا]?مات\s*(?:\||$)",
    ], col_idx=bs_col, min_abs=bs_min)

    std = tot_curr_liab
    ltd = tot_non_curr_liab
    if std is None and tl is not None and ltd is not None:
        std = max(0.0, tl - ltd)
    if ltd is None and tl is not None and std is not None:
        ltd = max(0.0, tl - std)

    ta_asset_val = match_line_value(bs_lines, [
        r"total\s*asse[tl]?s",
        r"(?:اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجموع)\s*الاصول\b(?!\s*(?:[غع]ير\s*)?الم[تك]ا[ود]ل*|\s*[غع]ير)",
        r"^الاصول\s*\|",
    ], col_idx=bs_col, min_abs=bs_min)
    ta_eql_val = match_line_value(bs_lines, [
        r"total\s*(?:equity\s*and\s*liabilit|liabilit[a-z\s]*equity)",
        r"(?:اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجموع)\s*(?:ح[قك]وق\s*الملكيه\s*والالتز[ا]?مات|الالتز[ا]?مات\s*وح[قك]وق\s*الملكيه)",
    ], col_idx=bs_col, min_abs=bs_min)

    eq = match_line_value(bs_lines, [
        r"^total\s+equ[i1l]ty\b(?!\s+and\s+liabilit)",
        r"total\s+equ[i1l]ty\s*\|",
        r"total\s+shareholders\'?\s+equ[i1l]ty",
        r"(?:اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجموع)\s*ح[قك]وق\s*الملكيه\b(?!\s+و)(?!\s+لمساهمي)",
    ], col_idx=bs_col, min_abs=bs_min)

    ta = ta_asset_val if (ta_asset_val is not None and (eq is None or ta_asset_val >= eq)) else (ta_eql_val if ta_eql_val is not None else ta_asset_val)
    if eq is not None and ta is not None and ta < eq:
        if ta_asset_val is not None and ta_asset_val >= eq:
            ta = ta_asset_val
        elif ta_eql_val is not None and ta_eql_val >= eq:
            ta = ta_eql_val

    if tl is None and tot_curr_liab is not None and tot_non_curr_liab is not None:
        tl = tot_curr_liab + tot_non_curr_liab
    if eq is None and ta is not None and tl is not None:
        eq = ta - tl
    if (tl is None or tl < 0) and ta is not None and eq is not None and ta >= eq:
        tl = ta - eq

    # --- Income Statement ---
    is_col_idx, comp_col_idx = _detect_is_columns(is_lines, year, quarter)
    rev_patterns = [
        r"net\s+revenue",
        r"net\s+sales",
        r"operational\s+revenues?",
        r"^total\s+revenues?\b",
        r"^revenues?\b",
        r"^sales\b",
        r"(?:صا?ف[يي]|اج[مع]ا[لئ][يي]?)\s*(?:ا[ي ]*رادات\s*النش[اطظ]+|المبيعات)",
        r"الم[بي]{1,3}عات[/\\]\s*ال[ا\s]*[ي ]*ر\s*ادات",
        r"^المبيعات\b",
        r"ا[ي ]*رادات\s*النش[اطظ]+",
    ]
    ni_patterns = [
        r"net\s*profits?\s*for\s*the\s*(?:period|year)(?!\s*(?:before\s*tax|from\s*continuing))",
        r"net\s*profits?\s*after\s*(?:income\s*)?tax",
        r"net\s*income\s*for\s*the\s*(?:period|year)(?!\s*(?:before\s*tax|from\s*continuing))",
        r"profit\s*for\s*the\s*(?:period|year)\s*after\s*tax",
        r"profit\s*for\s*the\s*(?:period|year)(?!\s*(?:before\s*tax|from\s*continuing))",
        r"^(?!.*(?:نصيب\s*السهم|per\s*share|العم[لني]+ات\s*المستمر|مجم[ع]?|شامل)).*(?:صا?ف[يي]\s*)?(?:ا?ربا[حج]|ر?ب[حج]|ريع)\s*(?:الف[تئ]ر[هة]|الس[نئ][هة]|العام)(?!\s*(?:قبل\s*الضرائب|من\s*العم[لني]+ات))",
        r"^(?!.*(?:نصيب\s*السهم|per\s*share|العم[لني]+ات\s*المستمر)).*صا?ف[يي]\s*ربح\s*(?:الف[تئ]ر[هة]|الس[نئ][هة]|العام)\s*بعد\s*ضرا[ئىي]ب",
        r"^(?!.*(?:نصيب\s*السهم|per\s*share|العم[لني]+ات\s*المستمر)).*(?:صا?ف[يي]\s*)?(?:الربح|ربح)\s*بعد\s*ضريب[هة]\s*الدخل",
    ]
    ebit_patterns = [
        r"profit\s*(?:\(loss\)\s*)?from\s*operations",
        r"\boperating\s*profits?(?:\s*\(loss\))?\b",
        r"\boperating\s*income(?:\s*\(loss\))?\b",
        r"\bEBIT\b",
        r"نتائج\s*انشطه\s*التشغيل",
        r"الارباح\s*الناتجه\s*من\s*التشغيل",
        r"صا?ف[يي]\s*ا?ربا[حج]\s*النش[اطظ]+",
        r"ارباح\s*التشغيل",
        r"ربح\s*(?:التشغيل|النش[اطظ]+)",
    ]
    cogs_patterns = [
        r"cost\s+of\s+(?:revenue|sales|goods\s+sold)|operational\s+costs?",
        r"(?:تكلفه|تكنفه)\s+(?:الايرادات|المبيعات|النشاط|الحصول)",
    ]
    gp_patterns = [r"gross\s+profit", r"مجمل\s*ا?لر[بم][حج]"]

    def _compute_ebit(col_idx: int, rev_val, gp_val, cogs_raw, ni_raw) -> tuple[int | None, str | None, str | None]:
        """Extract explicit Operating profit / EBIT, or compute via Revenue-COGS-OpEx then NI+Interest+Tax."""
        exp_ebit = match_line_value(is_lines, ebit_patterns, col_idx=col_idx)
        if exp_ebit is not None:
            return round(exp_ebit * mult), None, "EBIT explicit (Operating profit)"

        sga_sell = match_line_value(
            is_lines,
            [r"selling\s+and\s+(?:marketing|distribution)", r"مصروفات\s*(?:البيع|بيعيه|التسويق)"],
            col_idx=col_idx,
        ) or 0
        sga_admin = match_line_value(
            is_lines,
            [r"general\s+and\s+administrative", r"(?:مصروفات\s*)?(?:اداري[هة]\s*و?ع[مو]*ومي[هة]|ع[مو]*ومي[هة]\s*و?اداري[هة])"],
            col_idx=col_idx,
        ) or 0
        opex_combined = 0
        if sga_sell == 0 and sga_admin == 0:
            opex_combined = match_line_value(
                is_lines,
                [
                    r"selling,?\s*general\s+and\s+administrative",
                    r"^(?:total\s+)?operating\s+expenses?\b",
                    r"(?:اجمالي\s*)?(?:مصروفات|مصاريف)\s*(?:التشغيل|تشغيليه)",
                    r"مصروفات\s*بيعيه\s*و?اداري[هة]",
                ],
                col_idx=col_idx,
            ) or 0
        opex_raw = abs(sga_sell) + abs(sga_admin) + abs(opex_combined)

        if rev_val is not None and cogs_raw is not None and opex_raw != 0:
            rev_v = round(rev_val * mult)
            cogs_v = round(abs(cogs_raw) * mult)
            opex_v = round(opex_raw * mult)
            return (
                rev_v - cogs_v - opex_v,
                f"={rev_v}-{cogs_v}-{opex_v}",
                "EBIT calculated (=Revenue - COGS - Operating expense)",
            )
        if gp_val is not None and opex_raw != 0:
            gp_v = round(gp_val * mult)
            opex_v = round(opex_raw * mult)
            return (
                gp_v - opex_v,
                f"={gp_v}-{opex_v}",
                "EBIT calculated (=Gross Profit - Operating expense)",
            )

        fin_exp = match_line_value(
            is_lines,
            [
                r"finance\s+(?:cost|expense)",
                r"financing\s+(?:cost|expense)",
                r"interest\s+expense",
                r"borrowing\s+costs?",
                r"(?:مصروفات|مصاريف)\s+تمويليه",
                r"تكاليف\s+(?:التمويل|تمويل)",
                r"فوائد\s+مدين[هة]?",
            ],
            col_idx=col_idx,
        ) or 0
        inc_tax = match_line_value(
            is_lines,
            [r"income\s+tax", r"ضرائب\s+الدخل|(?:مصروف|صروف)\s+ضريب[هة]\s+الدخل"],
            col_idx=col_idx,
        ) or 0
        if ni_raw is not None:
            ni_v = round(ni_raw * mult)
            fin_v = round(abs(fin_exp) * mult)
            tax_v = round(abs(inc_tax) * mult)
            return (
                ni_v + fin_v + tax_v,
                f"={ni_v}+{fin_v}+{tax_v}",
                "EBIT calculated (=Net income + interest expense + income tax)",
            )
        return None, None, None

    net_sales = match_line_value(is_lines, rev_patterns, col_idx=is_col_idx, min_abs=1000)
    net_income = match_line_value(is_lines, ni_patterns, col_idx=is_col_idx)
    ebt = match_line_value(is_lines, [r"profit\s*before\s*(?:income\s*)?tax", r"الار[بي]ا[حج]\s*قبل\s*الضريب[هة]", r"الارياع\s*(?:قبل|فبز)\s*الضري[بي][هة]"], col_idx=is_col_idx)
    tax_v = match_line_value(is_lines, [r"income\s*tax", r"(?:مصروف|صروف)\s*ضري[بي][هة]\s*الدخل|ضرا[ئى]ب\s*الدخل"], col_idx=is_col_idx)
    disc_v = match_line_value(is_lines, [r"discontinued\s*operat", r"العم[لني]+ات\s*(?:[غع]ير|غير)\s*المستمر"], col_idx=is_col_idx) or 0
    if ebt is not None and tax_v is not None and ebt > 0 and (ebt - abs(tax_v)) > 0:
        if net_income is None or abs(net_income) < 0.25 * (ebt - abs(tax_v)):
            # Recover missing or OCR-truncated leading digits on bottom-line Net Income
            net_income = ebt - abs(tax_v)

    gross_p = match_line_value(is_lines, gp_patterns, col_idx=is_col_idx)
    cogs = match_line_value(is_lines, cogs_patterns, col_idx=is_col_idx)
    if gross_p is not None and cogs is not None and gross_p > 0 and abs(cogs) > 0:
        if net_sales is None or net_sales < gross_p * 0.90:
            net_sales = gross_p + abs(cogs)

    ebit_val, ebit_formula, ebit_note = _compute_ebit(is_col_idx, net_sales, gross_p, cogs, net_income)

    # Comparative 3M IS extraction for Q1, Q2, AND Q3 (e.g. MPRC 2018-Q2 recovered from 2019-Q2!)
    comp_is = None
    if quarter in ("Q1", "Q2", "Q3") and comp_col_idx is not None:
        c_sales = match_line_value(is_lines, rev_patterns, col_idx=comp_col_idx, min_abs=1000)
        c_ni = match_line_value(is_lines, ni_patterns, col_idx=comp_col_idx)
        c_gp = match_line_value(is_lines, gp_patterns, col_idx=comp_col_idx)
        c_cogs = match_line_value(is_lines, cogs_patterns, col_idx=comp_col_idx)
        c_ebit_val, _, _ = _compute_ebit(comp_col_idx, c_sales, c_gp, c_cogs, c_ni)
        if c_sales is not None and c_ni is not None:
            comp_is = {
                "net_sales": round(c_sales * mult),
                "net_income": round(c_ni * mult),
                "ebit": c_ebit_val,
            }

    notes = []
    if currency != "EGP":
        notes.append(f"Currency: {currency}")
    if not date_ok:
        notes.append("WARNING: PDF date does not match expected period")
    if quarter in ("Q1", "Q2", "Q3"):
        notes.append("3M standalone")
    elif quarter == "Q4":
        notes.append("FY cumulative (not subtracted)")
    if std is not None or ltd is not None:
        notes.append("Consolidated (IFRS); STD = Total Current Liabilities; LTD = Total Non-Current Liabilities")
    if ebit_note:
        notes.append(ebit_note)

    return {
        "year": year,
        "quarter": quarter,
        "period": f"{year}-{quarter}",
        "date_ok": date_ok,
        "currency": currency,
        "std": round(std * mult) if std is not None else None,
        "ltd": round(ltd * mult) if ltd is not None else None,
        "total_assets": round(ta * mult) if ta is not None else None,
        "total_liabilities": round(tl * mult) if tl is not None else None,
        "total_equity": round(eq * mult) if eq is not None else None,
        "net_income": round(net_income * mult) if net_income is not None else None,
        "ebit": round(ebit_val) if ebit_val is not None else None,
        "ebit_formula": ebit_formula,
        "net_sales": round(net_sales * mult) if net_sales is not None else None,
        "comp_is": comp_is,
        "notes": "; ".join(notes),
    }


def extract_cur_debt_supplement_from_pdf_text(
    raw_text: str,
    year: int,
    expected_ta: float | None = None,
    expected_tl: float | None = None,
) -> dict | None:
    """
    Surgically check BS Current Liabilities from an extracted PDF when Mubasher JSON left
    ST debt / CurLT blank. Verifies `date_ok` & `Total Assets` / `Total Liabilities` (~2% tolerance)
    first so a Standalone PDF is never mixed onto Consolidated figures.
    """
    pages = split_pages(raw_text)
    bs_pages = find_bs_pages(pages)
    if not bs_pages:
        return None
    bs_text = "\n".join(bs_pages)
    mult = detect_unit_multiplier(bs_text)
    bs_lines = [ln.strip() for ln in bs_text.splitlines() if ln.strip()]
    bs_col = _detect_bs_col_idx(bs_lines, raw_text, year)
    bs_min = 1000 if mult == 1 else 1

    ta_pats = [
        r"total\s*asse[tl]?s",
        r"total\s*(?:equity\s*and\s*liabilit|liabilit[a-z\s]*equity)",
        r"(?:اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجمو[ع]?)\s*الاصول\b(?!\s*(?:[غع]ير\s*)?الم[تك]ا[ود]ل*|\s*[غع]ير)",
        r"(?:اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجمو[ع]?)\s*(?:ح[قك]وق\s*الملكيه\s*والالتز[ا]?مات|الالتز[ا]?مات\s*وح[قك]وق\s*الملكيه)",
    ]
    tl_pats = [
        r"^total\s+liabilit(?:ies|ics)\b",
        r"total\s+liabilit(?:ies|ics)\s*\|",
        r"(?:اجم[ال]*[يي]|اج[مع]ا[لئ][يي]?|مجمو[ع]?)\s*(?:الالتز[ا]?مات|الإلتزامات)\s*(?:\||$)",
    ]
    ta_cands = []
    tl_cands = []
    for line in bs_lines:
        ln_norm = norm_ar_letters(line)
        nums = extract_row_numbers(line)
        if not nums or not (bs_col < len(nums) if bs_col >= 0 else abs(bs_col) <= len(nums)):
            continue
        v = round(nums[bs_col] * mult)
        if abs(v) < bs_min:
            continue
        if any(re.search(p, ln_norm, re.IGNORECASE) for p in ta_pats):
            ta_cands.append(v)
        elif any(re.search(p, ln_norm, re.IGNORECASE) for p in tl_pats):
            tl_cands.append(v)

    ta_ok = expected_ta is not None and any(
        abs(v - expected_ta) <= max(10000.0, 0.02 * abs(expected_ta)) for v in ta_cands
    )
    tl_ok = expected_tl is not None and any(
        abs(v - expected_tl) <= max(10000.0, 0.02 * abs(expected_tl)) for v in tl_cands
    )
    if expected_ta is not None or expected_tl is not None:
        if (ta_cands or tl_cands) and not (ta_ok or tl_ok):
            return None  # Standalone vs Consolidated mismatch or wrong period -> skip!

    _, curr_lines = _split_bs_sections(bs_lines)
    if not curr_lines:
        return None

    # Sum ONLY current borrowings / current portion of LT loans / leases (excluding provisions!)
    cur_debt_only_patterns = [p for p in CURR_DEBT_PATTERNS if "مخصص" not in p and "provision" not in p and "حوافز" not in p]
    cur_borrowings = _sum_matching_lines(curr_lines, cur_debt_only_patterns, col_idx=bs_col, exclude_patterns=EXCLUDE_DEBT_PATTERNS)
    if cur_borrowings is None or cur_borrowings <= 0:
        return None
    return {"cur_borrowings": round(cur_borrowings * mult)}
