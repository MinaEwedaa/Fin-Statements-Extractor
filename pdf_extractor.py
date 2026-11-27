import os
import re
import subprocess
import tempfile
import threading
import atexit
import pymupdf
import requests

_ocr_engine = None
_ocr_lock = threading.Lock()
_win_workers: dict[str, "_PersistentWinOcr"] = {}
_win_lock = threading.Lock()

# Persistent PowerShell WinRT OCR loop (avoids ~1.5s CLR startup per page!)
_WIN_OCR_LOOP_PS = r'''
param([string]$langTag)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}
$lang = [Windows.Globalization.Language]::new($langTag)
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
if ($null -eq $engine) {
    Write-Output "__NO_ENGINE__"
    [Console]::Out.Flush()
    exit 0
}
Write-Output "__READY__"
[Console]::Out.Flush()
while ($null -ne ($imgPath = [Console]::In.ReadLine())) {
    $imgPath = $imgPath.Trim()
    if ($imgPath -eq "__EXIT__") { break }
    if ($imgPath -eq "") { continue }
    try {
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($imgPath)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $ocrRes = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        foreach ($line in $ocrRes.Lines) {
            $words = @()
            foreach ($w in $line.Words) {
                $words += "$($w.BoundingRect.X),$($w.BoundingRect.Y),$($w.BoundingRect.Width),$($w.BoundingRect.Height):$($w.Text)"
            }
            Write-Output ($words -join "`t")
        }
        $stream.Dispose()
    } catch {
        # Emit empty result for page on transient bitmap error
    }
    Write-Output "__OCR_END__"
    [Console]::Out.Flush()
}
'''


class _PersistentWinOcr:
    """Keeps a single PowerShell WinRT OCR engine warm across pages (~10x faster than spawning per page)."""

    def __init__(self, lang_tag: str = "ar-SA"):
        self.lang_tag = lang_tag
        self.proc = None
        self.ps_file = None
        self.available = os.name == "nt"
        self.lock = threading.Lock()

    def _start(self):
        self._stop()
        if not self.available:
            return
        try:
            fd, ps_path = tempfile.mkstemp(suffix=".ps1", prefix="winocr_")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(_WIN_OCR_LOOP_PS)
            self.ps_file = ps_path
            self.proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_path, self.lang_tag],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            ready = self.proc.stdout.readline().strip()
            if ready != "__READY__":
                self.available = False
                self._stop()
        except Exception:
            self.available = False
            self._stop()

    def _stop(self):
        if self.proc is not None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.write("__EXIT__\n")
                    self.proc.stdin.flush()
                self.proc.terminate()
            except Exception:
                pass
            self.proc = None
        if self.ps_file and os.path.exists(self.ps_file):
            try:
                os.remove(self.ps_file)
            except Exception:
                pass
            self.ps_file = None

    def recognize_png_raw(self, png_bytes: bytes) -> str:
        with self.lock:
            if not self.available:
                return ""
            if self.proc is None or self.proc.poll() is not None:
                self._start()
            if not self.available or self.proc is None:
                return ""

            fd, img_path = tempfile.mkstemp(suffix=".png", prefix="ocrpg_")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(png_bytes)
                self.proc.stdin.write(img_path + "\n")
                self.proc.stdin.flush()
                lines = []
                while True:
                    ln = self.proc.stdout.readline()
                    if not ln:
                        self._stop()
                        break
                    s = ln.rstrip("\r\n")
                    if s == "__OCR_END__":
                        break
                    lines.append(s)
                return "\n".join(lines)
            except Exception:
                self._stop()
                return ""
            finally:
                try:
                    os.remove(img_path)
                except Exception:
                    pass


def _cleanup_win_workers():
    for w in _win_workers.values():
        w._stop()


atexit.register(_cleanup_win_workers)


def _get_win_worker(lang_tag: str = "ar-SA") -> _PersistentWinOcr:
    with _win_lock:
        if lang_tag not in _win_workers:
            _win_workers[lang_tag] = _PersistentWinOcr(lang_tag)
        return _win_workers[lang_tag]


def _get_ocr():
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr_engine = RapidOCR(use_angle_cls=False, intra_op_num_threads=4)
    return _ocr_engine


def _group_words_into_lines(words, y_threshold: float = 5.0, col_gap: float = 14.0) -> str:
    if not words:
        return ""

    items = [((w[1] + w[3]) / 2.0, w[0], w[2], w[4]) for w in words if w[4].strip()]
    items.sort(key=lambda t: (t[0], t[1]))

    rows = []
    current_row = []
    current_y = None

    for y, x0, x1, text in items:
        if current_y is None or abs(y - current_y) <= y_threshold:
            current_row.append((x0, x1, text))
            if current_y is None:
                current_y = y
        else:
            rows.append(_format_word_row(current_row, col_gap))
            current_row = [(x0, x1, text)]
            current_y = y

    if current_row:
        rows.append(_format_word_row(current_row, col_gap))

    return "\n".join(rows)


def _format_word_row(row_items: list, col_gap: float) -> str:
    row_items.sort(key=lambda t: t[0])
    parts = [row_items[0][2]]
    prev_x1 = row_items[0][1]
    for x0, x1, text in row_items[1:]:
        sep = " | " if (x0 - prev_x1) > col_gap else " "
        parts.append(sep + text)
        prev_x1 = max(prev_x1, x1)
    return "".join(parts)


def _group_ocr_into_lines(result) -> str:
    if not result:
        return ""

    slopes = []
    heights = []
    raw_items = []
    for entry in result:
        if len(entry) < 2 or not entry[0]:
            continue
        box, text = entry[0], str(entry[1]).strip()
        if not text:
            continue
        dx = box[1][0] - box[0][0]
        dy = box[1][1] - box[0][1]
        h = abs(box[3][1] - box[0][1])
        if h > 2:
            heights.append(h)
        if dx > 60:
            s = dy / dx
            if -0.1 < s < 0.1:
                slopes.append(s)
        y_center = sum(pt[1] for pt in box) / 4.0
        x_center = sum(pt[0] for pt in box) / 4.0
        x_left = min(pt[0] for pt in box)
        raw_items.append((y_center, x_center, x_left, text))

    if not raw_items:
        return ""

    slope = sorted(slopes)[len(slopes) // 2] if slopes else 0.0
    median_h = sorted(heights)[len(heights) // 2] if heights else 14.0
    y_threshold = max(5.5, min(10.0, median_h * 0.45))

    items = [(yc - slope * xc, xl, text) for yc, xc, xl, text in raw_items]
    items.sort(key=lambda t: (t[0], t[1]))

    rows = []
    current_row = []
    current_y = None

    for y, x, text in items:
        if current_y is None or abs(y - current_y) <= y_threshold:
            current_row.append((x, text))
            if current_y is None:
                current_y = y
        else:
            current_row.sort(key=lambda t: t[0])
            rows.append(" | ".join(t[1] for t in current_row))
            current_row = [(x, text)]
            current_y = y

    if current_row:
        current_row.sort(key=lambda t: t[0])
        rows.append(" | ".join(t[1] for t in current_row))

    return "\n".join(rows)


def _format_ar_row(cur: list, col_gap: float = 22.0) -> str:
    cur.sort(key=lambda t: t[0], reverse=True)
    cols = [[cur[0]]]
    for item in cur[1:]:
        prev_x0 = cols[-1][-1][0]
        gap = prev_x0 - item[1]
        if gap > col_gap:
            cols.append([item])
        else:
            cols[-1].append(item)

    formatted_cols = []
    for col in cols:
        txt_joined = " ".join(c[2] for c in col)
        digits = sum(c.isdigit() for c in txt_joined)
        if digits > 0 and digits >= len(txt_joined.replace(" ", "")) * 0.5:
            col_ltr = sorted(col, key=lambda t: t[0])
            formatted_cols.append(" ".join(c[2] for c in col_ltr))
        else:
            formatted_cols.append(txt_joined)
    return " | ".join(formatted_cols)


def _parse_win_ocr_tokens(
    raw_out: str, scale: float = 1.0
) -> list[tuple[float, float, float, float, str]]:
    items = []
    for ln in (raw_out or "").splitlines():
        for tok in ln.split("\t"):
            if ":" not in tok:
                continue
            coords, txt = tok.split(":", 1)
            try:
                x, y, w, h = map(float, coords.split(","))
            except ValueError:
                continue
            items.append(((y + h / 2.0) * scale, x * scale, (x + w) * scale, h * scale, txt))
    return items


def _has_ar_statement_labels(full_text: str) -> bool:
    norm = (full_text or "").translate(str.maketrans("أإآةى", "اااهي"))
    compact = re.sub(r"\s+", "", norm)
    has_strong_stmt = any(
        k in compact
        for k in (
            "المركزالمالي", "قائمهالمركز", "فالمهالمركز", "لمبهالركزالملي", "فلمهالعركزالملي",
            "فقمهلركزلسلي", "قائمهالدخل", "قانمهالدخل", "الارباحوالخسائر",
            "اجماليالاصول", "اجمليالاصول", "اجملىالاصول", "اجماليهالاصول", "مجموعالاصول",
            "اجملالربح", "مجملالربح", "مجملالربج", "صافيالربح",
        )
    )
    if not has_strong_stmt and re.search(
        r"تقريرمراقبالحسابات(?!مرفق|عليه|معها)|تقرير(?:ال)?فحص(?:ال)?محدود(?!مرفق|عليه|معها)|المحتويات|الفهرس|بالمخالفه|وفيضوءفحصنا|الاستنتاجالمتحفظ|"
        r"الايضاحاتالمتمم|الايضلحاتالمتمم|السياساتالمحاسبيهالهامه|ملخصالسياسات|الارتباطاتالراسمالي",
        compact,
    ):
        return False
    if "التدفقاتالنقديه" in compact and not any(
        k in compact for k in ("المركزالمالي", "قائمهالدخل", "الارباحوالخسائر")
    ):
        return False
    return any(
        k in compact
        for k in (
            "المركزالمالي",
            "فالمهالمركز",
            "قانمهالمركز",
            "لمبهالركزالملي",
            "فلمهالعركزالملي",
            "فقمهلركزلسلي",
            "العركزالملي",
            "الركزالملي",
            "قائمهالدخل",
            "قانمهالدخل",
            "الارباحوالخسائر",
            "فتمهالارباح",
            "فقمهالارباح",
            "الاصولغيرالمتداوله",
            "الاصولالمتداوله",
            "الاصولغيرالمكاوله",
            "الاصولالمكاوله",
            "اجماليالاصول",
            "اجملالاصول",
            "مجموعالاصول",
            "الالتزاماتالمتداوله",
            "الالتزاماتغيرالمتداوله",
            "الالتزماتالمتداوله",
            "الالتزماتغيرالمتداوله",
            "اماتالمتدا",
            "حقوقالملكيه",
            "مجملالربح",
            "مجملالربج",
            "صافيالربح",
            "تكلفهالمبيعات",
            "تكلفهالايرادات",
            "تسهيلاتائتمانيه",
            "التزاماتتاجير",
            "الجزءالمستحق",
            "خلالالسنهالتاليه",
            "خلالالسئهالتاليه",
            "قروضطويل",
            "قروضمتوسط",
            "قروضمنالبنوك",
            "مخصصات",
            "راسالمال",
            "المبيعات",
            "الايرادات",
        )
    )


def _enhance_arabic_numeric_crop(
    png_bytes: bytes,
    crop_frac: float = 0.58,
    scale_up: float = 1.0,
    cutoff: int = 2,
    contrast: float = 1.6,
) -> bytes:
    import io
    from PIL import Image, ImageEnhance, ImageOps

    img = Image.open(io.BytesIO(png_bytes))
    w, h = img.size
    crop = img.crop((0, 0, int(w * crop_frac), h)).convert("L")
    if scale_up and scale_up != 1.0:
        crop = crop.resize(
            (int(crop.width * scale_up), int(crop.height * scale_up)),
            Image.Resampling.LANCZOS,
        )
    crop = ImageOps.autocontrast(crop, cutoff=cutoff)
    crop = ImageEnhance.Contrast(crop).enhance(contrast).convert("RGB")
    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    return buf.getvalue()


def _items_to_ar_lines(items: list[tuple[float, float, float, float, str]]) -> str:
    if not items:
        return ""
    heights = sorted(t[3] for t in items)
    med_h = heights[len(heights) // 2]
    yt = max(6.0, min(14.0, med_h * 0.55))
    col_gap = max(26.0, med_h * 1.65)

    ordered = sorted(items, key=lambda t: t[0])
    rows = []
    cur = []
    cy = None
    for yc, x0, x1, _h, txt in ordered:
        if cy is None or abs(yc - cy) <= yt:
            cur.append((x0, x1, txt))
            if cy is None:
                cy = yc
        else:
            rows.append(_format_ar_row(cur, col_gap=col_gap))
            cur = [(x0, x1, txt)]
            cy = yc
    if cur:
        rows.append(_format_ar_row(cur, col_gap=col_gap))
    return "\n".join(rows)


def _run_win_arabic_ocr(png_bytes: bytes) -> str:
    """Persistent Windows built-in ar-SA OCR for Arabic scanned PDFs."""
    worker = _get_win_worker("ar-SA")
    out = worker.recognize_png_raw(png_bytes)
    return _items_to_ar_lines(_parse_win_ocr_tokens(out, scale=1.0))


def _run_win_arabic_ocr_page(page, dpi: int = 175) -> str:
    """Run ar-SA OCR and fuse a 270-DPI contrast-enhanced numeric-half crop on statement pages."""
    pix_full = page.get_pixmap(dpi=dpi)
    full_items = _parse_win_ocr_tokens(
        _get_win_worker("ar-SA").recognize_png_raw(pix_full.tobytes("png")),
        scale=1.0,
    )
    if not full_items:
        return ""

    full_text = _items_to_ar_lines(full_items)
    if _has_ar_statement_labels(full_text):
        med_h = sorted(t[3] for t in full_items)[len(full_items) // 2]
        # Detect pale/washed scans (darkest 1% pixel > 45 at 300 DPI) -> native 420 DPI gentle contrast
        crop_dpi = 300
        pix_hi = page.get_pixmap(dpi=crop_dpi)
        from PIL import Image
        import io as _io
        _probe = Image.open(_io.BytesIO(pix_hi.tobytes("png"))).crop((0, 0, int(pix_hi.width * 0.58), pix_hi.height)).convert("L")
        _hist = _probe.histogram()
        _target_px = max(1, int(_probe.width * _probe.height * 0.01))
        _acc = 0
        _p1 = 0
        for _pv, _cnt in enumerate(_hist):
            _acc += _cnt
            if _acc >= _target_px:
                _p1 = _pv
                break
        if _p1 > 45:
            scale_up = 1.0
            crop_dpi = 420
            pix_hi = page.get_pixmap(dpi=crop_dpi)
            cutoff = 1
            contrast = 1.35
        else:
            # Standard scans: 1.4x Lanczos upscale (~420 DPI effective) + crisp contrast recovers small numerals cleanly
            scale_up = 1.4
            cutoff = 2
            contrast = 1.6
        crop_png = _enhance_arabic_numeric_crop(
            pix_hi.tobytes("png"), crop_frac=0.58, scale_up=scale_up, cutoff=cutoff, contrast=contrast
        )
        crop_out = _get_win_worker("ar-SA").recognize_png_raw(crop_png)
        crop_items = _parse_win_ocr_tokens(crop_out, scale=float(dpi) / (float(crop_dpi) * scale_up))
        if crop_items:
            w = float(pix_full.width)
            yt = max(6.0, min(14.0, med_h * 0.55))

            kept_crop = []
            for yc, x0, x1, h, txt in crop_items:
                has_digit = any(c.isdigit() for c in txt)
                has_ar = bool(re.search(r"[\u0600-\u06FF]", txt))
                if has_ar and not has_digit and x1 > w * 0.53:
                    continue
                if has_digit or x1 <= w * 0.53:
                    kept_crop.append((yc, x0, x1, h, txt))

            kept_full = []
            for yc, x0, x1, h, txt in full_items:
                if x0 < w * 0.50:
                    continue
                if x0 < w * 0.56:
                    # Drop full-page token if crop already captured overlapping token on this line
                    overlaps_crop = any(
                        abs(yc - cy) <= yt and min(x1, cx1) - max(x0, cx0) > max(2.0, 0.25 * (x1 - x0))
                        for cy, cx0, cx1, _ch, _ct in kept_crop
                    )
                    if overlaps_crop:
                        continue
                kept_full.append((yc, x0, x1, h, txt))

            return _items_to_ar_lines(kept_full + kept_crop)

    return _items_to_ar_lines(full_items)


_REAL_ENG_WORDS_RE = re.compile(
    r"\b(?:the|and|for|of|in|to|as|at|on|by|with|from|financial|statement|statements|position|"
    r"balance|sheet|income|profit|loss|assets|liabilities|equity|revenue|revenues|sales|"
    r"operating|cash|flows|notes|report|auditor|limited|review|company|consolidated|interim|egyptian)\b",
    re.IGNORECASE,
)


def _is_garbled_non_english(text: str) -> bool:
    if not text.strip():
        return True
    real_eng = _REAL_ENG_WORDS_RE.findall(text)
    cjk_chars = re.findall(r"[\u4e00-\u9fff\u25a0-\u25ff]", text)
    return len(real_eng) < 2 or len(cjk_chars) > 5


def _is_garbled_embedded_text(text: str) -> bool:
    """Detect non-UTF8 custom font mojibake in embedded PDF text (e.g., older Arabic EGX PDFs)."""
    if not text.strip():
        return True
    ar_chars = len(re.findall(r"[\u0600-\u06FF\uFB50-\uFDFF\uFE70-\uFEFF]", text))
    real_eng = len(_REAL_ENG_WORDS_RE.findall(text))
    return ar_chars < 6 and real_eng < 3


def _norm_ar_compact(s: str) -> str:
    s = s.lower()
    s = re.sub(r"[أإآ]", "ا", s)
    s = s.replace("ى", "ي").replace("ة", "ه")
    return re.sub(r"\s+", "", s)


_NON_STMT_COMPACT_RE = re.compile(
    r"independentauditor|wehavereviewed|wehaveaudited|"
    r"تقريرمراقبالحسابات(?!\"?مرفق|عليه|معها)|تقرير(?:ال)?فحص(?:ال)?محدود(?!\"?مرفق|عليه|معها)|"
    r"تحيهطيبهوبعد|نتشرفباننرفق|ملخصنتائجالاعمال|البورصهالمصريه|الهيئهالعامه|المحتويات|\bالفهرس\b|"
    r"بالمخالفه|يتعيناتخاذ|يتعيناجراء|وفيضوءفحصنا|الاستنتاجالمتحفظ|"
    r"الايضاحاتالمتممهللقوائم|الايضلحاتالمتمم|ملخصالسياسات|السياساتالمحاسبيهالهامه|الارتباطاتالراسمالي",
    re.IGNORECASE,
)


def _page_statement_flags(text: str) -> tuple[bool, bool, bool]:
    """
    Returns (is_bs_page, is_bs_terminal, is_is_page).
    Tracks `is_bs_terminal` so multi-page Balance Sheets (e.g. Assets p12, Equity p13, Current Liab p14)
    are NOT stopped early before Current Liabilities & Total Equity/Liabilities appear!
    """
    compact = _norm_ar_compact(text)
    has_digits = sum(c.isdigit() for c in text) > 80
    has_stmt_totals = bool(
        re.search(
            r"اجماليالاصول|مجموعالاصول|اماتالمتدا|الالتز[ا]?ماتالمتدا|قروضمنالبنوك|فررصمناليئوك|مجملالرب[حج]|صافيالربح",
            compact,
        )
    )
    if _NON_STMT_COMPACT_RE.search(compact) and not (has_digits and has_stmt_totals):
        return False, False, False

    is_bs = False
    is_bs_terminal = False
    is_is = False

    if has_digits and (
        re.search(
            r"finan[ci1l]+a[l1].?pos[i1l]+t[i1l]+on|balancesheet|[قف]ا[ئنىي]مهالمرك[زذ]المال|[قف]لم[هة]العرك[زذ]الم[لي]+|لمب[هة]الركزالم[لي]+|فقم[هة]لركزلس[لي]+|المرك[زذ]المالي",
            compact,
        )
        or (
            any(k in compact for k in ("الاصولالثابته", "الاصولغيرالمتداوله", "الاصولالمتداوله"))
            and any(k in compact for k in ("اجماليالاصول", "مجموعالاصول", "حقوقالملكيه", "الالتزامات", "قروضمنالبنوك", "فررصمناليئوك"))
        )
    ):
        is_bs = True

    # Detect Balance Sheet terminal section (Current Liabilities / Total Equity & Liabilities)
    if is_bs or ("تابع" in compact and has_digits):
        if re.search(
            r"totalequityandliabilit|totalliabilitiesand|currentliabilit|الالتز[ا]?ماتالمتدا[ول]+|اماتالمتدا|الالئزام[اتك]|حقوقالملكيهوالالتز[ا]?مات|مجموعالالتز[ا]?ماتالمتدا[ول]+|ضريبهالدخلالمستحقه|الجزءالمستحق",
            compact,
        ):
            is_bs_terminal = True
            is_bs = True

    if (
        has_digits
        and any(
            k in compact
            for k in (
                "statementofincome",
                "statementofconsolidatedincome",
                "incomestatement",
                "statementofprofitorloss",
                "قائمهالدخل",
                "قانمهالدخل",
                "فالمهالدخل",
                "قائمهالارباحاوالخسائر",
                "قائمهالارباحوالخسائر",
                "قانمهالارباح",
                "فتمهالارباح",
                "فقمهالارباح",
            )
        )
        and "statementofcomprehensiveincome" not in compact
        and "statementofothercomprehensiveincome" not in compact
        and "قائمهالدخلالشامل" not in compact
    ):
        is_is = True

    return is_bs, is_bs_terminal, is_is


def _ocr_single_page(page, prefer_arabic: bool, dpi: int) -> tuple[str, bool]:
    """Run RapidOCR or persistent WinRT Arabic OCR (+ 270-DPI numeric crop) on one PyMuPDF page."""
    if prefer_arabic:
        return _run_win_arabic_ocr_page(page, dpi=max(dpi, 175)), True

    png_bytes = page.get_pixmap(dpi=dpi).tobytes("png")
    with _ocr_lock:
        ocr = _get_ocr()
        result, _ = ocr(png_bytes)
    ocr_text = _group_ocr_into_lines(result)
    if _is_garbled_non_english(ocr_text):
        ar_text = _run_win_arabic_ocr_page(page, dpi=max(dpi, 175))
        ar_chars = len(re.findall(r"[\u0600-\u06FF]", ar_text))
        if ar_chars > 15:
            return ar_text, True
        if len(ar_text.strip()) > len(ocr_text.strip()) and ar_chars > 5:
            return ar_text, True
    return ocr_text, False


def _download_pdf_doc(pdf_url: str, session: requests.Session | None = None):
    if session is None:
        session = requests.Session()
        session.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
    print(f"  [PDF Extractor] Downloading PDF from: {pdf_url}", flush=True)
    try:
        res = session.get(pdf_url, timeout=40)
    except requests.exceptions.SSLError:
        requests.packages.urllib3.disable_warnings()
        res = session.get(pdf_url, timeout=40, verify=False)
    res.raise_for_status()
    return pymupdf.open(stream=res.content, filetype="pdf")


def extract_text_from_pdf_url(
    pdf_url: str,
    session: requests.Session | None = None,
    max_pages: int = 22,
    progress_cb=None,
    label: str = "",
    stop_on_bs_terminal: bool = False,
    stop_on_bs_is: bool = False,
) -> str:
    """
    Download PDF and extract financial statement pages via embedded text or two-stage OCR.
    Reaches up to 22 pages (handling multi-page Misr Hotels statements at p12-18)
    and upgrades matched statement pages to 180 DPI when needed.
    """
    doc = _download_pdf_doc(pdf_url, session=session)
    limit = min(len(doc), max_pages) if max_pages else len(doc)

    # Pass 1: native embedded text extraction (fast; filters out custom-font mojibake!)
    embedded_pages: dict[int, str] = {}
    prefer_arabic_ocr = False
    found_bs = False
    found_bs_terminal = False
    found_is = False

    for page_idx in range(limit):
        page = doc[page_idx]
        raw_words = page.get_text("words") or []
        if len(raw_words) < 15:
            continue
        if page.rotation != 0:
            mat = page.rotation_matrix
            words = []
            for w in raw_words:
                r = pymupdf.Rect(w[:4]) * mat
                words.append((r.x0, r.y0, r.x1, r.y1, w[4]))
        else:
            words = [(w[0], w[1], w[2], w[3], w[4]) for w in raw_words]

        grouped = _group_words_into_lines(words)
        if _is_garbled_embedded_text(grouped):
            continue  # Custom-font mojibake -> route to OCR!
        embedded_pages[page_idx] = grouped
        if len(re.findall(r"[\u0600-\u06FF\uFB50-\uFDFF\uFE70-\uFEFF]", grouped)) > 12:
            prefer_arabic_ocr = True
        b, bt, i = _page_statement_flags(grouped)
        found_bs = found_bs or b
        found_bs_terminal = found_bs_terminal or bt
        found_is = found_is or i

    has_mixed_text = len(embedded_pages) >= 2
    pages_text = []

    # Pass 2: assemble text or run OCR on needed pages, stopping only when BS terminal + IS are complete
    for page_idx in range(limit):
        page_num = page_idx + 1
        if page_idx in embedded_pages:
            pages_text.append(f"=== PAGE {page_num} [TEXT] ===\n{embedded_pages[page_idx]}")
            continue

        if found_bs and found_bs_terminal and (stop_on_bs_terminal or found_is):
            continue
        if has_mixed_text and page_num == 1:
            continue
        # On long scanned PDFs (>5 pages), skip page 1 cover unless needed for date verification later
        if page_num == 1 and limit >= 6 and not found_bs and not found_is:
            pass  # Keep page 1/2 quickly scanned for date detection

        try:
            msg = f"Running OCR on {label} page {page_num}/{limit}..." if label else f"Running OCR on page {page_num}/{limit}..."
            print(f"  [PDF Extractor] {msg}", flush=True)
            if progress_cb:
                progress_cb(msg)

            scan_dpi = 175 if prefer_arabic_ocr else 105
            ocr_text, prefer_arabic_ocr = _ocr_single_page(doc[page_idx], prefer_arabic_ocr, dpi=scan_dpi)
            b, bt, i = _page_statement_flags(ocr_text)

            # Re-render matched English statement pages at crisp 180 DPI so digits are sharp
            if (b or i) and scan_dpi < 160:
                hi_text, prefer_arabic_ocr = _ocr_single_page(doc[page_idx], prefer_arabic_ocr, dpi=180)
                if len(hi_text.strip()) >= 0.7 * len(ocr_text.strip()):
                    ocr_text = hi_text
                    b, bt, i = _page_statement_flags(ocr_text)

            pages_text.append(f"=== PAGE {page_num} [OCR] ===\n{ocr_text}")
            found_bs = found_bs or b
            found_bs_terminal = found_bs_terminal or bt
            found_is = found_is or i
        except Exception as e:
            print(f"  [PDF Extractor] OCR fallback failed on page {page_num}: {e}", flush=True)

    doc.close()
    return "\n\n".join(pages_text)
