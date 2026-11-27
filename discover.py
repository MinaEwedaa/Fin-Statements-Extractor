import re
import urllib.parse
import requests
from bs4 import BeautifulSoup
from mubasher_client import (
    create_mubasher_session,
    fetch_mubasher_reports_list,
    parse_mubasher_input,
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

CONSOLIDATED_RE = re.compile(
    r"consolidated\s+financial\s+statement|القوائم\s+المالية\s+المجمعة|المجمعة|مجمعة",
    re.IGNORECASE,
)
STANDALONE_RE = re.compile(
    r"standalone\s+financial\s+statement|non[\s\-]*consolidat|separate|"
    r"القوائم\s+المالية\s+المستقلة|المستقلة|مستقلة|غير\s+مجمعة",
    re.IGNORECASE,
)
EARNINGS_RE = re.compile(
    r"earnings\s+release|investor\s+relations\s+presentation|presentation|\bboard\b|assembly|governance|حوكمة",
    re.IGNORECASE,
)
STATEMENT_DOC_RE = re.compile(
    r"financial\s*(?:statement|position)|income\s+statement|balance\s+sheet|\bFS\b|"
    r"القوائم\s+المالية|قوائم\s+مالية|المركز\s+المال[يى]|قائمة\s+الدخل|افصاح\s+المادة|المادة\s*\(?30\)?",
    re.IGNORECASE,
)

Q_PATTERNS = {
    "Q1": re.compile(
        r"(?:\b(?:1Q|Q1|3M|march|mar)\b|(?<!\d)31[-_/\s]+0?3[-_/\s]+20\d{2}|20\d{2}[-_/\s]+0?3[-_/\s]+31|مارس)",
        re.IGNORECASE,
    ),
    "Q2": re.compile(
        r"(?:\b(?:2Q|Q2|1H|H1|6M|june|jun)\b|(?<!\d)30[-_/\s]+0?6[-_/\s]+20\d{2}|20\d{2}[-_/\s]+0?6[-_/\s]+30|يوني[وة])",
        re.IGNORECASE,
    ),
    "Q3": re.compile(
        r"(?:\b(?:3Q|Q3|9M|september|sep|sept)\b|(?<!\d)30[-_/\s]+0?9[-_/\s]+20\d{2}|20\d{2}[-_/\s]+0?9[-_/\s]+30|سبتمبر)",
        re.IGNORECASE,
    ),
    "Q4": re.compile(
        r"(?:\b(?:4Q|Q4|FY|12M|annual|yearly|full\s+year|december|dec)\b|(?<!\d)31[-_/\s]+12[-_/\s]+20\d{2}|20\d{2}[-_/\s]+12[-_/\s]+31|ديسمبر|السنو[يى])",
        re.IGNORECASE,
    ),
}


def create_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9,ar;q=0.8",
    })
    return session


def _safe_get(session: requests.Session, url: str, timeout: int = 25) -> requests.Response:
    """GET with automatic SSL verify=False fallback for Egyptian IR certificates."""
    try:
        return session.get(url, timeout=timeout)
    except requests.exceptions.SSLError:
        requests.packages.urllib3.disable_warnings()
        return session.get(url, timeout=timeout, verify=False)


def _pub_month_expected_quarter(pub_year: int, pub_month: int, title_q: str | None) -> tuple[int, str] | None:
    """Infer true calendar period from filing publication month (resolves June-FY collisions)."""
    if pub_month in (4, 5, 6):
        return (pub_year, "Q1")
    if pub_month in (7, 8, 9):
        return (pub_year, "Q2")
    if pub_month in (10, 11, 12):
        return (pub_year, "Q3")
    if pub_month in (1, 2, 3):
        return (pub_year - 1, "Q4")
    return None


def discover_mubasher_candidates(
    source_url: str,
    years: list[int],
    preloaded_reports: list[dict] | None = None,
) -> dict[str, list[str]]:
    """
    Discover candidate PDF URLs per `YYYY-Q#` from Mubasher `profile/reports`.
    Preserves ordered lists of candidates so callers can fall back past date mismatches
    (e.g., June fiscal-year companies like Misr Hotels having two 'Q3 2024' filings).
    """
    origin, symbol = parse_mubasher_input(source_url)
    if not origin or not symbol:
        print(f"[Discover/Mubasher] Could not extract stock symbol from URL: {source_url}")
        return {}

    reports = preloaded_reports
    if reports is None:
        session = create_mubasher_session(origin)
        active_origin = getattr(session, "_mub_origin", origin)
        r_hdr = _safe_get(
            session,
            f"{active_origin}/api/v1/tadawuly/companyProfiles/symbol/{urllib.parse.quote(symbol)}/header",
            timeout=20,
        )
        cid = ((r_hdr.json() or {}).get("data") or {}).get("id")
        if not cid:
            print(f"[Discover/Mubasher] Company ID not found for symbol {symbol}")
            return {}
        reports = fetch_mubasher_reports_list(session, active_origin, cid)

    year_set = set(years)
    candidates_by_period: dict[str, list[tuple[int, str]]] = {}

    for rep in reports or []:
        title = (rep.get("title") or "").strip()
        file_url = (rep.get("file") or "").strip()
        date_str = (rep.get("date") or "").strip()
        if not file_url:
            continue

        # Parse publish date dd/mm/yyyy
        pub_year = pub_month = None
        dm = re.search(r"(\d{1,2})/(\d{1,2})/(20\d{2})", date_str)
        if dm:
            pub_month = int(dm.group(2))
            pub_year = int(dm.group(3))

        # Parse title year
        yr_m = re.search(r"\b(20\d{2})\b", title)
        yr = int(yr_m.group(1)) if yr_m else pub_year
        if not yr:
            continue

        # Parse title quarter
        q = None
        if re.search(r"\b(?:Q1|1Q)\b|الربع\s+الأول", title, re.IGNORECASE):
            q = "Q1"
        elif re.search(r"\b(?:Q2|2Q|H1|1H)\b|الربع\s+الثاني|النصف\s+الأول", title, re.IGNORECASE):
            q = "Q2"
        elif re.search(r"\b(?:Q3|3Q|9M)\b|الربع\s+الثالث|تسعة\s+أشهر", title, re.IGNORECASE):
            q = "Q3"
        elif re.search(r"\b(?:Q4|4Q|FY|Annual|Yearly|Full\s+Year)\b|الربع\s+الرابع|السنو[يى]|نهاية\s+العام", title, re.IGNORECASE):
            q = "Q4"
        if not q:
            continue

        base_score = 50
        if re.search(r"\bfinancials?\b|قوائم\s+مالية", title, re.IGNORECASE):
            base_score += 40
        if re.search(r"\bconsolidat|مجمعة", title, re.IGNORECASE) and not re.search(
            r"non[\s\-]*consolidat|غير\s+مجمعة", title, re.IGNORECASE
        ):
            base_score += 80
        if re.search(r"non[\s\-]*consolidat|standalone|separate|غير\s+مجمعة|مستقلة", title, re.IGNORECASE) and not re.search(
            r"(?<!non[\s\-])consolidat|مجمعة", title, re.IGNORECASE
        ):
            continue  # Consolidated (IFRS) only: skip standalone/non-consolidated filings
        if re.search(r"earnings\s+release|presentation|board|assembly", title, re.IGNORECASE):
            base_score -= 100
        if re.search(r"revised|amended|معدل", title, re.IGNORECASE):
            base_score += 10

        cal_inferred = _pub_month_expected_quarter(pub_year, pub_month, q) if (pub_year and pub_month) else None

        # Register under title's explicit period (boosting if publish month aligns with calendar quarter!)
        if yr in year_set:
            t_score = base_score
            if cal_inferred:
                if cal_inferred == (yr, q):
                    t_score += 60
                elif cal_inferred[0] == yr and cal_inferred[1] != q:
                    # Fiscal collision (e.g., May Q3 publication is actually Q1 calendar!)
                    t_score -= 40
            per = f"{yr}-{q}"
            candidates_by_period.setdefault(per, []).append((t_score, file_url))

        # ALSO register under publish-month calendar period if it differs (helps June-FY companies!)
        if cal_inferred and cal_inferred != (yr, q):
            cal_yr, cal_q = cal_inferred
            if cal_yr in year_set:
                c_score = base_score + 45
                per_cal = f"{cal_yr}-{cal_q}"
                candidates_by_period.setdefault(per_cal, []).append((c_score, file_url))

    ordered_results: dict[str, list[str]] = {}
    for per, cands in candidates_by_period.items():
        cands.sort(key=lambda x: x[0], reverse=True)
        seen_urls = set()
        uniq_urls = []
        for _sc, u in cands:
            if u not in seen_urls:
                seen_urls.add(u)
                uniq_urls.append(u)
        ordered_results[per] = uniq_urls
    return ordered_results


def discover_mubasher(source_url: str, years: list[int]) -> dict[str, str]:
    """Single-best URL mapping per period from Mubasher `profile/reports`."""
    cand_map = discover_mubasher_candidates(source_url, years)
    return {per: urls[0] for per, urls in cand_map.items() if urls}


def find_consolidated_pdfs(source_url: str, years: list[int] | None = None) -> dict[str, str]:
    """
    Discovers Consolidated Financial Statement PDF links from an IR URL or ticker.
    Returns: {"2023-Q1": "https://...pdf", ...}
    """
    if years is None:
        years = list(range(2018, 2026))

    # Direct PDF URL
    if source_url.lower().endswith(".pdf") or ".pdf?" in source_url.lower():
        clean_url = re.sub(r"[_\-/]", " ", source_url)
        inferred_yr = years[-1] if years else 2024
        inferred_q = "Q4"
        for yr in range(2018, 2027):
            if str(yr) in clean_url:
                inferred_yr = yr
                break
        for q, pat in Q_PATTERNS.items():
            if pat.search(clean_url):
                inferred_q = q
                break
        return {f"{inferred_yr}-{inferred_q}": source_url}

    # Adapter 0: Mubasher Info SPA or bare EGX ticker
    origin, symbol = parse_mubasher_input(source_url)
    if origin and symbol:
        found = discover_mubasher(source_url, years)
        if found:
            return found

    session = create_session()
    try:
        res = _safe_get(session, source_url, timeout=25)
        html = res.text
    except Exception as e:
        print(f"[Discover] Request failed for {source_url}: {e}")
        return {}

    base_url = res.url

    # Adapter 1: TechnologyVerse Portal (e.g., Madinet Masr, Elsewedy Electric)
    if "filter_results_center_sections" in html:
        found = discover_technologyverse(session, base_url, html, years)
        if found:
            return found

    # Adapter 2: Improved DOM-scoped HTML Crawl (handles Misr Hotels Laravel storage & generic IR sites)
    return discover_generic_html(session, base_url, html, years)


def discover_technologyverse(
    session: requests.Session, base_url: str, html: str, years: list[int]
) -> dict[str, str]:
    api_match = re.search(r'url:\s*[\'"]([^\'"]*filter_results_center_sections[^\'"]*)[\'"]', html)
    if api_match:
        api_url = urllib.parse.urljoin(base_url, api_match.group(1))
    else:
        api_url = urllib.parse.urljoin(base_url, "/api/filter_results_center_sections")

    page_id_m = re.search(r'page_id:\s*[\'"]?(\d+)[\'"]?', html)
    page_id = page_id_m.group(1) if page_id_m else "9782"

    lang_m = re.search(r'language:\s*[\'"]([a-z]{2})[\'"]', html)
    lang = lang_m.group(1) if lang_m else ("ar" if "/ar/" in base_url else "en")

    csrf_m = re.search(r'name="csrf-token"\s+content="([^"]+)"', html) or re.search(
        r'_token:\s*[\'"]([^\'"]{20,})[\'"]', html
    )
    csrf = csrf_m.group(1) if csrf_m else None

    quarter_map = {1: "Q1", 2: "Q2", 3: "Q3", 4: "Q4"}
    results = {}

    headers = {"X-Requested-With": "XMLHttpRequest"}
    if csrf:
        headers["X-CSRF-TOKEN"] = csrf

    for yr in years:
        form = {"page_id": page_id, "year": str(yr), "language": lang}
        if csrf:
            form["_token"] = csrf

        try:
            r = session.post(api_url, data=form, headers=headers, timeout=20)
            if r.status_code != 200:
                continue

            data = r.json()
            sections = data.get("sectionsData", [])
            if isinstance(sections, dict):
                sections = [{"section_html": v, "quarter": int(k)} for k, v in sections.items()]

            for sec in sections:
                q_num = int(sec.get("quarter", 0))
                q = quarter_map.get(q_num)
                if not q:
                    continue
                frag = sec.get("section_html", "").replace(r"\/", "/")
                pdf_url = best_consolidated_pdf(frag, base_url)
                if pdf_url:
                    results[f"{yr}-{q}"] = pdf_url
        except Exception:
            continue

    return results


def best_consolidated_pdf(html_frag: str, base_url: str) -> str | None:
    soup = BeautifulSoup(html_frag, "html.parser")
    links = []

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not re.search(r"\.pdf(?:\?|$|#)", href, re.IGNORECASE):
            continue

        link_text = a.get_text(" ", strip=True)

        container_title = ""
        modal = a.find_parent(class_="modal-content")
        if modal:
            hdr = modal.find(["h1", "h2", "h3", "h4", "h5"])
            if hdr:
                container_title = hdr.get_text(" ", strip=True)
        else:
            card = a.find_parent(class_=re.compile(r"card|item|box|row"))
            if card:
                title_parts = []
                for tag in card.find_all(["h1", "h2", "h3", "h4", "h5", "p", "span"], recursive=True):
                    if not tag.find_parent("a"):
                        title_parts.append(tag.get_text(" ", strip=True))
                container_title = " ".join(title_parts)

        score = 0
        if CONSOLIDATED_RE.search(link_text) or re.search(r"\bconsolidated\b", link_text, re.IGNORECASE):
            score += 200
        if STANDALONE_RE.search(link_text) or re.search(r"\b(?:standalone|separate)\b", link_text, re.IGNORECASE):
            score -= 300

        if CONSOLIDATED_RE.search(container_title):
            score += 120
        if STANDALONE_RE.search(container_title):
            score -= 150
        if EARNINGS_RE.search(container_title):
            score -= 200

        href_dec = urllib.parse.unquote(href)
        if re.search(r"consolidat|consalidat|\bcons[\.\-_]|\bcfs\b|مجمعة", href_dec, re.IGNORECASE):
            score += 120
        if re.search(r"standalone|separate|مستقلة", href_dec, re.IGNORECASE):
            score -= 300
        if re.search(
            r"\bER[-_\s]|earnings[-_\s]?release|presentation|rap[-_\s]?sheet|segment[-_\s]?analysis|board|assembly",
            href_dec,
            re.IGNORECASE,
        ):
            score -= 250
        if re.search(r"financial[-_\s]?statement|\bFS\b", href_dec, re.IGNORECASE):
            score += 30

        if re.search(r"-E\.pdf|-en\.pdf|english|انجليزى", href_dec, re.IGNORECASE):
            score += 15

        full_url = urllib.parse.urljoin(base_url, href.replace(" ", "%20"))
        links.append((score, full_url))

    if not links:
        return None

    links.sort(key=lambda x: x[0], reverse=True)
    return links[0][1] if links[0][0] > 0 else None


def discover_generic_html(
    session: requests.Session, base_url: str, html: str, years: list[int]
) -> dict[str, str]:
    candidates = collect_pdf_candidates(base_url, html)

    # 1-hop crawl for financial / disclosure sublinks
    base_domain = urllib.parse.urlparse(base_url).netloc
    visited = {base_url}
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        if re.search(r"\.(pdf|jpg|jpeg|png|gif|svg|zip|xlsx?)(?:\?|$)", href, re.IGNORECASE):
            continue
        combined = f"{href} {a.get_text(' ', strip=True)}"
        if re.search(
            r"financial|statement|result|quarter|annual|report|disclos|مركز|القوائم|افصاح",
            combined,
            re.IGNORECASE,
        ):
            sub_url = urllib.parse.urljoin(base_url, href)
            if sub_url not in visited and urllib.parse.urlparse(sub_url).netloc == base_domain:
                visited.add(sub_url)
                if len(visited) > 12:
                    break
                try:
                    sub_res = _safe_get(session, sub_url, timeout=15)
                    if sub_res.status_code == 200:
                        candidates.extend(collect_pdf_candidates(sub_url, sub_res.text))
                except Exception:
                    continue

    results = {}
    for yr in years:
        for q in ("Q1", "Q2", "Q3", "Q4"):
            best = score_for_period(candidates, yr, q)
            if best:
                results[f"{yr}-{q}"] = best

    return results


def _normalize_joined_url(base_url: str, href: str) -> str:
    """Safely join href onto base_url without losing double-slash storage paths if needed."""
    h = href.strip().replace(" ", "%20")
    if h.startswith(("http://", "https://")):
        return h
    return urllib.parse.urljoin(base_url, h)


def collect_pdf_candidates(base_url: str, html: str) -> list[dict]:
    """Extract PDF candidates scoped strictly to each anchor's enclosing card/row (no neighbor bleed)."""
    candidates = []
    seen = set()
    soup = BeautifulSoup(html, "html.parser")

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not re.search(r"\.pdf(?:\?|$|#)", href, re.IGNORECASE):
            continue
        full = _normalize_joined_url(base_url, href)
        if full in seen:
            continue
        seen.add(full)

        a_text = a.get_text(" ", strip=True)
        ctx_parts = [a_text] if a_text else []

        # Walk up to closest single-record container (tr, li, card/item/col) containing <= 2 PDFs
        parent = a.parent
        for _ in range(4):
            if not parent or parent.name in ("body", "html", "[document]"):
                break
            pdf_count = len(parent.find_all("a", href=re.compile(r"\.pdf", re.IGNORECASE)))
            if pdf_count <= 2:
                txt = parent.get_text(" ", strip=True)
                if txt and len(txt) < 350:
                    ctx_parts.append(txt)
            else:
                break
            if parent.name in ("tr", "li", "article"):
                break
            parent = parent.parent

        label = f"{urllib.parse.unquote(href)} {' '.join(ctx_parts)}"
        candidates.append({"url": full, "label": label})

    return candidates


def score_for_period(candidates: list[dict], year: int, quarter: str) -> str | None:
    scored = []
    pat = Q_PATTERNS.get(quarter)
    yr_str = str(year)

    for c in candidates:
        lbl = c["label"]
        if yr_str not in lbl:
            continue
        if not pat or not pat.search(lbl):
            continue

        score = 20  # Base score when exact year & quarter/date match!
        if CONSOLIDATED_RE.search(lbl):
            score += 60
        if STANDALONE_RE.search(lbl):
            score -= 80
        if EARNINGS_RE.search(lbl):
            score -= 60
        if STATEMENT_DOC_RE.search(lbl):
            score += 25
        if re.search(r"-E\.pdf|-en\.pdf|english|انجليزى", lbl, re.IGNORECASE):
            score += 5
        # Prefer actual financial position filings over pure Article 30 disclosures if both match same date
        if re.search(r"مادة\s*\(?30\)?|المادة\s*30", lbl):
            score -= 10
        scored.append((score, c["url"]))

    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    # Allow fallback only if score > 0 (so Article 30 or single-entity المركز المالي scores 35..45 and succeeds!)
    return scored[0][1] if scored[0][0] > 0 else None
