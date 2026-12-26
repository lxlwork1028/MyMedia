# -*- coding: utf-8 -*-
"""FFmpeg portable discovery, Intel J4125 QSV/NVENC/AMF/CPU HLS transcoding, and lossless MP4 faststart."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import threading
import time
from pathlib import Path

from config_manager import ConfigManager
from database import LibraryDB

QUALITY_PROFILES = {
    "direct": {"label": "原画", "height": 0, "bitrate_key": "", "audio_bitrate": ""},
    "1080p": {"label": "1080p", "height": 1080, "bitrate_key": "hls_bitrate_1080p", "default_vbr": "4000k", "audio_bitrate": "160k"},
    "720p": {"label": "720p", "height": 720, "bitrate_key": "hls_bitrate_720p", "default_vbr": "2000k", "audio_bitrate": "128k"},
    "480p": {"label": "480p", "height": 480, "bitrate_key": "hls_bitrate_480p", "default_vbr": "1000k", "audio_bitrate": "96k"},
    "360p": {"label": "360p", "height": 360, "bitrate_key": "hls_bitrate_360p", "default_vbr": "600k", "audio_bitrate": "64k"},
}

ENCODER_LABELS = {
    "h264_qsv": "Intel QuickSync 核显 (h264_qsv)",
    "h264_nvenc": "NVIDIA 显卡 (h264_nvenc)",
    "h264_amf": "AMD 显卡 (h264_amf)",
    "libx264": "CPU 软编 (libx264)",
}

_WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SAFE_SID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_SAFE_SEG_RE = re.compile(r"^seg_\d{5}\.ts$")
_MP4_EXTS = {".mp4", ".m4v", ".mov"}


def _parse_bitrate_k(val: str, fallback_k: int) -> int:
    s = str(val or "").strip().lower()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([km]?)$", s)
    if not m:
        return fallback_k
    num = float(m.group(1))
    unit = m.group(2)
    if unit == "m":
        return max(200, int(num * 1000))
    if unit == "k":
        return max(200, int(num))
    return max(200, int(num))


def check_mp4_faststart(file_path: str | Path) -> bool | None:
    """Return True if moov precedes mdat, False if mdat precedes moov, None if not MP4/unreadable."""
    p = Path(file_path)
    if p.suffix.lower() not in _MP4_EXTS or not p.is_file():
        return None
    try:
        total = p.stat().st_size
        pos = 0
        with open(p, "rb") as f:
            for _ in range(32):
                if pos + 8 > total:
                    break
                f.seek(pos)
                hdr = f.read(16)
                if len(hdr) < 8:
                    break
                sz, typ = struct.unpack(">I4s", hdr[:8])
                if sz == 1:
                    if len(hdr) < 16:
                        break
                    sz = struct.unpack(">Q", hdr[8:16])[0]
                elif sz == 0:
                    sz = total - pos
                if typ == b"moov":
                    return True
                if typ == b"mdat":
                    return False
                if sz < 8:
                    break
                pos += sz
    except OSError:
        return None
    return None


class _HlsSession:
    def __init__(self, sid: str, movie_id: int, quality: str, start_sec: float, out_dir: Path, proc: subprocess.Popen, encoder: str, total_dur: float) -> None:
        self.sid = sid
        self.movie_id = movie_id
        self.quality = quality
        self.start_sec = start_sec
        self.out_dir = out_dir
        self.proc = proc
        self.encoder = encoder
        self.total_dur = total_dur
        self.created_at = time.time()
        self.last_access = time.time()

    def touch(self) -> None:
        self.last_access = time.time()

    def stop(self) -> None:
        if self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        try:
            shutil.rmtree(self.out_dir, ignore_errors=True)
        except Exception:
            pass

    def to_dict(self) -> dict:
        return {
            "session_id": self.sid,
            "movie_id": self.movie_id,
            "quality": self.quality,
            "start_sec": round(self.start_sec, 1),
            "encoder": self.encoder,
            "running": self.proc.poll() is None,
            "idle_sec": int(time.time() - self.last_access),
        }


class TranscodeManager:
    def __init__(self, app_dir: Path, data_dir: Path, config: ConfigManager, db: LibraryDB) -> None:
        self.app_dir = app_dir
        self.work_root = data_dir / "transcode"
        self.config = config
        self.db = db

        self._lock = threading.Lock()
        self._sessions: dict[str, _HlsSession] = {}
        self._stop_event = threading.Event()
        self._reaper_thread: threading.Thread | None = None

        self._ffmpeg_path: str = ""
        self._ffprobe_path: str = ""
        self._detected_encoder: str = ""
        self._available_hw: list[str] = []
        self._probe_error: str = ""
        self._last_probe_at: float = 0.0

        self._fs_lock = threading.Lock()
        self._fs_running = False
        self._fs_current = ""
        self._fs_done = 0
        self._fs_total = 0
        self._fs_failed = 0
        self._fs_skipped = 0
        self._fs_last_msg = ""

        # Clean leftover transcode temp dirs from previous crash/exit
        if self.work_root.exists():
            shutil.rmtree(self.work_root, ignore_errors=True)
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.probe()

    def start(self) -> None:
        self._stop_event.clear()
        self._reaper_thread = threading.Thread(target=self._reap_loop, daemon=True)
        self._reaper_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for s in sessions:
            s.stop()
        try:
            shutil.rmtree(self.work_root, ignore_errors=True)
        except Exception:
            pass

    def _find_binary(self, name: str, override: str = "") -> str:
        exe = f"{name}.exe" if os.name == "nt" else name
        ov = (override or "").strip().strip('"').strip("'")
        if ov and ov.lower() not in ("auto", "system", ""):
            p = Path(ov)
            if p.is_file():
                return str(p.resolve())
            if p.is_dir() and (p / exe).is_file():
                return str((p / exe).resolve())
        candidates = [
            self.app_dir / exe,
            self.app_dir / "tools" / exe,
            self.app_dir / "bin" / exe,
            self.app_dir / "data" / "bin" / exe,
        ]
        for c in candidates:
            if c.is_file():
                return str(c.resolve())
        found = shutil.which(name) or shutil.which(exe)
        return found or ""

    def _test_encoder(self, ffmpeg: str, encoder: str) -> bool:
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=black:s=640x360:d=0.1",
            "-frames:v", "1",
        ]
        if encoder == "h264_qsv":
            cmd += ["-c:v", "h264_qsv", "-pix_fmt", "nv12"]
        elif encoder == "h264_nvenc":
            cmd += ["-c:v", "h264_nvenc", "-pix_fmt", "yuv420p"]
        elif encoder == "h264_amf":
            cmd += ["-c:v", "h264_amf", "-pix_fmt", "yuv420p"]
        else:
            cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
        cmd += ["-f", "null", "-"]
        try:
            res = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
                creationflags=_WIN_NO_WINDOW,
            )
            return res.returncode == 0
        except Exception:
            return False

    def probe(self) -> dict:
        tc = self.config.snapshot()["transcode"]
        ff_override = str(tc.get("ffmpeg_path") or "auto")
        ffmpeg = self._find_binary("ffmpeg", ff_override)
        ffprobe = ""
        if ffmpeg:
            sibling = Path(ffmpeg).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
            ffprobe = str(sibling) if sibling.is_file() else self._find_binary("ffprobe")

        avail: list[str] = []
        chosen = ""
        err = ""
        if not ffmpeg:
            err = "未找到 ffmpeg.exe（请将 ffmpeg.exe 放到软件同目录或 tools\\ 文件夹，或在设置中指定路径）"
        else:
            hw_pref = str(tc.get("hwaccel") or "auto").lower()
            order = {
                "qsv": ["h264_qsv", "libx264"],
                "nvenc": ["h264_nvenc", "libx264"],
                "amf": ["h264_amf", "libx264"],
                "cpu": ["libx264"],
            }.get(hw_pref, ["h264_qsv", "h264_nvenc", "h264_amf", "libx264"])
            for enc in order:
                if self._test_encoder(ffmpeg, enc):
                    avail.append(enc)
                    if not chosen:
                        chosen = enc
            if not chosen:
                chosen = "libx264"
                err = "未能验证硬件或软编码器可用性，将尝试使用 libx264"

        with self._lock:
            self._ffmpeg_path = ffmpeg
            self._ffprobe_path = ffprobe
            self._detected_encoder = chosen
            self._available_hw = avail
            self._probe_error = err
            self._last_probe_at = time.time()
        return self.get_status()

    @property
    def available(self) -> bool:
        with self._lock:
            return bool(self._ffmpeg_path) and bool(self.config.snapshot()["transcode"].get("enabled", True))

    def get_status(self) -> dict:
        tc = self.config.snapshot()["transcode"]
        with self._lock:
            sessions = [s.to_dict() for s in self._sessions.values()]
            enc = self._detected_encoder
            ff = self._ffmpeg_path
            fp = self._ffprobe_path
            avail_hw = list(self._available_hw)
            err = self._probe_error
            last_probe = self._last_probe_at
        with self._fs_lock:
            fs = {
                "running": self._fs_running,
                "current": self._fs_current,
                "done": self._fs_done,
                "total": self._fs_total,
                "failed": self._fs_failed,
                "skipped": self._fs_skipped,
                "last_message": self._fs_last_msg,
            }
        enabled = bool(tc.get("enabled", True))
        return {
            "enabled": enabled,
            "ffmpeg_available": bool(ff) and enabled,
            "ffmpeg_found": bool(ff),
            "ffmpeg_path": ff,
            "ffprobe_path": fp,
            "hwaccel": tc.get("hwaccel", "auto"),
            "detected_encoder": enc,
            "encoder_label": ENCODER_LABELS.get(enc, enc or "-"),
            "available_encoders": avail_hw,
            "default_wan_quality": tc.get("default_wan_quality", "720p"),
            "max_sessions": int(tc.get("max_sessions", 2)),
            "segment_seconds": int(tc.get("segment_seconds", 4)),
            "profiles": [
                {"id": "direct", "label": "原画 (直链)", "bitrate": ""},
                {"id": "1080p", "label": "1080p", "bitrate": tc.get("hls_bitrate_1080p", "4000k")},
                {"id": "720p", "label": "720p", "bitrate": tc.get("hls_bitrate_720p", "2000k")},
                {"id": "480p", "label": "480p", "bitrate": tc.get("hls_bitrate_480p", "1000k")},
                {"id": "360p", "label": "360p", "bitrate": tc.get("hls_bitrate_360p", "600k")},
            ],
            "active_sessions": sessions,
            "error": err,
            "last_probe_at": last_probe,
            "faststart": fs,
        }

    def probe_duration(self, file_path: str | Path) -> float:
        with self._lock:
            ffprobe = self._ffprobe_path
        if not ffprobe:
            return 0.0
        cmd = [
            ffprobe, "-v", "error",
            "-show_entries", "format=duration",
            "-of", "json",
            str(file_path),
        ]
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=_WIN_NO_WINDOW,
            )
            if res.returncode == 0 and res.stdout:
                obj = json.loads(res.stdout)
                return float((obj.get("format") or {}).get("duration") or 0.0)
        except Exception:
            pass
        return 0.0

    def _build_ffmpeg_cmd(
        self,
        ffmpeg: str,
        encoder: str,
        src: Path,
        quality: str,
        start_sec: float,
        out_dir: Path,
    ) -> list[str]:
        tc = self.config.snapshot()["transcode"]
        prof = QUALITY_PROFILES.get(quality, QUALITY_PROFILES["720p"])
        target_h = int(prof["height"])
        vbr_raw = str(tc.get(prof["bitrate_key"], prof["default_vbr"]))
        vbr_k = _parse_bitrate_k(vbr_raw, 2000)
        maxrate_k = int(vbr_k * 1.25)
        bufsize_k = int(vbr_k * 2)
        abr = prof["audio_bitrate"]
        seg_sec = max(2, min(10, int(tc.get("segment_seconds", 4))))

        cmd = [ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin"]
        if start_sec > 0.5:
            cmd += ["-ss", f"{start_sec:.2f}"]
        cmd += ["-i", str(src)]
        cmd += ["-map", "0:v:0", "-map", "0:a:0?"]

        scale_expr = f"scale=-2:'min({target_h},ih)'"
        if encoder == "h264_qsv":
            # Compatible Intel QuickSync constrained VBR (ideal for J4125 UHD 600 Windows drivers)
            cmd += [
                "-vf", f"{scale_expr},format=nv12",
                "-c:v", "h264_qsv",
                "-preset", "veryfast",
                "-look_ahead", "0",
                "-b:v", f"{vbr_k}k",
                "-maxrate", f"{maxrate_k}k",
                "-bufsize", f"{bufsize_k}k",
                "-g", str(seg_sec * 30),
                "-keyint_min", str(seg_sec * 30),
            ]
        elif encoder == "h264_nvenc":
            cmd += [
                "-vf", f"{scale_expr},format=yuv420p",
                "-c:v", "h264_nvenc",
                "-preset", "p3",
                "-rc", "vbr",
                "-b:v", f"{vbr_k}k",
                "-maxrate", f"{maxrate_k}k",
                "-bufsize", f"{bufsize_k}k",
                "-g", str(seg_sec * 30),
            ]
        elif encoder == "h264_amf":
            cmd += [
                "-vf", f"{scale_expr},format=yuv420p",
                "-c:v", "h264_amf",
                "-quality", "speed",
                "-b:v", f"{vbr_k}k",
                "-maxrate", f"{maxrate_k}k",
                "-bufsize", f"{bufsize_k}k",
                "-g", str(seg_sec * 30),
            ]
        else:
            cmd += [
                "-vf", f"{scale_expr},format=yuv420p",
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-tune", "zerolatency",
                "-b:v", f"{vbr_k}k",
                "-maxrate", f"{maxrate_k}k",
                "-bufsize", f"{bufsize_k}k",
                "-g", str(seg_sec * 30),
                "-keyint_min", str(seg_sec * 30),
                "-sc_threshold", "0",
            ]

        cmd += [
            "-c:a", "aac",
            "-ac", "2",
            "-ar", "48000",
            "-b:a", abr,
            "-f", "hls",
            "-hls_time", str(seg_sec),
            "-hls_list_size", "0",
            "-hls_playlist_type", "event",
            "-hls_flags", "independent_segments",
            "-hls_segment_filename", str(out_dir / "seg_%05d.ts"),
            str(out_dir / "index.m3u8"),
        ]
        return cmd

    def _evict_if_needed_locked(self, max_sessions: int) -> list[_HlsSession]:
        evicted: list[_HlsSession] = []
        while len(self._sessions) >= max_sessions and self._sessions:
            oldest_sid = min(self._sessions.keys(), key=lambda k: self._sessions[k].last_access)
            evicted.append(self._sessions.pop(oldest_sid))
        return evicted

    def ensure_playlist(
        self,
        movie: dict,
        quality: str,
        start_sec: float = 0.0,
        sid: str = "",
    ) -> tuple[str | None, str | None, str]:
        """Return (playlist_text, error_msg, session_id)."""
        if not self.available:
            return None, self._probe_error or "转码未启用或未找到 ffmpeg.exe", ""
        q = (quality or "720p").lower()
        if q not in QUALITY_PROFILES or q == "direct":
            q = "720p"
        src = Path(movie["file_path"])
        if not src.is_file():
            return None, "视频文件不存在", ""

        sid_clean = sid.strip() if _SAFE_SID_RE.match((sid or "").strip()) else secrets.token_hex(8)
        start_clean = max(0.0, float(start_sec or 0.0))

        with self._lock:
            existing = self._sessions.get(sid_clean)
            if existing and existing.movie_id == int(movie["id"]) and existing.quality == q and abs(existing.start_sec - start_clean) < 1.0:
                existing.touch()
                out_dir = existing.out_dir
                session = existing
            else:
                evicted: list[_HlsSession] = []
                if existing:
                    evicted.append(self._sessions.pop(sid_clean))
                max_sess = max(1, min(6, int(self.config.snapshot()["transcode"].get("max_sessions", 2))))
                evicted.extend(self._evict_if_needed_locked(max_sess))
                session = None
                out_dir = self.work_root / sid_clean
                ffmpeg = self._ffmpeg_path
                encoder = self._detected_encoder or "libx264"

        if session is None:
            for old in evicted:
                old.stop()
            shutil.rmtree(out_dir, ignore_errors=True)
            out_dir.mkdir(parents=True, exist_ok=True)
            total_dur = float(movie.get("duration_sec") or 0.0)
            if total_dur <= 1.0:
                total_dur = self.probe_duration(src)
                if total_dur > 1.0:
                    self.db.update_progress(int(movie["id"]), float(movie.get("last_position") or 0.0), total_dur)
            cmd = self._build_ffmpeg_cmd(ffmpeg, encoder, src, q, start_clean, out_dir)
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    creationflags=_WIN_NO_WINDOW,
                )
            except OSError as exc:
                shutil.rmtree(out_dir, ignore_errors=True)
                return None, f"启动 FFmpeg 失败：{exc}", ""
            session = _HlsSession(sid_clean, int(movie["id"]), q, start_clean, out_dir, proc, encoder, total_dur)
            with self._lock:
                self._sessions[sid_clean] = session

        m3u8_path = out_dir / "index.m3u8"
        # Wait up to 15s for first segment to appear in index.m3u8 so playback starts without 404 retry storm
        deadline = time.time() + 15.0
        while time.time() < deadline:
            if m3u8_path.is_file():
                try:
                    raw = m3u8_path.read_text(encoding="utf-8", errors="ignore")
                    if "seg_00000.ts" in raw:
                        rewritten = self._rewrite_playlist(raw, int(movie["id"]), sid_clean)
                        return rewritten, None, sid_clean
                except OSError:
                    pass
            if session.proc.poll() is not None:
                err_txt = ""
                try:
                    err_bytes = session.proc.stderr.read() if session.proc.stderr else b""
                    err_txt = err_bytes.decode("utf-8", errors="replace").strip()[-300:]
                except Exception:
                    pass
                self.stop_session(sid_clean)
                return None, f"FFmpeg 转码启动失败（{session.encoder}）：{err_txt or '未知错误'}", ""
            time.sleep(0.2)

        return None, "等待首个 HLS 分片生成超时，请检查 CPU/核显驱动或降低画质重试", sid_clean

    def _rewrite_playlist(self, raw: str, movie_id: int, sid: str) -> str:
        lines = []
        for ln in raw.splitlines():
            s = ln.strip()
            if _SAFE_SEG_RE.match(s):
                lines.append(f"/api/hls/{movie_id}/{sid}/{s}")
            else:
                lines.append(ln)
        return "\n".join(lines) + "\n"

    def get_segment_path(self, movie_id: int, sid: str, seg_name: str) -> Path | None:
        if not _SAFE_SID_RE.match(sid) or not _SAFE_SEG_RE.match(seg_name):
            return None
        with self._lock:
            s = self._sessions.get(sid)
            if not s or s.movie_id != movie_id:
                return None
            s.touch()
            p = s.out_dir / seg_name
        return p if p.is_file() else None

    def stop_session(self, sid: str) -> bool:
        sid_clean = (sid or "").strip()
        if not sid_clean:
            return False
        with self._lock:
            s = self._sessions.pop(sid_clean, None)
        if s:
            s.stop()
            return True
        return False

    def _reap_loop(self) -> None:
        while not self._stop_event.wait(10.0):
            now = time.time()
            stale: list[_HlsSession] = []
            with self._lock:
                for sid, s in list(self._sessions.items()):
                    if now - s.last_access > 90.0:
                        stale.append(self._sessions.pop(sid))
            for s in stale:
                s.stop()

    # ---------- Lossless MP4 Faststart ----------
    def faststart_movie(self, movie_id: int) -> tuple[bool, str]:
        mv = self.db.get_movie(movie_id)
        if not mv:
            return False, "影片不存在"
        src = Path(mv["file_path"])
        if not src.is_file():
            return False, "视频文件不存在"
        if src.suffix.lower() not in _MP4_EXTS:
            return False, "仅 MP4/M4V/MOV 支持 faststart 优化"
        state = check_mp4_faststart(src)
        if state is True:
            return True, "该影片 moov 索引已在文件头，无需优化"
        with self._lock:
            ffmpeg = self._ffmpeg_path
        if not ffmpeg:
            return False, self._probe_error or "未找到 ffmpeg.exe"

        try:
            orig_size = src.stat().st_size
            free_bytes = shutil.disk_usage(str(src.parent)).free
            if free_bytes < int(orig_size * 1.08) + 64 * 1024 * 1024:
                return False, f"磁盘剩余空间不足（至少需要 {orig_size / (1024**3) * 1.1:.1f} GB）"
        except OSError as exc:
            return False, f"无法读取磁盘信息：{exc}"

        tmp_out = src.with_name(f".{src.stem}.faststart.{secrets.token_hex(3)}{src.suffix}")
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(src),
            "-map", "0",
            "-c", "copy",
            "-movflags", "+faststart",
            str(tmp_out),
        ]
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=1800,
                creationflags=_WIN_NO_WINDOW,
            )
            if res.returncode != 0 or not tmp_out.is_file():
                tmp_out.unlink(missing_ok=True)
                err = (res.stderr or "").strip()[-240:]
                return False, f"faststart 失败：{err or 'ffmpeg 异常退出'}"
            new_size = tmp_out.stat().st_size
            if new_size < int(orig_size * 0.98) or check_mp4_faststart(tmp_out) is not True:
                tmp_out.unlink(missing_ok=True)
                return False, "输出校验未通过，已保留原文件未改动"
            os.replace(tmp_out, src)
            st = src.stat()
            self.db.update_file_stat(movie_id, int(st.st_size), float(st.st_mtime))
            return True, f"已完成 faststart 优化（{mv['code'] or mv['file_name']}），moov 已移至文件头"
        except subprocess.TimeoutExpired:
            tmp_out.unlink(missing_ok=True)
            return False, "faststart 超时，已保留原文件"
        except Exception as exc:
            tmp_out.unlink(missing_ok=True)
            return False, f"faststart 出错：{exc}"

    def enqueue_faststart_all(self) -> tuple[bool, int, str]:
        with self._fs_lock:
            if self._fs_running:
                return False, 0, "批量 faststart 正在运行中"
        if not self._ffmpeg_path:
            return False, 0, self._probe_error or "未找到 ffmpeg.exe"

        items, _ = self.db.list_movies(limit=10_000)
        targets = [m for m in items if check_mp4_faststart(m["file_path"]) is False]
        if not targets:
            return True, 0, "所有 MP4 的 moov 索引均已在文件头，无需优化"

        with self._fs_lock:
            self._fs_running = True
            self._fs_done = 0
            self._fs_total = len(targets)
            self._fs_failed = 0
            self._fs_skipped = 0
            self._fs_current = ""
            self._fs_last_msg = f"准备优化 {len(targets)} 部 MP4..."

        def _worker() -> None:
            for mv in targets:
                if self._stop_event.is_set():
                    break
                label = mv.get("code") or mv.get("file_name") or str(mv["id"])
                with self._fs_lock:
                    self._fs_current = label
                ok, msg = self.faststart_movie(int(mv["id"]))
                with self._fs_lock:
                    self._fs_done += 1
                    if not ok:
                        self._fs_failed += 1
                    self._fs_last_msg = f"{label}: {msg}"
            with self._fs_lock:
                self._fs_running = False
                self._fs_current = ""
                self._fs_last_msg = f"批量 faststart 完成：处理 {self._fs_done}/{self._fs_total} 部，失败 {self._fs_failed} 部"

        threading.Thread(target=_worker, daemon=True).start()
        return True, len(targets), f"已开始后台优化 {len(targets)} 部 moov 在末尾的 MP4"
