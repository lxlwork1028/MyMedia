# -*- coding: utf-8 -*-
"""Metadata translation (Japanese -> Simplified Chinese) with caching & curated glossary."""

from __future__ import annotations

import json
import re
import threading
import urllib.parse
import urllib.request
from pathlib import Path

# Curated glossary for common JAV studios, labels, and genres so names look natural.
GLOSSARY: dict[str, str] = {
    # Studios / Makers
    "アタッカーズ": "Attackers",
    "エスワン ナンバーワンスタイル": "S1 NO.1 STYLE",
    "エスワン": "S1",
    "アイデアポケット": "IdeaPocket",
    "アイポケ": "IdeaPocket",
    "ムーディーズ": "MOODYZ",
    "マドンナ": "Madonna",
    "プレステージ": "PRESTIGE",
    "プレミアム": "PREMIUM",
    "SODクリエイト": "SOD Create",
    "ソフト・オン・デマンド": "SOD",
    "本中": "本中",
    "ダスッ！": "DAS!",
    "ワンズファクトリー": "WANZ FACTORY",
    "kawaii*": "kawaii*",
    "E-BODY": "E-BODY",
    "OPPAI": "OPPAI",
    "Fitch": "Fitch",
    "ROOKIE": "ROOKIE",
    "溜池ゴロー": "溜池五郎",
    "ナンパJAPAN": "Nanpa JAPAN",
    "シロウトTV": "素人TV",
    "ラグジュTV": "LUXU TV",
    "ファレノ": "FALENO",
    "ダリア": "DAHLIA",
    "カリビアンコム": "加勒比 (Caribbeancom)",
    "一本道": "一本道 (1Pondo)",
    "天然むすめ": "天然娘 (10musume)",
    "パコパコママ": "Pacopacomama",
    "HEYZO": "HEYZO",
    # Labels / Tags / Genres
    "ハイビジョン": "高清",
    "4K": "4K",
    "独占配信": "独家发行",
    "単体作品": "单体作品",
    "人妻・主婦": "人妻/主妇",
    "人妻": "人妻",
    "主婦": "主妇",
    "熟女": "熟女",
    "ドラマ": "剧情",
    "スワッピング・夫婦交換": "夫妻交换",
    "寝取り・寝取られ・NTR": "NTR",
    "巨乳": "巨乳",
    "美乳": "美乳",
    "貧乳・微乳": "贫乳",
    "美少女": "美少女",
    "お姉さん": "御姐",
    "ギャル": "辣妹",
    "女子校生": "女学生",
    "女子大生": "女大学生",
    "OL": "OL",
    "ナース": "护士",
    "女教師": "女教师",
    "コスプレ": "角色扮演",
    "制服": "制服",
    "中出し": "中出",
    "顔射": "颜射",
    "潮吹き": "潮吹",
    "ハメ撮り": "自拍/POV",
    "主観": "主观视角",
    "ドキュメンタリー": "纪录片",
    "企画": "企划",
    "ベスト・総集編": "合集/精选",
    "総集編": "合集",
    "デカチン・巨根": "巨根",
    "騎乗位": "骑乘位",
    "パイズリ": "乳交",
    "フェラ": "口交",
    "手コキ": "手交",
    "オナニー": "自慰",
    "3P・4P": "多人(3P/4P)",
    "乱交": "群交",
    "レズ": "百合",
    "辱め": "凌辱",
    "縛り・緊縛": "紧缚",
    "調教": "调教",
    "痴女": "痴女",
    "美脚": "美腿",
    "美尻": "美臀",
    "スレンダー": "苗条",
    "ぽっちゃり": "丰满",
    "色白": "白皙",
    "ミニ系": "娇小",
    "長身": "高挑",
    "ギリモザ": "薄码",
    "デジタルモザイク": "数码马赛克",
    "薄消し": "薄码",
    "大人のドラマ": "成人剧情",
    "未亡人": "未亡人",
    "近親相姦": "家庭伦理",
    "不倫": "出轨",
    "羞恥": "羞耻",
    "露出": "露出",
    "温泉": "温泉",
    "旅行": "旅行",
    "マッサージ": "按摩",
    "エステ": "SPA/美容院",
    "盗撮・のぞき": "偷拍",
    "ナンパ": "搭讪",
    "素人": "素人",
    "デビュー作品": "出道作",
    "引退作品": "引退作",
    "イメージビデオ": "写真视频",
    "VR専用": "VR",
}

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
ASCII_ONLY_RE = re.compile(r"^[\x00-\x7f]*$")
JP_KANA_RE = re.compile(r"[\u3040-\u30ff]")
SEP = "\n<<<__MMSEP__>>>\n"


def _opener(proxy: str):
    if proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Translator:
    """Translates Japanese JAV metadata into Simplified Chinese with persistent cache."""

    def __init__(self, cache_path: Path) -> None:
        self.cache_path = cache_path
        self._lock = threading.RLock()
        self._cache: dict[str, str] = {}
        self._load_cache()

    def _load_cache(self) -> None:
        try:
            if self.cache_path.is_file():
                obj = json.loads(self.cache_path.read_text(encoding="utf-8-sig"))
                if isinstance(obj, dict):
                    self._cache = {str(k): str(v) for k, v in obj.items() if k and v}
        except Exception:
            self._cache = {}

    def _save_cache(self) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            # Keep cache bounded
            if len(self._cache) > 8000:
                items = list(self._cache.items())[-6000:]
                self._cache = dict(items)
            self.cache_path.write_text(json.dumps(self._cache, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _google_translate(self, text: str, proxy: str, timeout: float = 12.0) -> str:
        url = (
            "https://translate.googleapis.com/translate_a/single"
            "?client=gtx&sl=ja&tl=zh-CN&dt=t&q=" + urllib.parse.quote(text)
        )
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with _opener(proxy).open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        if isinstance(data, list) and data and isinstance(data[0], list):
            out = "".join(str(seg[0]) for seg in data[0] if isinstance(seg, list) and seg and seg[0]).strip()
            if out:
                return out
        raise RuntimeError("Google 翻译返回为空")

    @staticmethod
    def _split_for_mymemory(text: str, max_len: int = 380) -> list[str]:
        """Split long text on sentence boundaries so each chunk fits MyMemory's ~500-char limit."""
        s = (text or "").strip()
        if not s:
            return []
        if len(s) <= max_len:
            return [s]
        # Keep delimiters attached to the preceding sentence
        parts = re.split(r"(?<=[。！？!?；;\n])", s)
        chunks: list[str] = []
        buf = ""
        for p in parts:
            if not p:
                continue
            if len(p) > max_len:
                if buf:
                    chunks.append(buf)
                    buf = ""
                # Secondary split on Japanese/Chinese commas or hard slice
                subparts = re.split(r"(?<=[、，,])", p)
                sub = ""
                for sp in subparts:
                    if len(sp) > max_len:
                        if sub:
                            chunks.append(sub)
                            sub = ""
                        for k in range(0, len(sp), max_len):
                            chunks.append(sp[k : k + max_len])
                    elif len(sub) + len(sp) <= max_len:
                        sub += sp
                    else:
                        chunks.append(sub)
                        sub = sp
                if sub:
                    chunks.append(sub)
            elif len(buf) + len(p) <= max_len:
                buf += p
            else:
                chunks.append(buf)
                buf = p
        if buf:
            chunks.append(buf)
        return [c.strip() for c in chunks if c.strip()]

    def _mymemory_single(self, chunk: str, proxy: str, timeout: float = 12.0) -> str:
        url = "https://api.mymemory.translated.net/get?langpair=ja|zh-CN&q=" + urllib.parse.quote(chunk)
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with _opener(proxy).open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        status_code = data.get("responseStatus")
        out = str((data.get("responseData") or {}).get("translatedText") or "").strip()
        low = out.upper()
        if (
            not out
            or str(status_code) not in ("200", "None", "")
            or "MYMEMORY WARNING" in low
            or "QUERY LENGTH LIMIT EXCEEDED" in low
            or "PLEASE SELECT TWO DISTINCT LANGUAGES" in low
        ):
            raise RuntimeError(f"MyMemory 异常: {out[:80] or status_code}")
        return out

    def _mymemory_translate(self, text: str, proxy: str, timeout: float = 12.0) -> str:
        chunks = self._split_for_mymemory(text, max_len=360)
        if not chunks:
            return text
        out_parts: list[str] = []
        for ch in chunks:
            if ASCII_ONLY_RE.match(ch):
                out_parts.append(ch)
                continue
            # Prefer direct (no VPN needed); if direct fails and proxy is set, retry via proxy
            try:
                out_parts.append(self._mymemory_single(ch, "", timeout))
            except Exception:
                if proxy:
                    out_parts.append(self._mymemory_single(ch, proxy, timeout))
                else:
                    raise
        return "".join(out_parts).strip() or text

    def _openai_translate(self, text: str, api_url: str, api_key: str, model: str, proxy: str, timeout: float = 20.0) -> str:
        endpoint = api_url.rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            endpoint += "/chat/completions"
        payload = {
            "model": model or "gpt-4o-mini",
            "temperature": 0.2,
            "messages": [
                {
                    "role": "system",
                    "content": "把以下日文影片元数据准确翻译为自然流畅的简体中文，保持原有分隔符 <<<__MMSEP__>>> 的数量与位置完全不变，不要添加任何解释。",
                },
                {"role": "user", "content": text},
            ],
        }
        headers = {"Content-Type": "application/json", "User-Agent": UA}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        req = urllib.request.Request(endpoint, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with _opener(proxy).open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        choices = data.get("choices") or []
        if choices:
            out = str(((choices[0].get("message") or {}).get("content")) or "").strip()
            if out:
                return out
        raise RuntimeError("OpenAI 翻译返回为空")

    def _translate_raw(self, text: str, provider: str, proxy: str, api_url: str, api_key: str, model: str, timeout: float, allow_batch: bool = False) -> tuple[str, bool]:
        """Return (translated_text, ok_flag)."""
        prov = (provider or "auto").strip().lower()
        if prov == "openai" and api_url:
            try:
                return self._openai_translate(text, api_url, api_key, model, proxy, timeout), True
            except Exception:
                pass
            if not allow_batch:
                try:
                    return self._mymemory_translate(text, proxy, timeout), True
                except Exception:
                    pass
            try:
                return self._google_translate(text, proxy, timeout), True
            except Exception:
                pass
            return text, False

        if prov in ("mymemory", "auto"):
            # For multi-item batches, avoid polluting MyMemory with <<<__MMSEP__>>>; translate item-by-item instead
            if not allow_batch:
                try:
                    return self._mymemory_translate(text, proxy, timeout), True
                except Exception:
                    pass
            # Fallback to Google (try configured proxy first, then direct)
            for p_cand in ([proxy, ""] if proxy else [""]):
                try:
                    return self._google_translate(text, p_cand, timeout), True
                except Exception:
                    continue
            return text, False

        # google_free (default legacy): try Google via proxy (then direct if needed), then always fall back to MyMemory!
        for p_cand in ([proxy, ""] if proxy else [""]):
            try:
                return self._google_translate(text, p_cand, timeout), True
            except Exception:
                continue
        if not allow_batch:
            try:
                return self._mymemory_translate(text, proxy, timeout), True
            except Exception:
                pass
        return text, False

    def translate_many(
        self,
        texts: list[str],
        provider: str = "google_free",
        proxy: str = "",
        api_url: str = "",
        api_key: str = "",
        model: str = "",
        timeout: float = 12.0,
    ) -> list[str]:
        """Translate a list of Japanese strings into Simplified Chinese, preserving order."""
        results = list(texts)
        to_fetch_idx: list[int] = []
        to_fetch_txt: list[str] = []

        with self._lock:
            for i, raw in enumerate(texts):
                s = (raw or "").strip()
                if not s or ASCII_ONLY_RE.match(s):
                    continue
                if s in GLOSSARY:
                    results[i] = GLOSSARY[s]
                    continue
                if s in self._cache:
                    results[i] = self._cache[s]
                    continue
                to_fetch_idx.append(i)
                to_fetch_txt.append(s)

        if not to_fetch_txt:
            return results

        # Batch up to ~1800 chars per request using separator
        chunks: list[tuple[list[int], list[str]]] = []
        cur_i: list[int] = []
        cur_t: list[str] = []
        cur_len = 0
        for idx, txt in zip(to_fetch_idx, to_fetch_txt):
            if cur_t and cur_len + len(txt) + len(SEP) > 1800:
                chunks.append((cur_i, cur_t))
                cur_i, cur_t, cur_len = [], [], 0
            cur_i.append(idx)
            cur_t.append(txt)
            cur_len += len(txt) + len(SEP)
        if cur_t:
            chunks.append((cur_i, cur_t))

        changed = False
        prov = (provider or "auto").strip().lower()
        use_batch = prov in ("google_free", "openai")
        for c_idx, c_txt in chunks:
            if len(c_txt) == 1 or not use_batch:
                for idx, orig in zip(c_idx, c_txt):
                    tr, ok = self._translate_raw(orig, prov, proxy, api_url, api_key, model, timeout, allow_batch=False)
                    tr = tr.strip()
                    if ok and tr and tr != orig:
                        results[idx] = tr
                        with self._lock:
                            self._cache[orig] = tr
                        changed = True
                continue
            joined = SEP.join(c_txt)
            tr_joined, ok = self._translate_raw(joined, prov, proxy, api_url, api_key, model, timeout, allow_batch=True)
            parts = [p.strip() for p in re.split(r"\s*<<<__MMSEP__>>>\s*", tr_joined)] if ok else []
            if ok and len(parts) == len(c_txt):
                for idx, orig, tr in zip(c_idx, c_txt, parts):
                    if tr:
                        results[idx] = tr
                        if tr != orig:
                            with self._lock:
                                self._cache[orig] = tr
                            changed = True
            else:
                # Fallback: translate items individually (with MyMemory chunking for long summaries!)
                for idx, orig in zip(c_idx, c_txt):
                    tr, item_ok = self._translate_raw(orig, prov, proxy, api_url, api_key, model, timeout, allow_batch=False)
                    tr = tr.strip()
                    if item_ok and tr and tr != orig:
                        results[idx] = tr
                        with self._lock:
                            self._cache[orig] = tr
                        changed = True

        if changed:
            with self._lock:
                self._save_cache()
        return results

    def translate_metadata(
        self,
        meta: dict,
        provider: str = "google_free",
        proxy: str = "",
        api_url: str = "",
        api_key: str = "",
        model: str = "",
        timeout: float = 12.0,
    ) -> tuple[dict, bool]:
        """Return (updated_meta, changed_flag). Keeps original_title in Japanese & actors unchanged."""
        out = dict(meta)
        orig_title = str(out.get("original_title") or out.get("title") or "").strip()
        if orig_title:
            out["original_title"] = orig_title

        # Build list of translatable fields (do NOT translate actor names!)
        genres = [str(g).strip() for g in (out.get("genres") or []) if str(g).strip()]
        fields = [
            ("title", str(out.get("title") or "")),
            ("summary", str(out.get("summary") or "")),
            ("maker", str(out.get("maker") or "")),
            ("label", str(out.get("label") or "")),
            ("series", str(out.get("series") or "")),
        ]
        texts = [val for _, val in fields] + genres
        translated = self.translate_many(
            texts,
            provider=provider,
            proxy=proxy,
            api_url=api_url,
            api_key=api_key,
            model=model,
            timeout=timeout,
        )

        changed = False
        for i, (key, old_val) in enumerate(fields):
            new_val = translated[i]
            if new_val and new_val != old_val:
                out[key] = new_val
                changed = True

        new_genres: list[str] = []
        seen_g: set[str] = set()
        for g_old, g_new in zip(genres, translated[len(fields):]):
            g_final = (g_new or g_old).strip()
            if g_final and g_final not in seen_g:
                seen_g.add(g_final)
                new_genres.append(g_final)
            if g_final != g_old:
                changed = True
        out["genres"] = new_genres
        return out, changed

    @staticmethod
    def needs_translation(meta: dict) -> bool:
        """Check if any metadata field still contains Japanese kana."""
        for key in ("title", "summary", "maker", "label", "series"):
            val = str(meta.get(key) or "")
            if JP_KANA_RE.search(val):
                return True
        for g in meta.get("genres") or []:
            if str(g) in GLOSSARY and GLOSSARY[str(g)] != str(g):
                return True
            if JP_KANA_RE.search(str(g)):
                return True
        return False
