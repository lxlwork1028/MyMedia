# -*- coding: utf-8 -*-
"""MetaTube scraper daemon manager and /info metadata/poster writer & reader."""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.dom import minidom

from code_parser import detect_flags, normalize_code, safe_file_name
from config_manager import ConfigManager, resolve_proxy
from database import LibraryDB
from subtitle_scraper import fetch_chinese_subtitle, find_existing_subtitle, is_valid_chinese_subtitle_file
from translator import Translator


def _find_free_port(preferred: int) -> int:
    for cand in (preferred, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", cand))
                return int(s.getsockname()[1])
        except OSError:
            continue
    return preferred


def _create_windows_job_object():
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class BASIC_LIMIT(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class EXT_LIMIT(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BASIC_LIMIT),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = EXT_LIMIT()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(job)
            return None
        return (k32, job)
    except Exception:
        return None


def _assign_job(job_handle, proc: subprocess.Popen) -> None:
    if not job_handle or os.name != "nt":
        return
    try:
        k32, job = job_handle
        k32.AssignProcessToJobObject(job, int(proc._handle))
    except Exception:
        pass


def _info_dir_for(movie: dict, config: ConfigManager) -> Path:
    sub = config.snapshot()["library"]["info_subdir"]
    p = Path(movie["media_dir"]) / sub
    p.mkdir(parents=True, exist_ok=True)
    return p


def find_local_image(info_dir: Path, stem: str, suffix: str) -> str:
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        cand = info_dir / f"{stem}{suffix}{ext}"
        if cand.is_file() and cand.stat().st_size > 200:
            return str(cand)
    return ""


def find_local_actor_avatar(info_dir: Path, actor_name: str) -> str:
    safe = safe_file_name(actor_name)
    adir = info_dir / "actors"
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        cand = adir / f"{safe}{ext}"
        if cand.is_file() and cand.stat().st_size > 200:
            return str(cand)
    return ""


def write_nfo(nfo_path: Path, meta: dict, poster_name: str = "", fanart_name: str = "") -> None:
    """Write Jellyfin/Kodi-compatible movie XML NFO into /info/."""
    root = ET.Element("movie")

    def add(tag: str, val: str | int | float | None) -> None:
        if val is None or str(val) == "":
            return
        el = ET.SubElement(root, tag)
        el.text = str(val)

    code = str(meta.get("code") or meta.get("number") or "").strip()
    title = str(meta.get("title") or "").strip()
    display_title = f"{code} {title}".strip() if code and not title.upper().startswith(code.upper()) else (title or code)

    add("title", display_title)
    add("originaltitle", meta.get("original_title") or title)
    add("sorttitle", code or display_title)
    add("num", code)
    if code:
        uid = ET.SubElement(root, "uniqueid", {"type": "jav", "default": "true"})
        uid.text = code
    add("plot", meta.get("summary") or "")
    add("outline", meta.get("summary") or "")
    rdate = str(meta.get("release_date") or "")[:10]
    add("premiered", rdate)
    add("releasedate", rdate)
    if rdate[:4].isdigit():
        add("year", rdate[:4])
    elif meta.get("year"):
        add("year", meta["year"])
    if int(meta.get("runtime") or 0) > 0:
        add("runtime", int(meta["runtime"]))
    score = float(meta.get("score") or 0)
    if score > 0:
        add("rating", round(score, 2))
        add("criticrating", round(score * 10, 1))
    add("studio", meta.get("maker") or "")
    add("maker", meta.get("maker") or "")
    add("label", meta.get("label") or "")
    add("director", meta.get("director") or "")
    series = str(meta.get("series") or "").strip()
    if series:
        s_el = ET.SubElement(root, "set")
        n_el = ET.SubElement(s_el, "name")
        n_el.text = series
    for g in meta.get("genres") or []:
        if str(g).strip():
            add("genre", str(g).strip())
            add("tag", str(g).strip())
    if meta.get("maker"):
        add("tag", meta["maker"])
    if series:
        add("tag", series)
    for actor in meta.get("actors") or []:
        name = str(actor).strip()
        if not name:
            continue
        a_el = ET.SubElement(root, "actor")
        ET.SubElement(a_el, "name").text = name
        ET.SubElement(a_el, "type").text = "Actor"
        thumb = f"actors/{safe_file_name(name)}.jpg"
        ET.SubElement(a_el, "thumb").text = thumb
    if poster_name or fanart_name:
        art = ET.SubElement(root, "art")
        if poster_name:
            ET.SubElement(art, "poster").text = poster_name
        if fanart_name:
            ET.SubElement(art, "fanart").text = fanart_name
    add("provider", meta.get("provider") or "")
    add("providerid", meta.get("provider_id") or "")
    add("website", meta.get("homepage") or "")

    raw_xml = ET.tostring(root, encoding="utf-8")
    pretty = minidom.parseString(raw_xml).toprettyxml(indent="  ", encoding="utf-8")
    nfo_path.write_bytes(pretty)


def read_local_info(info_dir: Path, info_key: str) -> tuple[dict | None, str, str, dict[str, str]]:
    """Read local JSON/NFO + poster/fanart/actor avatars from /info directory."""
    meta: dict | None = None
    json_path = info_dir / f"{info_key}.json"
    nfo_path = info_dir / f"{info_key}.nfo"

    if json_path.is_file():
        try:
            obj = json.loads(json_path.read_text(encoding="utf-8-sig"))
            if isinstance(obj, dict):
                meta = obj
        except Exception:
            meta = None

    if meta is None and nfo_path.is_file():
        try:
            tree = ET.parse(nfo_path)
            root = tree.getroot()
            txt = lambda tag: (root.findtext(tag) or "").strip()
            actors = [
                (a.findtext("name") or "").strip()
                for a in root.findall("actor")
                if (a.findtext("name") or "").strip()
            ]
            genres = list(dict.fromkeys([
                (el.text or "").strip()
                for el in (root.findall("genre") + root.findall("tag"))
                if (el.text or "").strip()
            ]))
            set_el = root.find("set")
            series = (set_el.findtext("name") or "").strip() if set_el is not None else ""
            if not series and set_el is not None and set_el.text:
                series = set_el.text.strip()
            runtime = 0
            try:
                runtime = int(txt("runtime") or 0)
            except ValueError:
                pass
            score = 0.0
            try:
                score = float(txt("rating") or 0)
            except ValueError:
                pass
            meta = {
                "code": txt("num") or info_key,
                "title": txt("originaltitle") or txt("title"),
                "original_title": txt("originaltitle") or txt("title"),
                "summary": txt("plot") or txt("outline"),
                "director": txt("director"),
                "maker": txt("studio") or txt("maker"),
                "label": txt("label"),
                "series": series,
                "release_date": (txt("premiered") or txt("releasedate"))[:10],
                "runtime": runtime,
                "score": score,
                "actors": actors,
                "genres": genres,
                "provider": txt("provider") or "local",
                "provider_id": txt("providerid"),
                "homepage": txt("website"),
            }
        except Exception:
            meta = None

    poster = find_local_image(info_dir, info_key, "-poster")
    fanart = find_local_image(info_dir, info_key, "-fanart")
    actor_avatars: dict[str, str] = {}
    if meta:
        for actor in meta.get("actors") or []:
            av = find_local_actor_avatar(info_dir, str(actor))
            if av:
                actor_avatars[str(actor)] = av
    return meta, poster, fanart, actor_avatars


def write_local_info(
    info_dir: Path,
    info_key: str,
    meta: dict,
    poster_path: str = "",
    fanart_path: str = "",
) -> None:
    info_dir.mkdir(parents=True, exist_ok=True)
    json_path = info_dir / f"{info_key}.json"
    json_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    p_name = Path(poster_path).name if poster_path else ""
    f_name = Path(fanart_path).name if fanart_path else ""
    write_nfo(info_dir / f"{info_key}.nfo", meta, poster_name=p_name, fanart_name=f_name)


def _ext_from_content_type(ct: str) -> str:
    low = (ct or "").lower()
    if "png" in low:
        return ".png"
    if "webp" in low:
        return ".webp"
    return ".jpg"


class ScraperManager:
    """Manages MetaTube Server (builtin or external) and performs metadata scraping."""

    def __init__(self, bin_dir: Path, data_dir: Path, config: ConfigManager, db: LibraryDB) -> None:
        self.bin_dir = bin_dir
        self.data_dir = data_dir
        self.log_path = data_dir / "logs" / "metatube.log"
        self.config = config
        self.db = db
        self.translator = Translator(data_dir / "translate_cache.json")
        self.job_handle = _create_windows_job_object()
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._log_file = None
        self._builtin_port = 18190
        self._builtin_token = secrets.token_hex(16)
        self._active_proxy = ""
        self.last_error = ""
        self._stopping = False

    def _endpoint(self) -> tuple[str, str]:
        sc = self.config.snapshot()["scraper"]
        if sc["mode"] == "external":
            return sc["external_url"].rstrip("/"), sc["external_token"]
        if sc["mode"] == "builtin":
            return f"http://127.0.0.1:{self._builtin_port}", self._builtin_token
        return "", ""

    def start(self) -> bool:
        sc = self.config.snapshot()["scraper"]
        if sc["mode"] != "builtin":
            self.last_error = ""
            return True

        with self._lock:
            self._stopping = False
            if self._proc and self._proc.poll() is None:
                return True
            exe = self.bin_dir / "metatube-server.exe"
            if not exe.exists():
                self.last_error = f"找不到内置刮削引擎：{exe.name}"
                return False

            self._builtin_port = _find_free_port(int(sc["builtin_port"]))
            self._active_proxy = resolve_proxy(sc["proxy"])
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self._close_log()
            self._log_file = open(self.log_path, "ab")

            env = os.environ.copy()
            if self._active_proxy:
                env["HTTP_PROXY"] = self._active_proxy
                env["HTTPS_PROXY"] = self._active_proxy
                env["http_proxy"] = self._active_proxy
                env["https_proxy"] = self._active_proxy
                env["NO_PROXY"] = "127.0.0.1,localhost"
            else:
                for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                    env.pop(k, None)

            timeout_s = max(10, int(sc["timeout_seconds"]))
            cmd = [
                str(exe),
                "-bind", "127.0.0.1",
                "-port", str(self._builtin_port),
                "-token", self._builtin_token,
                "-request-timeout", f"{timeout_s}s",
            ]
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            try:
                self._proc = subprocess.Popen(
                    cmd,
                    cwd=str(self.data_dir),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=self._log_file,
                    stderr=subprocess.STDOUT,
                    creationflags=flags,
                )
                _assign_job(self.job_handle, self._proc)
                self.last_error = ""
            except OSError as exc:
                self.last_error = f"启动刮削引擎失败：{exc}"
                self._close_log()
                return False

        deadline = time.time() + 10.0
        while time.time() < deadline:
            if self._proc and self._proc.poll() is not None:
                self.last_error = "内置刮削引擎异常退出，请查看 data/logs/metatube.log"
                return False
            if self.is_healthy():
                return True
            time.sleep(0.25)
        self.last_error = "内置刮削引擎启动超时"
        return False

    def _close_log(self) -> None:
        if self._log_file:
            try:
                self._log_file.close()
            except OSError:
                pass
            self._log_file = None

    def stop(self) -> None:
        with self._lock:
            self._stopping = True
            proc = self._proc
            self._proc = None
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
        with self._lock:
            self._close_log()

    def restart(self) -> bool:
        self.stop()
        return self.start()

    def _http_get_json(self, path: str, timeout: float = 25.0) -> dict:
        base, tok = self._endpoint()
        if not base:
            raise RuntimeError("当前刮削模式未启用在线刮削")
        headers = {"Accept": "application/json"}
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        req = urllib.request.Request(base + path, headers=headers)
        # Never use proxy for local MetaTube server
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)

    def _http_get_bytes(self, url: str, use_external_proxy: bool = False, timeout: float = 20.0) -> tuple[bytes, str]:
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        if use_external_proxy:
            proxy = resolve_proxy(self.config.snapshot()["scraper"]["proxy"])
            ph = urllib.request.ProxyHandler({"http": proxy, "https": proxy}) if proxy else urllib.request.ProxyHandler({})
        else:
            _, tok = self._endpoint()
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
            ph = urllib.request.ProxyHandler({})
        opener = urllib.request.build_opener(ph)
        req = urllib.request.Request(url, headers=headers)
        with opener.open(req, timeout=timeout) as resp:
            ct = resp.headers.get("Content-Type", "image/jpeg")
            data = resp.read()
            if len(data) < 200:
                raise RuntimeError("返回图片过小或无效")
            return data, ct

    def is_healthy(self) -> bool:
        sc = self.config.snapshot()["scraper"]
        if sc["mode"] == "local_only":
            return True
        try:
            res = self._http_get_json("/v1/providers", timeout=3.0)
            return isinstance(res, dict) and "data" in res
        except Exception:
            return False

    def get_status(self) -> dict:
        sc = self.config.snapshot()["scraper"]
        online = self.is_healthy() if sc["mode"] != "local_only" else True
        return {
            "mode": sc["mode"],
            "online": online,
            "proxy": resolve_proxy(sc["proxy"]) or "direct",
            "error": "" if online else self.last_error,
        }

    def search_candidates(self, query: str) -> list[dict]:
        """Search movie candidates by code or keyword."""
        sc = self.config.snapshot()["scraper"]
        if sc["mode"] == "local_only":
            return []
        timeout = float(sc["timeout_seconds"])
        q = urllib.parse.quote(query.strip())
        res = self._http_get_json(f"/v1/movies/search?q={q}&fallback=true", timeout=timeout)
        items = res.get("data") or []
        return self._rank_candidates(items, query)

    def _rank_candidates(self, items: list[dict], target_code: str) -> list[dict]:
        target_norm = normalize_code(target_code)
        pref = [p.lower() for p in self.config.get_providers()]

        def score_item(it: dict) -> tuple:
            num_norm = normalize_code(str(it.get("number") or ""))
            exact = 1 if (target_norm and num_norm == target_norm) else 0
            title = str(it.get("title") or "")
            is_outlet = 1 if any(w in title for w in ("アウトレット", "プレコレ", "復刻", "BEST", "ベスト", "総集編")) else 0
            has_actors = 1 if (it.get("actors") or []) else 0
            prov = str(it.get("provider") or "").lower()
            prov_rank = pref.index(prov) if prov in pref else 999
            return (-exact, is_outlet, -has_actors, prov_rank)

        return sorted(
            [it for it in items if isinstance(it, dict) and it.get("provider") and it.get("id")],
            key=score_item,
        )

    def _download_movie_images(
        self,
        info_dir: Path,
        info_key: str,
        provider: str,
        provider_id: str,
        fetch_fanart: bool,
    ) -> tuple[str, str]:
        base, _ = self._endpoint()
        poster_path = ""
        fanart_path = ""
        enc_p = urllib.parse.quote(provider, safe="")
        enc_id = urllib.parse.quote(provider_id, safe="")
        timeout = float(self.config.snapshot()["scraper"]["timeout_seconds"])

        # Primary (poster)
        try:
            data, ct = self._http_get_bytes(f"{base}/v1/images/primary/{enc_p}/{enc_id}", timeout=timeout)
            ext = _ext_from_content_type(ct)
            out = info_dir / f"{info_key}-poster{ext}"
            out.write_bytes(data)
            poster_path = str(out)
        except Exception:
            pass

        # Backdrop (fanart)
        if fetch_fanart:
            try:
                data, ct = self._http_get_bytes(f"{base}/v1/images/backdrop/{enc_p}/{enc_id}", timeout=timeout)
                ext = _ext_from_content_type(ct)
                out = info_dir / f"{info_key}-fanart{ext}"
                out.write_bytes(data)
                fanart_path = str(out)
            except Exception:
                pass

        return poster_path, fanart_path

    def _fetch_actor_avatar(self, info_dir: Path, actor_name: str) -> str:
        existing = find_local_actor_avatar(info_dir, actor_name)
        if existing:
            return existing
        try:
            q = urllib.parse.quote(actor_name.strip())
            res = self._http_get_json(f"/v1/actors/search?q={q}&fallback=true", timeout=15.0)
            data = res.get("data") or []
            for item in data:
                if not isinstance(item, dict):
                    continue
                imgs = item.get("images") or []
                for img_url in imgs[:4]:
                    try:
                        raw, ct = self._http_get_bytes(str(img_url), use_external_proxy=True, timeout=12.0)
                        adir = info_dir / "actors"
                        adir.mkdir(parents=True, exist_ok=True)
                        ext = _ext_from_content_type(ct)
                        out = adir / f"{safe_file_name(actor_name)}{ext}"
                        out.write_bytes(raw)
                        return str(out)
                    except Exception:
                        continue
        except Exception:
            pass
        return ""

    def scrape_movie(
        self,
        movie_id: int,
        provider: str = "",
        provider_id: str = "",
        force_query: str = "",
    ) -> tuple[bool, str]:
        movie = self.db.get_movie(movie_id)
        if not movie:
            return False, "影片记录不存在"

        sc = self.config.snapshot()["scraper"]
        info_dir = _info_dir_for(movie, self.config)
        info_key = movie["info_key"] or safe_file_name(Path(movie["file_name"]).stem)

        # In local_only mode, only import from /info folder
        if sc["mode"] == "local_only":
            meta, poster, fanart, avatars = read_local_info(info_dir, info_key)
            if meta:
                self.db.apply_metadata(movie_id, meta, poster, fanart, avatars, scraped=True)
                return True, "已从本地 /info 导入"
            self.db.set_scrape_error(movie_id, "not_found", "local_only 模式下未找到本地 NFO/JSON")
            return False, "未找到本地 NFO/JSON"

        if not self.is_healthy() and sc["mode"] == "builtin":
            self.start()

        query = (force_query or movie["code"] or "").strip()
        if not (provider and provider_id):
            if not query:
                self.db.set_scrape_error(movie_id, "no_code", "文件名未识别出番号，请手动搜索")
                return False, "文件名未识别出番号"
            try:
                candidates = self.search_candidates(query)
            except Exception as exc:
                self.db.set_scrape_error(movie_id, "error", f"搜索失败：{exc}")
                return False, f"搜索失败：{exc}"
            if not candidates:
                self.db.set_scrape_error(movie_id, "not_found", f"未找到 {query} 的刮削结果")
                return False, f"未找到 {query} 的刮削结果"
            # Pick best exact match (prefer exact code match)
            best = candidates[0]
            target_norm = normalize_code(query)
            if target_norm and normalize_code(str(best.get("number") or "")) != target_norm:
                # If no exact match exists, still fail gracefully instead of polluting with wrong movie (e.g. ADN-031 -> ADN-310)
                self.db.set_scrape_error(movie_id, "not_found", f"仅找到近似结果（{best.get('number')}），未精准匹配 {query}，请手动选择")
                return False, f"未找到精准匹配 {query} 的结果，请手动选择"
            provider = str(best["provider"])
            provider_id = str(best["id"])

        try:
            enc_p = urllib.parse.quote(provider, safe="")
            enc_id = urllib.parse.quote(provider_id, safe="")
            det_res = self._http_get_json(f"/v1/movies/{enc_p}/{enc_id}", timeout=float(sc["timeout_seconds"]))
            det = det_res.get("data")
            if not isinstance(det, dict):
                raise RuntimeError("返回详情为空")
        except Exception as exc:
            self.db.set_scrape_error(movie_id, "error", f"拉取详情失败：{exc}")
            return False, f"拉取详情失败：{exc}"

        meta = {
            "code": str(det.get("number") or query).strip(),
            "title": str(det.get("title") or "").strip(),
            "original_title": str(det.get("title") or "").strip(),
            "summary": str(det.get("summary") or "").strip(),
            "director": str(det.get("director") or "").strip(),
            "maker": str(det.get("maker") or "").strip(),
            "label": str(det.get("label") or "").strip(),
            "series": str(det.get("series") or "").strip(),
            "release_date": str(det.get("release_date") or "")[:10],
            "runtime": int(det.get("runtime") or 0),
            "score": float(det.get("score") or 0.0),
            "actors": [str(a).strip() for a in (det.get("actors") or []) if str(a).strip()],
            "genres": [str(g).strip() for g in (det.get("genres") or []) if str(g).strip()],
            "preview_images": det.get("preview_images") or [],
            "provider": str(det.get("provider") or provider),
            "provider_id": str(det.get("id") or provider_id),
            "homepage": str(det.get("homepage") or ""),
        }

        # Auto-translate Japanese metadata to Simplified Chinese (keep original_title & actors intact)
        if sc.get("auto_translate_zh", True):
            try:
                meta, _ = self._translate_meta(meta)
            except Exception:
                pass

        # Download poster & fanart into <media_dir>/info/
        poster_path, fanart_path = self._download_movie_images(
            info_dir=info_dir,
            info_key=info_key,
            provider=provider,
            provider_id=provider_id,
            fetch_fanart=bool(sc["fetch_fanart"]),
        )
        # If backdrop failed, fall back to existing local poster/fanart
        if not poster_path:
            poster_path = find_local_image(info_dir, info_key, "-poster")
        if not fanart_path:
            fanart_path = find_local_image(info_dir, info_key, "-fanart")

        # Write JSON & NFO into <media_dir>/info/
        write_local_info(info_dir, info_key, meta, poster_path=poster_path, fanart_path=fanart_path)

        # Fetch actor avatars into <media_dir>/info/actors/
        actor_avatars: dict[str, str] = {}
        if sc["fetch_actor_avatars"]:
            for actor_name in meta["actors"][:6]:
                av = self._fetch_actor_avatar(info_dir, actor_name)
                if av:
                    actor_avatars[actor_name] = av

        self.db.apply_metadata(movie_id, meta, poster_path, fanart_path, actor_avatars, scraped=True)
        sub_note = ""
        if sc.get("auto_scrape_subtitles", True):
            sub_ok, sub_msg = self.scrape_subtitle(movie_id, force=False)
            if sub_ok:
                sub_note = f" · {sub_msg}"
        return True, f"刮削成功（{meta['provider']}：{meta['code']}）{sub_note}"

    def _translate_meta(self, meta: dict) -> tuple[dict, bool]:
        sc = self.config.snapshot()["scraper"]
        proxy = resolve_proxy(sc.get("proxy", "auto"))
        return self.translator.translate_metadata(
            meta,
            provider=str(sc.get("translate_provider") or "google_free"),
            proxy=proxy,
            api_url=str(sc.get("translate_api_url") or ""),
            api_key=str(sc.get("translate_api_key") or ""),
            model=str(sc.get("translate_model") or "gpt-4o-mini"),
            timeout=min(25.0, float(sc.get("timeout_seconds") or 20)),
        )

    def translate_movie(self, movie_id: int, force: bool = False) -> tuple[bool, str]:
        movie = self.db.get_movie(movie_id)
        if not movie:
            return False, "影片不存在"
        info_dir = _info_dir_for(movie, self.config)
        info_key = movie["info_key"] or safe_file_name(Path(movie["file_name"]).stem)
        local_meta, poster, fanart, avatars = read_local_info(info_dir, info_key)
        meta = dict(local_meta) if local_meta else {
            "code": movie["code"],
            "title": movie["title"],
            "original_title": movie["original_title"] or movie["title"],
            "summary": movie["summary"],
            "director": movie["director"],
            "maker": movie["maker"],
            "label": movie["label"],
            "series": movie["series"],
            "release_date": movie["release_date"],
            "runtime": movie["runtime"],
            "score": movie["score"],
            "actors": [a["name"] for a in movie["actors"]],
            "genres": list(movie["genres"]),
            "preview_images": movie["preview_images"],
            "provider": movie["provider"],
            "provider_id": movie["provider_id"],
            "homepage": movie["homepage"],
        }
        # Always keep latest DB canonical actor list when re-translating
        if movie.get("actors"):
            meta["actors"] = [a["name"] for a in movie["actors"]]

        if not force and not Translator.needs_translation(meta):
            return True, "已是中文，无需翻译"

        new_meta, changed = self._translate_meta(meta)
        if not changed:
            if Translator.needs_translation(meta):
                return False, "翻译服务未返回新结果，请检查网络或代理设置"
            return True, "已是中文，无需翻译"

        final_poster = poster or movie["poster_path"]
        final_fanart = fanart or movie["fanart_path"]
        write_local_info(info_dir, info_key, new_meta, poster_path=final_poster, fanart_path=final_fanart)
        for a in new_meta.get("actors") or []:
            av = find_local_actor_avatar(info_dir, str(a))
            if av:
                avatars[str(a)] = av
        self.db.apply_metadata(movie_id, new_meta, final_poster, final_fanart, avatars, scraped=bool(movie["scraped"]))
        return True, "已翻译为简体中文并更新 /info"

    def sync_movie_info_files(self, movie_id: int) -> None:
        """Rewrite /info/<key>.json and .nfo to keep canonical actor names in sync after merge/rename."""
        movie = self.db.get_movie(movie_id)
        if not movie or not movie.get("scraped"):
            return
        info_dir = _info_dir_for(movie, self.config)
        info_key = movie["info_key"] or safe_file_name(Path(movie["file_name"]).stem)
        local_meta, poster, fanart, _ = read_local_info(info_dir, info_key)
        meta = dict(local_meta) if local_meta else {
            "code": movie["code"],
            "title": movie["title"],
            "original_title": movie["original_title"] or movie["title"],
            "summary": movie["summary"],
            "director": movie["director"],
            "maker": movie["maker"],
            "label": movie["label"],
            "series": movie["series"],
            "release_date": movie["release_date"],
            "runtime": movie["runtime"],
            "score": movie["score"],
            "genres": list(movie["genres"]),
            "preview_images": movie["preview_images"],
            "provider": movie["provider"],
            "provider_id": movie["provider_id"],
            "homepage": movie["homepage"],
        }
        meta["actors"] = [a["name"] for a in movie["actors"]]
        write_local_info(
            info_dir,
            info_key,
            meta,
            poster_path=poster or movie["poster_path"],
            fanart_path=fanart or movie["fanart_path"],
        )

    def scrape_subtitle(self, movie_id: int, force: bool = False) -> tuple[bool, str]:
        movie = self.db.get_movie(movie_id)
        if not movie:
            return False, "影片不存在"
        lib = self.config.snapshot()["library"]
        sc = self.config.snapshot()["scraper"]
        info_dir = _info_dir_for(movie, self.config)
        info_key = movie["info_key"] or safe_file_name(Path(movie["file_name"]).stem)

        # Helper to remove an invalid auto-scraped non-Chinese subtitle if present
        def _purge_invalid_auto_sub() -> bool:
            is_manual = str(movie.get("subtitle_source") or "").lower() == "manual"
            if is_manual:
                return False
            removed = False
            cand_paths = []
            if movie.get("subtitle_path"):
                cand_paths.append(Path(str(movie["subtitle_path"])))
            cand_paths.append(info_dir / f"{info_key}.srt")
            for cp in cand_paths:
                try:
                    if cp.is_file() and cp.parent.resolve() == info_dir.resolve() and not is_valid_chinese_subtitle_file(cp):
                        cp.unlink(missing_ok=True)
                        removed = True
                except OSError:
                    pass
            return removed

        if not force:
            existing = find_existing_subtitle(movie, lib["info_subdir"])
            if existing:
                self.db.set_subtitle(movie_id, existing, source=movie.get("subtitle_source") or "local", status="ok")
                return True, "已存在本地字幕"

        if sc["mode"] == "local_only":
            if _purge_invalid_auto_sub():
                flags = detect_flags(movie["file_name"])
                self.db.clear_subtitle(movie_id, status="not_found", clear_has_sub=not flags["has_sub"])
                return False, "已清理无效的非中文字幕"
            return False, "当前为 local_only 模式，不联网刮削字幕"

        code = (movie["code"] or "").strip()
        if not code:
            self.db.set_subtitle(movie_id, "", source="", status="not_found")
            return False, "未识别出番号，无法自动刮削字幕"

        proxy = resolve_proxy(sc["proxy"])
        sources = self.config.get_subtitle_sources()
        timeout = min(20.0, float(sc["timeout_seconds"]))
        srt_text, src_label = fetch_chinese_subtitle(code, sources=sources, proxy=proxy, timeout=timeout)
        if not srt_text:
            purged = _purge_invalid_auto_sub()
            flags = detect_flags(movie["file_name"])
            if purged or (movie.get("subtitle_path") and str(movie.get("subtitle_source") or "").lower() != "manual" and not is_valid_chinese_subtitle_file(Path(str(movie["subtitle_path"])))):
                self.db.clear_subtitle(movie_id, status="not_found", clear_has_sub=not flags["has_sub"])
                return False, f"未找到 {code} 的中文字幕（已移除原非中文字幕）"
            self.db.set_subtitle(movie_id, "", source="", status="not_found")
            return False, f"未找到 {code} 的中文字幕"

        out = info_dir / f"{info_key}.srt"
        out.write_text(srt_text, encoding="utf-8", newline="\n")
        self.db.set_subtitle(movie_id, str(out), source=src_label, status="ok")
        return True, f"已刮削中文字幕（{src_label}）"

    def save_manual_metadata(self, movie_id: int, updates: dict) -> tuple[bool, str]:
        movie = self.db.get_movie(movie_id)
        if not movie:
            return False, "影片不存在"
        info_dir = _info_dir_for(movie, self.config)
        info_key = movie["info_key"] or safe_file_name(Path(movie["file_name"]).stem)

        def _split_list(val) -> list[str]:
            if isinstance(val, list):
                return [str(x).strip() for x in val if str(x).strip()]
            raw = str(val or "").replace("，", ",").replace(";", ",").replace("\n", ",")
            return [x.strip() for x in raw.split(",") if x.strip()]

        meta = {
            "code": str(updates.get("code", movie["code"])).strip(),
            "title": str(updates.get("title", movie["title"])).strip(),
            "original_title": str(updates.get("original_title", movie["original_title"])).strip(),
            "summary": str(updates.get("summary", movie["summary"])).strip(),
            "director": str(updates.get("director", movie["director"])).strip(),
            "maker": str(updates.get("maker", movie["maker"])).strip(),
            "label": str(updates.get("label", movie["label"])).strip(),
            "series": str(updates.get("series", movie["series"])).strip(),
            "release_date": str(updates.get("release_date", movie["release_date"])).strip()[:10],
            "runtime": int(updates.get("runtime", movie["runtime"]) or 0),
            "score": float(updates.get("score", movie["score"]) or 0.0),
            "actors": _split_list(updates["actors"]) if "actors" in updates else [a["name"] for a in movie["actors"]],
            "genres": _split_list(updates["genres"]) if "genres" in updates else list(movie["genres"]),
            "preview_images": movie["preview_images"],
            "provider": movie["provider"] or "manual",
            "provider_id": movie["provider_id"],
            "homepage": movie["homepage"],
        }
        write_local_info(info_dir, info_key, meta, poster_path=movie["poster_path"], fanart_path=movie["fanart_path"])
        actor_avatars = {a: find_local_actor_avatar(info_dir, a) for a in meta["actors"]}
        actor_avatars = {k: v for k, v in actor_avatars.items() if v}
        self.db.apply_metadata(movie_id, meta, movie["poster_path"], movie["fanart_path"], actor_avatars, scraped=True)
        return True, "已保存到 /info 并更新数据库"
