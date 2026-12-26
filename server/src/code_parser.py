# -*- coding: utf-8 -*-
"""Japanese AV code (番号) extraction and filename tag detection."""

from __future__ import annotations

import re
from pathlib import Path

# Common ad prefixes placed before '@' or at start of filename
AD_PREFIX_RE = re.compile(r"^[A-Za-z0-9._-]+\.(?:com|net|org|tv|cc|vip|top|me|xyz|info|co)@", re.IGNORECASE)
DOMAIN_RE = re.compile(r"(?:www\.)?[A-Za-z0-9-]+\.(?:com|net|org|tv|cc|vip|top|me|xyz|info|club)\s*[-_@]?\s*", re.IGNORECASE)
BRACKET_AD_RE = re.compile(r"\[[^\]]*(?:com|net|org|hd|fhd|4k|1080p|720p|60fps|ltx|uncensored|破解|字幕|中字|无码|流出)[^\]]*\]", re.IGNORECASE)

# Ordered from most specific to general
CODE_PATTERNS = [
    # FC2-PPV-1234567 / FC2PPV1234567
    (re.compile(r"(?:^|[^A-Za-z0-9])(FC2)[-_\s]?(?:PPV)[-_\s]?(\d{5,8})(?:[^0-9]|$)", re.IGNORECASE),
     lambda m: f"FC2-PPV-{m.group(2)}"),
    # 1Pondo / Caribbeancom / Pacopacomama / 10musume (010123-001 / 010123_001)
    (re.compile(r"(?:^|[^A-Za-z0-9])(\d{6})[-_](\d{2,3})(?:[^0-9]|$)"),
     lambda m: f"{m.group(1)}-{m.group(2)}"),
    # HEYZO-1234
    (re.compile(r"(?:^|[^A-Za-z0-9])(HEYZO)[-_\s]?(\d{4})(?:[^0-9]|$)", re.IGNORECASE),
     lambda m: f"HEYZO-{m.group(2)}"),
    # Tokyo-Hot n1234 / k1234
    (re.compile(r"(?:^|[^A-Za-z0-9])([nk]\d{4})(?:[^0-9]|$)", re.IGNORECASE),
     lambda m: m.group(1).lower()),
    # S-Cute / 259LUXU-1234 / 200GANA-1234 / 300MIUM-1234
    (re.compile(r"(?:^|[^A-Za-z0-9])(\d{3}[A-Z]{2,6})[-_\s]?(\d{3,5})(?:[^0-9]|$)", re.IGNORECASE),
     lambda m: f"{m.group(1).upper()}-{m.group(2)}"),
    # T28-123 / R18 / S2MBD-001
    (re.compile(r"(?:^|[^A-Za-z0-9])([A-Z]\d{2}|S2MBD|T28|T38)[-_\s]?(\d{3,5})(?:[^0-9]|$)", re.IGNORECASE),
     lambda m: f"{m.group(1).upper()}-{m.group(2)}"),
    # Standard JAV code: ADN-424, SONE-017, SSIS-001, ABP-123, MIDV-123, IPX-789, etc.
    (re.compile(r"(?:^|[^A-Za-z0-9])([A-Z]{2,6})[-_\s]?(\d{3,5})(?:[A-Z])?(?:[^0-9]|$)", re.IGNORECASE),
     lambda m: f"{m.group(1).upper()}-{m.group(2)}"),
]

# Avoid mis-detecting generic words/resolutions as codes
FALSE_PREFIXES = {"HD", "FHD", "UHD", "MP", "AVI", "MKV", "WMV", "MOV", "DVD", "BD", "BR", "X264", "X265", "H264", "H265", "HEVC", "AAC", "AC3", "FPS", "CD", "PART", "DISC", "EP", "CH", "SUB", "CN", "JP", "EN", "UNC"}

# Feature tag detection from filename
SUB_RE = re.compile(r"(?:[-_\s\.\[](?:C|CH|CHS|CHT|CN|SUB)(?:$|[-_\s\.\]])|中字|中文|字幕)", re.IGNORECASE)
UNCENSORED_RE = re.compile(r"(?:[-_\s\.\[](?:U|UC|LTX|LEAK|UNCENSORED)(?:$|[-_\s\.\]])|无码|破解|流出)", re.IGNORECASE)
UHD_RE = re.compile(r"(?:4K|2160P|UHD)", re.IGNORECASE)
FHD_RE = re.compile(r"(?:1080P|FHD)", re.IGNORECASE)
CD_RE = re.compile(r"(?:[-_\s\.](?:CD|DISC|PART)([-_]?(\d+))|[-_]([ABC]))$", re.IGNORECASE)


def extract_code(filename: str) -> str:
    """Extract normalized JAV code from a filename (or empty string if unmatched)."""
    stem = Path(filename).stem
    cleaned = AD_PREFIX_RE.sub("", stem)
    cleaned = DOMAIN_RE.sub(" ", cleaned)
    cleaned = BRACKET_AD_RE.sub(" ", cleaned)
    # Strip leading sequence markers like "hhd800.com@" leftovers
    if "@" in cleaned:
        cleaned = cleaned.split("@", 1)[1]

    for pattern, fmt in CODE_PATTERNS:
        for m in pattern.finditer(cleaned):
            code = fmt(m)
            prefix = code.split("-", 1)[0].upper()
            if prefix in FALSE_PREFIXES:
                continue
            return code
    return ""


def normalize_code(code: str) -> str:
    """Normalize code for exact comparison (uppercase alphanumeric only, stripping leading zeros in number)."""
    raw = (code or "").strip().upper()
    if not raw:
        return ""
    m = re.match(r"^([A-Z0-9]+?)[-_]?0*(\d+)$", raw)
    if m:
        return f"{m.group(1)}{m.group(2)}"
    return re.sub(r"[^A-Z0-9]", "", raw)


def detect_flags(filename: str) -> dict:
    stem = Path(filename).stem
    return {
        "has_sub": bool(SUB_RE.search(stem)),
        "is_uncensored": bool(UNCENSORED_RE.search(stem)),
        "quality": "4K" if UHD_RE.search(stem) else ("1080P" if FHD_RE.search(stem) else ""),
    }


def safe_file_name(name: str, max_len: int = 120) -> str:
    """Sanitize a string so it is safe as a Windows filename."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (name or "").strip())
    cleaned = cleaned.strip(". ")
    if not cleaned:
        return "untitled"
    return cleaned[:max_len]
