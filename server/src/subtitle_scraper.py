# -*- coding: utf-8 -*-
"""Automatic Chinese subtitle scraper (SubtitleCat, jav50, javbuzz).

All downloaded subtitles are saved inside <media_dir>/<info_subdir>/<info_key>.srt.
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from pathlib import Path

from code_parser import normalize_code

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
PROMO_RE = re.compile(r"(?:jav50\.com|javbuzz\.com|subtitlecat\.com|免费四语\s*AI\s*字幕)", re.IGNORECASE)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
KANA_RE = re.compile(r"[\u3040-\u30ff]")
LATIN_RE = re.compile(r"[A-Za-zÀ-ÿ]")
FOREIGN_SCRIPT_RE = re.compile(
    r"[\u0600-\u06ff\u0e00-\u0e7f\uac00-\ud7af\u0400-\u04ff"
    r"\u0980-\u09ff\u1200-\u137f\u0530-\u058f\u0900-\u097f"
    r"\u1780-\u17ff\u0d00-\u0d7f\u0a80-\u0aff\u0c00-\u0c7f\u0b00-\u0b7f]"
)
_FILE_VALID_CACHE: dict[tuple[str, int, float], bool] = {}

# Strictly match trailing language suffix immediately before ".srt"
# (so "STARS-561.zh-ar.srt" or "STAR-561 TH-zh-CN-en.srt" are NEVER matched as Chinese!)
_ZH_CN_SUFFIX_RE = re.compile(r"(?:[-_.\s])(?:zh[-_]?(?:cn|hans|sg)|chs)\.srt$", re.IGNORECASE)
_ZH_TW_SUFFIX_RE = re.compile(r"(?:[-_.\s])(?:zh[-_]?(?:tw|hk|hant)|cht)\.srt$", re.IGNORECASE)
_ZH_GEN_SUFFIX_RE = re.compile(r"(?:[-_.\s])(?:zh|chinese)\.srt$", re.IGNORECASE)


def _opener(proxy: str):
    if proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get(url: str, proxy: str, timeout: float = 15.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with _opener(proxy).open(req, timeout=timeout) as resp:
        return resp.read()


def _decode_srt(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "big5", "shift_jis"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def is_valid_chinese_subtitle(text: str) -> bool:
    """Return True only if subtitle text is genuine, readable Chinese (not Arabic/Bengali/Afrikaans/404/mojibake)."""
    if not text or "-->" not in text:
        return False
    lines = [
        ln.strip()
        for ln in text.splitlines()
        if ln.strip() and "-->" not in ln and not ln.strip().isdigit()
    ]
    body = re.sub(r"<[^>]+>", "", " ".join(lines))
    body = re.sub(r"https?://\S+", "", body)
    if not body or "nginx/" in body.lower():
        return False
    repl = body.count("\ufffd")
    if repl > max(3, int(len(body) * 0.01)):
        return False
    cjk = len(CJK_RE.findall(body))
    kana = len(KANA_RE.findall(body))
    foreign = len(FOREIGN_SCRIPT_RE.findall(body))
    latin = len(LATIN_RE.findall(body))
    total_alpha = max(1, cjk + kana + foreign + latin)
    ratio = cjk / total_alpha
    if kana > cjk * 0.25 or foreign > cjk * 0.08:
        return False
    # Allow very short genuine Chinese subs like ABP-159 (20 chars, 100% Chinese, 0 foreign/repl)
    if cjk >= 15 and ratio >= 0.70 and foreign == 0 and repl == 0:
        return True
    return cjk >= 25 and ratio >= 0.45


def is_valid_chinese_subtitle_file(path: Path) -> bool:
    """Cached content check for existing local subtitle files."""
    try:
        st = path.stat()
        if st.st_size <= 100:
            return False
        key = (str(path), int(st.st_size), float(st.st_mtime))
        if key in _FILE_VALID_CACHE:
            return _FILE_VALID_CACHE[key]
        raw = path.read_bytes()
        ok = is_valid_chinese_subtitle(_decode_srt(raw))
        if len(_FILE_VALID_CACHE) > 2000:
            _FILE_VALID_CACHE.clear()
        _FILE_VALID_CACHE[key] = ok
        return ok
    except OSError:
        return False


def _clean_srt(raw_bytes: bytes) -> str | None:
    """Validate SRT content (must be readable Chinese) and strip promo cues."""
    if len(raw_bytes) < 120:
        return None
    text = _decode_srt(raw_bytes).replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    if "-->" not in text:
        return None
    # Strip promo-only blocks (e.g. cue #1 watermark line from jav50/javbuzz)
    blocks = re.split(r"\n{2,}", text.strip())
    kept: list[str] = []
    for blk in blocks:
        if PROMO_RE.search(blk) and len(blk) < 160:
            continue
        kept.append(blk)
    if not kept:
        return None
    cleaned = "\n\n".join(kept) + "\n"
    if not is_valid_chinese_subtitle(cleaned):
        return None
    return cleaned


def _fetch_from_subtitlecat(code: str, proxy: str, timeout: float) -> tuple[str | None, str]:
    target_norm = normalize_code(code)
    search_url = f"https://www.subtitlecat.com/index.php?search={urllib.parse.quote(code)}"
    try:
        html = _get(search_url, proxy, timeout=timeout).decode("utf-8", errors="replace")
    except Exception:
        return None, ""

    matches = re.findall(r'href="(subs/[^"]+\.html)"[^>]*>([^<]+)<', html)
    if not matches:
        return None, ""

    # Rank search result pages: exact code match first, prefer Chinese/CHN labels
    def rank_page(item: tuple[str, str]) -> tuple:
        href, label = item
        low = label.lower()
        contains_code = 1 if (target_norm and target_norm in normalize_code(label)) or code.lower() in low else 0
        is_chn = 1 if any(k in low for k in ("chn", "zh-cn", "中文", "中字", "無碼", "无码", "简体", "繁体")) else 0
        is_foreign_only = 1 if any(k in low for k in ("-ru", "-th", "-vi", "-ar", "-es", "-pt")) else 0
        return (-contains_code, -is_chn, is_foreign_only, len(label))

    ranked = sorted(matches, key=rank_page)
    for href, label in ranked[:4]:
        # Guard against unrelated search results
        if code.lower() not in label.lower() and (not target_norm or target_norm not in re.sub(r"[^A-Z0-9]", "", label.upper())):
            continue
        page_url = "https://www.subtitlecat.com/" + urllib.parse.quote(urllib.parse.unquote(href.lstrip("/")), safe="/%")
        try:
            page_html = _get(page_url, proxy, timeout=timeout).decode("utf-8", errors="replace")
        except Exception:
            continue
        srt_links = re.findall(r'href="([^"]+\.srt)"', page_html)
        zh_cn: list[str] = []
        zh_tw: list[str] = []
        zh_other: list[str] = []
        for s in srt_links:
            decoded_name = urllib.parse.unquote(s).rsplit("/", 1)[-1]
            if _ZH_CN_SUFFIX_RE.search(decoded_name):
                zh_cn.append(s)
            elif _ZH_TW_SUFFIX_RE.search(decoded_name):
                zh_tw.append(s)
            elif _ZH_GEN_SUFFIX_RE.search(decoded_name):
                zh_other.append(s)

        for cand in (zh_cn + zh_tw + zh_other)[:4]:
            if cand.startswith("http"):
                dl_url = cand
            else:
                decoded_path = urllib.parse.unquote(cand)
                dl_url = "https://www.subtitlecat.com/" + urllib.parse.quote(decoded_path.lstrip("/"), safe="/")
            try:
                raw = _get(dl_url, proxy, timeout=timeout)
                cleaned = _clean_srt(raw)
                if cleaned:
                    return cleaned, "SubtitleCat"
            except Exception:
                continue
    return None, ""


def _fetch_from_jav_lookup(host: str, code: str, proxy: str, timeout: float) -> tuple[str | None, str]:
    url = f"https://{host}/stremio/lookup?q={urllib.parse.quote(code + '.mp4')}"
    try:
        raw = _get(url, proxy, timeout=timeout)
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return None, ""
    if not isinstance(data, dict) or not data.get("ok"):
        return None, ""
    subs = data.get("subtitles") or []
    # Prefer Simplified Chinese, then Traditional Chinese
    ordered: list[dict] = []
    for want in ("zh-hans", "zh-cn", "zh-hant", "zh-tw", "zh"):
        for s in subs:
            if isinstance(s, dict) and str(s.get("lang") or "").lower() == want and s not in ordered:
                ordered.append(s)
    for s in ordered:
        srt_url = str(s.get("srtUrl") or "").strip()
        if not srt_url:
            continue
        try:
            content = _get(srt_url, proxy, timeout=timeout)
            cleaned = _clean_srt(content)
            if cleaned:
                label = "简体" if "hans" in str(s.get("lang", "")).lower() else "繁体"
                return cleaned, f"{host}({label})"
        except Exception:
            continue
    return None, ""


def fetch_chinese_subtitle(
    code: str,
    sources: list[str],
    proxy: str = "",
    timeout: float = 15.0,
) -> tuple[str | None, str]:
    """Fetch Chinese SRT text using configured source priority.

    Returns (srt_text_utf8_or_None, source_label).
    """
    code = (code or "").strip()
    if not code:
        return None, ""
    src_list = sources or ["subtitlecat", "jav50", "javbuzz"]
    for src in src_list:
        s = src.strip().lower()
        if s == "subtitlecat":
            text, label = _fetch_from_subtitlecat(code, proxy, timeout)
        elif s == "jav50":
            text, label = _fetch_from_jav_lookup("jav50.com", code, proxy, timeout)
        elif s == "javbuzz":
            text, label = _fetch_from_jav_lookup("javbuzz.com", code, proxy, timeout)
        else:
            continue
        if text:
            return text, label
    return None, ""


def find_existing_subtitle(movie: dict, info_subdir: str, require_chinese: bool = True) -> str:
    """Locate existing valid subtitle file in /info/ or alongside video."""
    vpath = Path(movie["file_path"])
    info_dir = Path(movie["media_dir"]) / info_subdir
    key = movie["info_key"]
    candidates = [
        info_dir / f"{key}.srt",
        info_dir / f"{key}.vtt",
        info_dir / f"{key}.zh.srt",
        info_dir / f"{key}.zh.vtt",
        vpath.with_suffix(".srt"),
        vpath.with_suffix(".vtt"),
        vpath.with_suffix(".zh.srt"),
        vpath.with_suffix(".zh.vtt"),
        vpath.with_suffix(".chs.srt"),
        vpath.with_suffix(".cht.srt"),
    ]
    is_manual = str(movie.get("subtitle_source") or "").lower() == "manual"
    for c in candidates:
        try:
            if c.is_file() and c.stat().st_size > 100:
                if require_chinese and not is_manual and not is_valid_chinese_subtitle_file(c):
                    continue
                return str(c)
        except OSError:
            continue
    return ""
