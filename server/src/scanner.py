# -*- coding: utf-8 -*-
"""Recursive library scanner and background auto-scrape worker."""

from __future__ import annotations

import os
import queue
import threading
import time
from pathlib import Path

from code_parser import detect_flags, extract_code, safe_file_name
from config_manager import ConfigManager
from database import LibraryDB
from scraper import ScraperManager, read_local_info
from subtitle_scraper import find_existing_subtitle


class LibraryScanner:
    def __init__(self, config: ConfigManager, db: LibraryDB, scraper: ScraperManager) -> None:
        self.config = config
        self.db = db
        self.scraper = scraper
        self._stop_event = threading.Event()
        self._scan_lock = threading.Lock()
        self._scrape_queue: queue.Queue[tuple[int, bool]] = queue.Queue()
        self._queued_ids: set[int] = set()
        self._q_lock = threading.Lock()

        self._status_lock = threading.Lock()
        self._scanning = False
        self._scraping = False
        self._current_item = ""
        self._last_scan_at = 0.0
        self._last_scan_summary = ""
        self._scraped_ok = 0
        self._scraped_fail = 0
        self._recent_logs: list[str] = []

        self._watch_thread: threading.Thread | None = None
        self._scrape_thread: threading.Thread | None = None

    def _log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        with self._status_lock:
            self._recent_logs.append(line)
            if len(self._recent_logs) > 40:
                self._recent_logs = self._recent_logs[-40:]

    def start(self) -> None:
        self._stop_event.clear()
        self._scrape_thread = threading.Thread(target=self._scrape_loop, daemon=True)
        self._scrape_thread.start()
        self._watch_thread = threading.Thread(target=self._watch_loop, daemon=True)
        self._watch_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        try:
            self._scrape_queue.put_nowait((-1, False))
        except Exception:
            pass

    def get_status(self) -> dict:
        with self._status_lock:
            return {
                "scanning": self._scanning,
                "scraping": self._scraping,
                "current_item": self._current_item,
                "queue_size": self._scrape_queue.qsize(),
                "last_scan_at": self._last_scan_at,
                "last_scan_summary": self._last_scan_summary,
                "scraped_ok": self._scraped_ok,
                "scraped_fail": self._scraped_fail,
                "logs": list(self._recent_logs[-12:]),
            }

    def trigger_scan_async(self, scrape_after: bool | None = None) -> None:
        threading.Thread(target=self.scan_now, args=(scrape_after,), daemon=True).start()

    def enqueue_scrape(self, movie_ids: list[int], force: bool = False) -> int:
        added = 0
        with self._q_lock:
            for mid in movie_ids:
                if mid <= 0:
                    continue
                if not force and mid in self._queued_ids:
                    continue
                self._queued_ids.add(mid)
                self._scrape_queue.put((mid, force))
                added += 1
        return added

    def enqueue_all_unscraped(self, include_failed: bool = True) -> int:
        ids = self.db.get_unscraped_ids(include_failed=include_failed)
        if ids:
            self._log(f"已将 {len(ids)} 部未刮削影片加入刮削队列")
        return self.enqueue_scrape(ids, force=include_failed)

    def enqueue_missing_subtitles(self, include_failed: bool = True) -> int:
        ids = self.db.get_missing_subtitle_ids(include_failed=include_failed)
        if not ids:
            return 0
        self._log(f"开始批量刮削 {len(ids)} 部影片的中文字幕")
        def _run() -> None:
            for mid in ids:
                if self._stop_event.is_set():
                    break
                mv = self.db.get_movie(mid)
                if not mv:
                    continue
                with self._status_lock:
                    self._scraping = True
                    self._current_item = f"字幕:{mv['code'] or mv['file_name']}"
                try:
                    ok, msg = self.scraper.scrape_subtitle(mid, force=False)
                    self._log(f"{mv['code'] or mv['file_name']}: {msg}")
                except Exception as exc:
                    self._log(f"{mv['code'] or mv['file_name']} 字幕异常：{exc}")
                finally:
                    with self._status_lock:
                        self._scraping = False
                        self._current_item = ""
                self._stop_event.wait(0.3)
        threading.Thread(target=_run, daemon=True).start()
        return len(ids)

    def enqueue_translate_all(self, force: bool = False) -> int:
        items, _ = self.db.list_movies(filter_mode="scraped", limit=10_000)
        ids = [int(m["id"]) for m in items]
        if not ids:
            return 0
        self._log(f"开始批量翻译 {len(ids)} 部已刮削影片的元数据为中文")

        def _run() -> None:
            for mid in ids:
                if self._stop_event.is_set():
                    break
                mv = self.db.get_movie(mid)
                if not mv:
                    continue
                with self._status_lock:
                    self._scraping = True
                    self._current_item = f"翻译:{mv['code'] or mv['file_name']}"
                try:
                    _ok, msg = self.scraper.translate_movie(mid, force=force)
                    self._log(f"{mv['code'] or mv['file_name']}: {msg}")
                except Exception as exc:
                    self._log(f"{mv['code'] or mv['file_name']} 翻译异常：{exc}")
                finally:
                    with self._status_lock:
                        self._scraping = False
                        self._current_item = ""
                self._stop_event.wait(0.25)

        threading.Thread(target=_run, daemon=True).start()
        return len(ids)

    def scan_now(self, scrape_after: bool | None = None) -> dict:
        if not self._scan_lock.acquire(blocking=False):
            return {"busy": True}
        with self._status_lock:
            self._scanning = True
        try:
            snap = self.config.snapshot()
            lib = snap["library"]
            media_dirs: list[str] = lib["media_dirs"]
            exts = self.config.get_extensions()
            info_subdir = lib["info_subdir"]
            info_sub_low = info_subdir.lower()
            min_bytes = int(lib["min_file_size_mb"]) * 1024 * 1024
            do_auto_scrape = bool(lib["auto_scrape"]) if scrape_after is None else bool(scrape_after)

            valid_paths: set[str] = set()
            active_dirs: set[str] = set()
            new_count = 0
            imported_count = 0
            seen_count = 0

            for raw_dir in media_dirs:
                mdir = Path(raw_dir)
                if not mdir.exists() or not mdir.is_dir():
                    self._log(f"目录不存在，已跳过：{raw_dir}")
                    continue
                norm_dir = str(mdir.resolve())
                active_dirs.add(norm_dir)
                info_dir = mdir.resolve() / info_subdir

                for root, dirnames, filenames in os.walk(norm_dir):
                    # Skip /info directory and hidden/data directories
                    dirnames[:] = [
                        d for d in dirnames
                        if d.lower() != info_sub_low
                        and d.lower() not in ("data", "$recycle.bin", "system volume information")
                    ]
                    for fname in filenames:
                        fpath = Path(root) / fname
                        if fpath.suffix.lower() not in exts:
                            continue
                        try:
                            st = fpath.stat()
                        except OSError:
                            continue
                        if st.st_size < min_bytes:
                            continue
                        abs_path = str(fpath.resolve())
                        valid_paths.add(abs_path)
                        seen_count += 1

                        code = extract_code(fname)
                        info_key = safe_file_name(code if code else fpath.stem)
                        flags = detect_flags(fname)

                        mid, is_new = self.db.upsert_scanned_file(
                            media_dir=norm_dir,
                            file_path=abs_path,
                            file_name=fname,
                            file_size=int(st.st_size),
                            file_mtime=float(st.st_mtime),
                            code=code,
                            info_key=info_key,
                            has_sub=flags["has_sub"],
                            is_uncensored=flags["is_uncensored"],
                            quality=flags["quality"],
                        )
                        if is_new:
                            new_count += 1

                        # Check local /info cache if not yet scraped
                        cur = self.db.get_movie(mid)
                        if cur and not cur["scraped"] and info_dir.is_dir():
                            meta, poster, fanart, avatars = read_local_info(info_dir, info_key)
                            if meta:
                                self.db.apply_metadata(mid, meta, poster, fanart, avatars, scraped=True)
                                imported_count += 1
                        # Check local subtitle file (in /info/ or alongside video)
                        if cur:
                            sub_path = find_existing_subtitle(cur, info_subdir)
                            if sub_path and (sub_path != cur.get("subtitle_path") or not cur.get("has_subtitle")):
                                self.db.set_subtitle(mid, sub_path, source=cur.get("subtitle_source") or "local", status="ok")
                            elif (
                                not sub_path
                                and cur.get("subtitle_path")
                                and str(cur.get("subtitle_source") or "").lower() != "manual"
                            ):
                                self.db.clear_subtitle(mid, status="pending", clear_has_sub=not flags["has_sub"])

            removed = self.db.prune_missing(valid_paths, active_dirs)
            summary = f"共 {seen_count} 部影片，新增 {new_count}，本地导入 {imported_count}，移除失效 {removed}"
            with self._status_lock:
                self._last_scan_at = time.time()
                self._last_scan_summary = summary
            self._log("扫描完成：" + summary)

            if do_auto_scrape:
                pending = self.db.get_unscraped_ids(include_failed=False)
                if pending:
                    self.enqueue_scrape(pending, force=False)
                    self._log(f"自动刮削队列新增 {len(pending)} 部")
            return {
                "seen": seen_count,
                "new": new_count,
                "imported": imported_count,
                "removed": removed,
                "summary": summary,
            }
        finally:
            with self._status_lock:
                self._scanning = False
            self._scan_lock.release()

    def _watch_loop(self) -> None:
        # Initial scan right after startup
        time.sleep(0.8)
        if not self._stop_event.is_set():
            try:
                self.scan_now()
            except Exception as exc:
                self._log(f"初始扫描出错：{exc}")

        last_run = time.time()
        while not self._stop_event.wait(2.0):
            interval = int(self.config.snapshot()["library"]["scan_interval_seconds"])
            if interval <= 0:
                continue
            if time.time() - last_run >= interval:
                last_run = time.time()
                try:
                    self.scan_now()
                except Exception as exc:
                    self._log(f"定时扫描出错：{exc}")

    def _scrape_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                mid, _force = self._scrape_queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if mid <= 0 or self._stop_event.is_set():
                continue
            with self._q_lock:
                self._queued_ids.discard(mid)
            movie = self.db.get_movie(mid)
            if not movie:
                continue
            with self._status_lock:
                self._scraping = True
                self._current_item = movie["code"] or movie["file_name"]
            try:
                ok, msg = self.scraper.scrape_movie(mid)
                with self._status_lock:
                    if ok:
                        self._scraped_ok += 1
                    else:
                        self._scraped_fail += 1
                self._log(f"{self._current_item}: {msg}")
            except Exception as exc:
                with self._status_lock:
                    self._scraped_fail += 1
                self._log(f"{self._current_item} 刮削异常：{exc}")
            finally:
                with self._status_lock:
                    self._scraping = False
                    self._current_item = ""
            # Gentle delay between items
            self._stop_event.wait(0.35)
