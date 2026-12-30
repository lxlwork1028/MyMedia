# -*- coding: utf-8 -*-
"""Multi-threaded HTTP server with Range streaming, DLNA/UPnP endpoints, and REST API."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import secrets
import threading
import time
import urllib.parse
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backup import (
    export_backup_zip,
    import_backup_zip,
    import_from_local_folder,
    import_single_info_content,
    import_single_subtitle_content,
)
from config_manager import APP_NAME, APP_VERSION, ConfigManager
from database import LibraryDB
from dlna import (
    CDS_SCPD_XML,
    CMS_SCPD_XML,
    MIME_OVERRIDES,
    build_device_xml,
    get_lan_ipv4_list,
    handle_cds_soap,
    handle_cms_soap,
)
from scanner import LibraryScanner
from scraper import ScraperManager
from subtitle_scraper import is_valid_chinese_subtitle_file
from transcoder import TranscodeManager, check_mp4_faststart

SESSION_COOKIE = "mm_session"
SESSION_TTL = 7 * 24 * 3600
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _is_loopback(ip: str) -> bool:
    return ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def _video_mime(path: str) -> str:
    ext = Path(path).suffix.lower()
    return MIME_OVERRIDES.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"


def _find_subtitle(movie: dict, info_subdir: str) -> Path | None:
    is_manual = str(movie.get("subtitle_source") or "").lower() == "manual"
    db_sub = str(movie.get("subtitle_path") or "")
    if db_sub:
        p = Path(db_sub)
        if p.is_file():
            if is_manual or is_valid_chinese_subtitle_file(p):
                return p
    vpath = Path(movie["file_path"])
    candidates = [
        Path(movie["media_dir"]) / info_subdir / f"{movie['info_key']}.srt",
        Path(movie["media_dir"]) / info_subdir / f"{movie['info_key']}.vtt",
        Path(movie["media_dir"]) / info_subdir / f"{movie['info_key']}.zh.srt",
        Path(movie["media_dir"]) / info_subdir / f"{movie['info_key']}.zh.vtt",
        vpath.with_suffix(".vtt"),
        vpath.with_suffix(".srt"),
        vpath.with_suffix(".zh.vtt"),
        vpath.with_suffix(".zh.srt"),
        vpath.with_suffix(".chs.srt"),
        vpath.with_suffix(".cht.srt"),
    ]
    for c in candidates:
        if c.is_file():
            if is_manual or is_valid_chinese_subtitle_file(c):
                return c
    return None


def _srt_to_vtt(text: str) -> str:
    body = text.replace("\r\n", "\n").replace("\r", "\n")
    body = re.sub(r"(\d{2}:\d{2}:\d{2}),(\d{3})", r"\1.\2", body)
    return "WEBVTT\n\n" + body.lstrip("\ufeff")


def _decode_text_auto(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "shift_jis", "big5"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


class SessionStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        # tok -> {"exp": float, "role": "admin"|"temp", "username": str}
        self._tokens: dict[str, dict] = {}

    def create(self, role: str = "admin", username: str = "") -> str:
        tok = secrets.token_urlsafe(24)
        with self._lock:
            self._tokens[tok] = {
                "exp": time.time() + SESSION_TTL,
                "role": role,
                "username": username,
            }
        return tok

    def get(self, tok: str | None) -> dict | None:
        if not tok:
            return None
        with self._lock:
            info = self._tokens.get(tok)
            if not info or float(info.get("exp", 0.0)) < time.time():
                self._tokens.pop(tok, None)
                return None
            info["exp"] = time.time() + SESSION_TTL
            return dict(info)

    def valid(self, tok: str | None) -> bool:
        return self.get(tok) is not None

    def delete(self, tok: str | None) -> None:
        if tok:
            with self._lock:
                self._tokens.pop(tok, None)

    def revoke_user(self, username: str, role: str = "temp") -> int:
        with self._lock:
            stale = [t for t, info in self._tokens.items() if info.get("role") == role and info.get("username") == username]
            for t in stale:
                self._tokens.pop(t, None)
            return len(stale)


class AppContext:
    def __init__(
        self,
        config: ConfigManager,
        db: LibraryDB,
        scraper: ScraperManager,
        scanner: LibraryScanner,
        web_dir: Path,
        udn: str,
        dlna_active: bool,
        on_shutdown,
        transcoder: TranscodeManager | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.scraper = scraper
        self.scanner = scanner
        self.web_dir = web_dir
        self.udn = udn
        self.dlna_active = dlna_active
        self.on_shutdown = on_shutdown
        self.transcoder = transcoder
        self.sessions = SessionStore()


def make_handler(ctx: AppContext):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args) -> None:
            return

        def _client_ip(self) -> str:
            return str(self.client_address[0]) if self.client_address else ""

        def _base_url_for_client(self) -> str:
            proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
            scheme = "https" if proto == "https" else "http"
            host_hdr = (self.headers.get("Host") or "").strip()
            if host_hdr:
                return f"{scheme}://{host_hdr}"
            port = ctx.config.snapshot()["server"]["port"]
            ips = get_lan_ipv4_list()
            return f"{scheme}://{ips[0] if ips else '127.0.0.1'}:{port}"

        def _parse_cookie(self) -> str | None:
            raw = self.headers.get("Cookie")
            if not raw:
                return None
            jar = cookies.SimpleCookie()
            try:
                jar.load(raw)
                m = jar.get(SESSION_COOKIE)
                return m.value if m else None
            except Exception:
                return None

        def _session_info(self) -> dict | None:
            if not ctx.config.auth_enabled:
                return {"role": "admin", "username": ctx.config.snapshot()["server"]["username"], "expires_at": ""}
            tok = self._parse_cookie()
            info = ctx.sessions.get(tok)
            if not info:
                return None
            if info["role"] == "temp":
                tu = ctx.config.get_active_temp_user(info["username"])
                if not tu:
                    ctx.sessions.delete(tok)
                    return None
                return {"role": "temp", "username": tu["username"], "expires_at": tu["expires_at"]}
            return {"role": "admin", "username": info.get("username") or ctx.config.snapshot()["server"]["username"], "expires_at": ""}

        def _is_authed(self) -> bool:
            return self._session_info() is not None

        def _is_admin(self) -> bool:
            info = self._session_info()
            return bool(info and info["role"] == "admin")

        def _require_admin(self) -> bool:
            if not self._is_admin():
                self._send_json({"error": "临时账号无权限执行此操作", "code": "forbidden"}, 403)
                return False
            return True

        def _dlna_auth_ok(self) -> bool:
            if not ctx.config.auth_enabled:
                return True
            if not ctx.config.snapshot()["dlna"].get("require_auth", False):
                return True
            if self._session_info() is not None:
                return True
            auth_hdr = (self.headers.get("Authorization") or "").strip()
            if auth_hdr.lower().startswith("basic "):
                try:
                    raw = base64.b64decode(auth_hdr[6:].strip()).decode("utf-8", errors="replace")
                    if ":" in raw:
                        user, pw = raw.split(":", 1)
                        return ctx.config.check_credentials(user, pw)
                except Exception:
                    return False
            return False

        def _send_basic_challenge(self, realm: str = "MyMedia DLNA") -> None:
            msg = b"Authentication required"
            self.send_response(401)
            self.send_header("WWW-Authenticate", f'Basic realm="{realm}", charset="UTF-8"')
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(msg)

        def _send_json(self, payload: dict, status: int = 200, set_cookie: str | None = None, clear_cookie: bool = False) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(data)))
            if set_cookie:
                self.send_header("Set-Cookie", f"{SESSION_COOKIE}={set_cookie}; HttpOnly; SameSite=Lax; Path=/; Max-Age={SESSION_TTL}")
            elif clear_cookie:
                self.send_header("Set-Cookie", f"{SESSION_COOKIE}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0")
            self.end_headers()
            self.wfile.write(data)

        def _send_bytes(self, data: bytes, content_type: str, status: int = 200, cache: str = "no-store", extra_headers: dict | None = None, head_only: bool = False) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", cache)
            self.send_header("Content-Length", str(len(data)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if not head_only:
                self.wfile.write(data)

        def _send_static(self, name: str, head_only: bool = False) -> None:
            target = (ctx.web_dir / name).resolve()
            try:
                target.relative_to(ctx.web_dir.resolve())
            except ValueError:
                self._send_json({"error": "Not found"}, 404)
                return
            if not target.is_file():
                self._send_json({"error": "Not found"}, 404)
                return
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype == "application/javascript":
                ctype += "; charset=utf-8"
            cache = "public, max-age=300" if name != "index.html" else "no-store"
            self._send_bytes(target.read_bytes(), ctype, cache=cache, head_only=head_only)

        def _read_json(self) -> tuple[dict | None, str | None]:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                return None, "无效请求长度"
            if length > 200 * 1024 * 1024:
                return None, "请求体过大（超过 200 MB）"
            if length == 0:
                return {}, None
            raw = self.rfile.read(length)
            try:
                obj = json.loads(raw.decode("utf-8"))
                return (obj, None) if isinstance(obj, dict) else (None, "需要 JSON 对象")
            except Exception:
                return None, "JSON 解析失败"

        def _stream_file(self, file_path: Path, head_only: bool = False, subtitle_url: str = "") -> None:
            if not file_path.is_file():
                self._send_json({"error": "文件不存在"}, 404)
                return
            try:
                total = file_path.stat().st_size
            except OSError:
                self._send_json({"error": "无法读取文件"}, 404)
                return
            mime = _video_mime(str(file_path))
            range_hdr = (self.headers.get("Range") or "").strip()
            start = 0
            end = total - 1
            status = 200

            if range_hdr and total > 0:
                m = RANGE_RE.match(range_hdr)
                if not m:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                s_str, e_str = m.group(1), m.group(2)
                if s_str == "" and e_str == "":
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if s_str == "":
                    suffix = int(e_str)
                    start = max(0, total - suffix)
                    end = total - 1
                else:
                    start = int(s_str)
                    end = int(e_str) if e_str else total - 1
                if start >= total or end < start:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, total - 1)
                status = 206

            length = max(0, end - start + 1) if total > 0 else 0
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("transferMode.dlna.org", "Streaming")
            self.send_header("contentFeatures.dlna.org", "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000")
            if subtitle_url:
                # Standard DLNA / Samsung / LG / Kodi / BubbleUPnP external subtitle headers
                self.send_header("CaptionInfo.sec", subtitle_url)
                self.send_header("X-Subtitle-URL", subtitle_url)
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            encoded_name = urllib.parse.quote(file_path.name)
            self.send_header("Content-Disposition", f"inline; filename*=UTF-8''{encoded_name}")
            self.end_headers()

            if head_only or length == 0:
                return

            remaining = length
            try:
                with open(file_path, "rb") as f:
                    f.seek(start)
                    while remaining > 0:
                        chunk = f.read(min(262144, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return

        def _send_image(self, path_str: str, head_only: bool = False) -> None:
            if not path_str:
                self._send_bytes(b"", "image/jpeg", status=404, head_only=head_only)
                return
            p = Path(path_str)
            if not p.is_file():
                self._send_bytes(b"", "image/jpeg", status=404, head_only=head_only)
                return
            ctype = mimetypes.guess_type(p.name)[0] or "image/jpeg"
            self._send_bytes(p.read_bytes(), ctype, cache="public, max-age=3600", head_only=head_only)

        # ---------- UPnP Eventing stubs (for Kodi strictness) ----------
        def do_SUBSCRIBE(self) -> None:
            sid = f"uuid:{secrets.token_hex(16)}"
            self.send_response(200)
            self.send_header("SID", sid)
            self.send_header("TIMEOUT", "Second-1800")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_UNSUBSCRIBE(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        # ---------- HEAD ----------
        def do_HEAD(self) -> None:
            self._handle_get_or_head(head_only=True)

        # ---------- GET ----------
        def do_GET(self) -> None:
            self._handle_get_or_head(head_only=False)

        def _send_redirect(self, location: str) -> None:
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _handle_get_or_head(self, head_only: bool = False) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            q_one = lambda k, d="": (qs.get(k) or [d])[0]

            # Public health & DLNA endpoints
            if path == "/api/health":
                self._send_json({
                    "app": "MyMedia",
                    "version": APP_VERSION,
                    "initialized": ctx.config.is_initialized,
                    "auth_enabled": ctx.config.auth_enabled,
                })
                return

            if path == "/dlna/device.xml":
                if not self._dlna_auth_ok():
                    self._send_basic_challenge()
                    return
                name = ctx.config.snapshot()["dlna"]["friendly_name"]
                self._send_bytes(build_device_xml(name, ctx.udn), "text/xml; charset=utf-8", head_only=head_only)
                return
            if path == "/dlna/cds.xml":
                if not self._dlna_auth_ok():
                    self._send_basic_challenge()
                    return
                self._send_bytes(CDS_SCPD_XML, "text/xml; charset=utf-8", head_only=head_only)
                return
            if path == "/dlna/cms.xml":
                if not self._dlna_auth_ok():
                    self._send_basic_challenge()
                    return
                self._send_bytes(CMS_SCPD_XML, "text/xml; charset=utf-8", head_only=head_only)
                return

            # Stream / HLS / image / subtitle (gated by Basic Auth or Session Cookie when dlna.require_auth = true)
            m_hls_pl = re.match(r"^/api/hls/(\d+)/playlist\.m3u8$", path, re.IGNORECASE)
            if m_hls_pl:
                if not self._dlna_auth_ok():
                    self._send_basic_challenge()
                    return
                if not ctx.transcoder:
                    self._send_json({"error": "转码模块未初始化"}, 503)
                    return
                mid = int(m_hls_pl.group(1))
                mv = ctx.db.get_movie(mid)
                if not mv:
                    self._send_json({"error": "影片不存在"}, 404)
                    return
                quality = q_one("quality", "720p").lower()
                try:
                    start_sec = max(0.0, float(q_one("start", "0") or 0))
                except ValueError:
                    start_sec = 0.0
                sid = q_one("sid", "").strip()
                pl_text, err_msg, active_sid = ctx.transcoder.ensure_playlist(mv, quality, start_sec=start_sec, sid=sid)
                if err_msg or pl_text is None:
                    self._send_json({"error": err_msg or "转码失败"}, 500)
                    return
                self._send_bytes(
                    pl_text.encode("utf-8"),
                    "application/vnd.apple.mpegurl; charset=utf-8",
                    cache="no-store",
                    extra_headers={
                        "Access-Control-Allow-Origin": "*",
                        "X-Transcode-Session": active_sid,
                    },
                    head_only=head_only,
                )
                return

            m_hls_seg = re.match(r"^/api/hls/(\d+)/([A-Za-z0-9_-]+)/(seg_\d{5}\.ts)$", path)
            if m_hls_seg:
                if not self._dlna_auth_ok():
                    self._send_basic_challenge()
                    return
                if not ctx.transcoder:
                    self._send_bytes(b"", "text/plain", status=503, head_only=head_only)
                    return
                mid = int(m_hls_seg.group(1))
                sid = m_hls_seg.group(2)
                seg_name = m_hls_seg.group(3)
                seg_path = ctx.transcoder.get_segment_path(mid, sid, seg_name)
                if not seg_path:
                    self._send_bytes(b"", "text/plain", status=404, head_only=head_only)
                    return
                self._send_bytes(
                    seg_path.read_bytes(),
                    "video/mp2t",
                    cache="private, max-age=60",
                    extra_headers={"Access-Control-Allow-Origin": "*"},
                    head_only=head_only,
                )
                return

            m_stream = re.match(r"^/api/stream/(\d+)(?:/[^/]+)?$", path)
            if m_stream:
                if not self._dlna_auth_ok():
                    self._send_basic_challenge()
                    return
                mid = int(m_stream.group(1))
                movie = ctx.db.get_movie(mid)
                if not movie:
                    self._send_json({"error": "影片不存在"}, 404)
                    return
                sub_url = ""
                sub_path = _find_subtitle(movie, ctx.config.snapshot()["library"]["info_subdir"])
                if sub_path:
                    base = self._base_url_for_client()
                    sub_name = urllib.parse.quote(f"{movie.get('info_key') or movie.get('code') or mid}.srt")
                    sub_url = f"{base}/api/subtitle/{mid}/{sub_name}"
                self._stream_file(Path(movie["file_path"]), head_only=head_only, subtitle_url=sub_url)
                return

            m_img = re.match(r"^/api/image/(poster|fanart|actor)/(\d+)$", path)
            if m_img:
                kind, obj_id = m_img.group(1), int(m_img.group(2))
                if kind == "actor":
                    actor = ctx.db.get_actor(obj_id)
                    self._send_image(actor["avatar_path"] if actor else "", head_only=head_only)
                else:
                    movie = ctx.db.get_movie(obj_id)
                    key = "poster_path" if kind == "poster" else "fanart_path"
                    self._send_image(movie[key] if movie else "", head_only=head_only)
                return

            m_sub = re.match(r"^/api/subtitle/(\d+)(?:\.(srt|vtt)|/[^/]+\.(srt|vtt))?$", path, re.IGNORECASE)
            if m_sub:
                if not self._dlna_auth_ok():
                    self._send_basic_challenge()
                    return
                mid = int(m_sub.group(1))
                want_ext = (m_sub.group(2) or m_sub.group(3) or "vtt").lower()
                movie = ctx.db.get_movie(mid)
                if not movie:
                    self._send_bytes(b"", "text/plain", status=404, head_only=head_only)
                    return
                sub = _find_subtitle(movie, ctx.config.snapshot()["library"]["info_subdir"])
                if not sub:
                    self._send_bytes(b"", "text/plain", status=404, head_only=head_only)
                    return
                text = _decode_text_auto(sub.read_bytes())
                sub_key = movie.get("info_key") or movie.get("code") or str(mid)
                if want_ext == "srt":
                    # Convert VTT back minimally if source was VTT, else serve clean UTF-8 SRT
                    if sub.suffix.lower() == ".vtt":
                        text = re.sub(r"^WEBVTT[^\n]*\n+", "", text).replace("\r\n", "\n")
                        text = re.sub(r"(\d{2}:\d{2}:\d{2})\.(\d{3})", r"\1,\2", text)
                    ctype = "application/x-subrip; charset=utf-8"
                    fname = f"{sub_key}.srt"
                else:
                    if sub.suffix.lower() == ".srt":
                        text = _srt_to_vtt(text)
                    ctype = "text/vtt; charset=utf-8"
                    fname = f"{sub_key}.vtt"
                disp = "attachment" if q_one("download") == "1" else "inline"
                enc_fn = urllib.parse.quote(fname)
                self._send_bytes(
                    text.encode("utf-8"),
                    ctype,
                    extra_headers={
                        "Access-Control-Allow-Origin": "*",
                        "Content-Disposition": f"{disp}; filename*=UTF-8''{enc_fn}",
                    },
                    head_only=head_only,
                )
                return

            m_pl = re.match(r"^/api/playlist/(\d+)\.m3u$", path, re.IGNORECASE)
            if m_pl:
                if not self._dlna_auth_ok():
                    self._send_basic_challenge()
                    return
                mid = int(m_pl.group(1))
                mv = ctx.db.get_movie(mid)
                if not mv:
                    self._send_bytes(b"", "text/plain", status=404, head_only=head_only)
                    return
                base = self._base_url_for_client()
                code = mv["code"]
                title = mv["title"] or mv["file_name"]
                label = f"[{code}] {title}" if code and not title.upper().startswith(code.upper()) else title
                dur = int(mv["duration_sec"] or (mv["runtime"] * 60) or -1)
                v_url = f"{base}/api/stream/{mid}/{urllib.parse.quote(Path(mv['file_path']).name)}"
                lines = ["#EXTM3U", f"#EXTINF:{dur},{label}"]
                sub = _find_subtitle(mv, ctx.config.snapshot()["library"]["info_subdir"])
                if sub:
                    s_name = urllib.parse.quote(f"{mv.get('info_key') or code or mid}.srt")
                    s_url = f"{base}/api/subtitle/{mid}/{s_name}"
                    lines.append(f"#EXTVLCOPT:input-slave={s_url}")
                    lines.append(f"#EXTVLCOPT:sub-file={s_url}")
                lines.append(v_url)
                enc_pl = urllib.parse.quote(f"{mv.get('info_key') or code or mid}.m3u")
                self._send_bytes(
                    ("\n".join(lines) + "\n").encode("utf-8"),
                    "audio/x-mpegurl; charset=utf-8",
                    extra_headers={"Content-Disposition": f"attachment; filename*=UTF-8''{enc_pl}"},
                    head_only=head_only,
                )
                return

            if path == "/kodi/playlist.m3u":
                if not self._dlna_auth_ok():
                    self._send_basic_challenge()
                    return
                base = self._base_url_for_client()
                info_sub = ctx.config.snapshot()["library"]["info_subdir"]
                items, _ = ctx.db.list_movies(sort="date_desc", limit=5000)
                lines = ["#EXTM3U"]
                for mv in items:
                    code = mv["code"]
                    title = mv["title"] or mv["file_name"]
                    label = f"[{code}] {title}" if code and not title.upper().startswith(code.upper()) else title
                    dur = int(mv["duration_sec"] or (mv["runtime"] * 60) or -1)
                    logo = f'{base}/api/image/poster/{mv["id"]}' if mv["has_poster"] else ""
                    group = mv["actors"][0]["name"] if mv["actors"] else (mv["maker"] or "未分类")
                    lines.append(f'#EXTINF:{dur} tvg-logo="{logo}" group-title="{group}",{label}')
                    if _find_subtitle(mv, info_sub):
                        s_name = urllib.parse.quote(f"{mv.get('info_key') or code or mv['id']}.srt")
                        lines.append(f"#EXTVLCOPT:input-slave={base}/api/subtitle/{mv['id']}/{s_name}")
                    v_name = urllib.parse.quote(Path(mv["file_path"]).name)
                    lines.append(f'{base}/api/stream/{mv["id"]}/{v_name}')
                self._send_bytes(("\n".join(lines) + "\n").encode("utf-8"), "audio/x-mpegurl; charset=utf-8", head_only=head_only)
                return

            # Static UI files & setup/login pages
            if path in ("/style.css", "/app.js", "/hls.min.js", "/favicon.svg"):
                self._send_static(path.lstrip("/"), head_only=head_only)
                return

            if path == "/setup":
                if ctx.config.is_initialized:
                    self._send_redirect("/")
                    return
                self._send_static("setup.html", head_only=head_only)
                return

            if path == "/login":
                if not ctx.config.is_initialized:
                    self._send_redirect("/setup")
                    return
                if not ctx.config.auth_enabled or self._is_authed():
                    self._send_redirect("/")
                    return
                self._send_static("login.html", head_only=head_only)
                return

            if path in ("/", "/index.html"):
                if not ctx.config.is_initialized:
                    self._send_redirect("/setup")
                    return
                if ctx.config.auth_enabled and not self._is_authed():
                    self._send_redirect("/login")
                    return
                self._send_static("index.html", head_only=head_only)
                return

            if path == "/api/setup/info":
                snap = ctx.config.snapshot()
                self._send_json({
                    "initialized": ctx.config.is_initialized,
                    "app_name": APP_NAME,
                    "version": APP_VERSION,
                    "default_media_dirs": snap["library"]["media_dirs"],
                    "default_username": snap["server"]["username"],
                    "default_allow_lan": snap["server"]["host"] == "0.0.0.0",
                })
                return

            if path == "/api/auth/status":
                info = self._session_info()
                self._send_json({
                    "initialized": ctx.config.is_initialized,
                    "auth_enabled": ctx.config.auth_enabled,
                    "authenticated": info is not None,
                    "username": info["username"] if info else ctx.config.snapshot()["server"]["username"],
                    "role": info["role"] if info else "",
                    "expires_at": info["expires_at"] if info else "",
                })
                return

            # Protected APIs
            if not ctx.config.is_initialized:
                self._send_json({"error": "尚未完成初始化设置", "code": "not_initialized"}, 403)
                return
            sess = self._session_info()
            if sess is None:
                self._send_json({"error": "请先登录", "code": "unauthorized"}, 401)
                return
            is_admin = sess["role"] == "admin"

            if path == "/api/backup/export":
                if not is_admin:
                    self._send_json({"error": "临时账号无权限执行此操作", "code": "forbidden"}, 403)
                    return
                include_cfg = q_one("include_config", "0") in ("1", "true", "yes")
                zip_bytes, fname = export_backup_zip(ctx.config, ctx.db, include_config=include_cfg)
                self._send_bytes(
                    zip_bytes,
                    "application/zip",
                    extra_headers={"Content-Disposition": f'attachment; filename="{fname}"'},
                    head_only=head_only,
                )
                return

            if path == "/api/status":
                facets = ctx.db.list_facets()
                port = ctx.config.snapshot()["server"]["port"]
                lan_ips = get_lan_ipv4_list()
                sr_status = ctx.scanner.get_status()
                if not is_admin:
                    sr_status = {
                        "scanning": False,
                        "scraping": False,
                        "current_item": "",
                        "queue_size": 0,
                        "last_scan_at": 0,
                        "last_scan_summary": "",
                        "scraped_ok": 0,
                        "scraped_fail": 0,
                        "logs": [],
                    }
                self._send_json({
                    "app_name": APP_NAME,
                    "version": APP_VERSION,
                    "role": sess["role"],
                    "username": sess["username"],
                    "expires_at": sess["expires_at"],
                    "is_local": _is_loopback(self._client_ip()),
                    "stats": facets["stats"],
                    "scanner": sr_status,
                    "scraper": ctx.scraper.get_status(),
                    "dlna": {
                        "enabled": bool(ctx.config.snapshot()["dlna"]["enabled"]),
                        "active": ctx.dlna_active,
                        "friendly_name": ctx.config.snapshot()["dlna"]["friendly_name"],
                        "require_auth": bool(ctx.config.snapshot()["dlna"].get("require_auth", False)),
                    },
                    "transcode": ctx.transcoder.get_status() if ctx.transcoder else {"enabled": False, "ffmpeg_available": False},
                    "lan_urls": [f"http://{ip}:{port}/" for ip in lan_ips] if is_admin else [],
                    "playlist_url": f"{self._base_url_for_client()}/kodi/playlist.m3u",
                    "config_path": str(ctx.config.config_path) if is_admin else "",
                    "media_dirs": ctx.config.snapshot()["library"]["media_dirs"] if is_admin else [],
                })
                return

            if path == "/api/facets":
                self._send_json(ctx.db.list_facets())
                return

            if path == "/api/actors":
                actors = ctx.db.list_actors(q=q_one("q"), sort=q_one("sort", "count_desc"))
                self._send_json({"actors": actors})
                return

            if path == "/api/actors/aliases":
                self._send_json({"aliases": ctx.db.list_aliases()})
                return

            if path == "/api/movies":
                try:
                    offset = max(0, int(q_one("offset", "0")))
                    limit = max(1, min(500, int(q_one("limit", "120"))))
                except ValueError:
                    offset, limit = 0, 120
                items, total = ctx.db.list_movies(
                    q=q_one("q"),
                    actor=q_one("actor"),
                    genre=q_one("genre"),
                    maker=q_one("maker"),
                    series=q_one("series"),
                    media_dir=q_one("media_dir"),
                    filter_mode=q_one("filter"),
                    sort=q_one("sort", "added_desc"),
                    offset=offset,
                    limit=limit,
                )
                sub_dir = ctx.config.snapshot()["library"]["info_subdir"]
                for it in items:
                    it["has_subtitle"] = _find_subtitle(it, sub_dir) is not None
                self._send_json({"items": items, "total": total})
                return

            m_movie = re.match(r"^/api/movies/(\d+)$", path)
            if m_movie:
                mv = ctx.db.get_movie(int(m_movie.group(1)))
                if not mv:
                    self._send_json({"error": "影片不存在"}, 404)
                    return
                sub_dir = ctx.config.snapshot()["library"]["info_subdir"]
                has_sub = _find_subtitle(mv, sub_dir) is not None
                base = self._base_url_for_client()
                v_name = urllib.parse.quote(Path(mv["file_path"]).name)
                s_name = urllib.parse.quote(f"{mv.get('info_key') or mv.get('code') or mv['id']}.srt")
                mv["has_subtitle"] = has_sub
                mv["info_dir"] = str(Path(mv["media_dir"]) / sub_dir)
                mv["stream_url"] = f"{base}/api/stream/{mv['id']}/{v_name}"
                mv["subtitle_srt_url"] = f"{base}/api/subtitle/{mv['id']}/{s_name}" if has_sub else ""
                mv["subtitle_vtt_url"] = f"{base}/api/subtitle/{mv['id']}.vtt" if has_sub else ""
                mv["playlist_url"] = f"{base}/api/playlist/{mv['id']}.m3u"
                mv["is_faststart"] = check_mp4_faststart(mv["file_path"])
                self._send_json({"movie": mv})
                return

            if path == "/api/transcode/status":
                self._send_json(ctx.transcoder.get_status() if ctx.transcoder else {"enabled": False, "ffmpeg_available": False})
                return

            m_cand = re.match(r"^/api/movies/(\d+)/candidates$", path)
            if m_cand:
                if not self._require_admin():
                    return
                mv = ctx.db.get_movie(int(m_cand.group(1)))
                if not mv:
                    self._send_json({"error": "影片不存在"}, 404)
                    return
                query = q_one("q") or mv["code"] or Path(mv["file_name"]).stem
                try:
                    cands = ctx.scraper.search_candidates(query)
                    self._send_json({"query": query, "candidates": cands[:20]})
                except Exception as exc:
                    self._send_json({"error": f"搜索刮削候选失败：{exc}"}, 502)
                return

            if path == "/api/settings":
                if not self._require_admin():
                    return
                self._send_json({"settings": ctx.config.public_dict()})
                return

            if path == "/api/temp-users":
                if not self._require_admin():
                    return
                self._send_json({"users": ctx.config.list_temp_users()})
                return

            self._send_json({"error": "Not found"}, 404)

        # ---------- POST ----------
        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            # DLNA SOAP Control endpoints
            if path in ("/dlna/cds/control", "/dlna/cms/control"):
                if not self._dlna_auth_ok():
                    self._send_basic_challenge()
                    return
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                try:
                    if path == "/dlna/cds/control":
                        base = self._base_url_for_client()
                        name = ctx.config.snapshot()["dlna"]["friendly_name"]
                        xml_resp = handle_cds_soap(raw, ctx.db, base, name)
                    else:
                        xml_resp = handle_cms_soap(raw)
                    self._send_bytes(xml_resp, 'text/xml; charset="utf-8"')
                except Exception:
                    self._send_bytes(b"SOAP Error", "text/plain", status=500)
                return

            # Raw binary upload endpoint for backup ZIP import
            if path == "/api/backup/import":
                if not ctx.config.is_initialized:
                    self._send_json({"error": "尚未初始化", "code": "not_initialized"}, 403)
                    return
                if not self._is_authed():
                    self._send_json({"error": "请先登录", "code": "unauthorized"}, 401)
                    return
                if not self._require_admin():
                    return
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    self._send_json({"error": "无效的文件大小"}, 400)
                    return
                if length <= 0 or length > 200 * 1024 * 1024:
                    self._send_json({"error": "备份文件大小需在 1B 到 200MB 之间"}, 400)
                    return
                raw_zip = self.rfile.read(length)
                res = import_backup_zip(raw_zip, ctx.config, ctx.db)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            body, err = self._read_json()
            if err or body is None:
                self._send_json({"error": err or "请求无效"}, 400)
                return

            if path == "/api/setup":
                if ctx.config.is_initialized:
                    self._send_json({"error": "已完成初始化，请直接登录"}, 409)
                    return
                username = str(body.get("username") or "admin").strip()
                password = str(body.get("password") or "")
                confirm = str(body.get("confirm_password") or "")
                skip_pw = bool(body.get("skip_password", False))
                allow_lan = bool(body.get("allow_lan", True))
                media_dir_raw = str(body.get("media_dir") or "").strip()

                if len(username) < 2 or len(username) > 32:
                    self._send_json({"error": "用户名长度需在 2 到 32 个字符之间"}, 400)
                    return
                if not skip_pw:
                    if len(password) < 4:
                        self._send_json({"error": "密码长度至少 4 位（如不需要密码，可勾选免登录）"}, 400)
                        return
                    if password != confirm:
                        self._send_json({"error": "两次输入的密码不一致"}, 400)
                        return
                else:
                    password = ""

                dirs = None
                if media_dir_raw:
                    p = Path(media_dir_raw.strip('"').strip("'"))
                    if not p.is_absolute() or not p.is_dir():
                        self._send_json({"error": "媒体目录不存在或不是完整绝对路径"}, 400)
                        return
                    dirs = [str(p.resolve())]

                ctx.config.complete_setup(username, password, media_dirs=dirs, allow_lan=allow_lan)
                if dirs:
                    ctx.scanner.trigger_scan_async()
                tok = ctx.sessions.create("admin", username) if password else None
                self._send_json({"ok": True, "auth_enabled": bool(password)}, set_cookie=tok)
                return

            if path == "/api/login":
                if not ctx.config.is_initialized:
                    self._send_json({"error": "尚未初始化", "code": "not_initialized"}, 403)
                    return
                user = str(body.get("username") or "")
                pw = str(body.get("password") or "")
                auth_res = ctx.config.authenticate(user, pw)
                if not auth_res:
                    self._send_json({"error": "用户名或密码错误（或临时账号已过期/禁用）"}, 401)
                    return
                role, authed_user, expires_at = auth_res
                self._send_json(
                    {"ok": True, "role": role, "username": authed_user, "expires_at": expires_at},
                    set_cookie=ctx.sessions.create(role, authed_user),
                )
                return

            if path == "/api/logout":
                ctx.sessions.delete(self._parse_cookie())
                self._send_json({"ok": True}, clear_cookie=True)
                return

            if not ctx.config.is_initialized:
                self._send_json({"error": "尚未初始化", "code": "not_initialized"}, 403)
                return
            sess = self._session_info()
            if sess is None:
                self._send_json({"error": "请先登录", "code": "unauthorized"}, 401)
                return

            # Endpoints permitted for temporary users (playback control only)
            if path == "/api/transcode/stop":
                sid = str(body.get("session_id") or "").strip()
                stopped = ctx.transcoder.stop_session(sid) if ctx.transcoder else False
                self._send_json({"ok": True, "stopped": stopped})
                return

            m_prog = re.match(r"^/api/movies/(\d+)/progress$", path)
            if m_prog:
                mid = int(m_prog.group(1))
                pos = float(body.get("position") or 0)
                dur = float(body.get("duration") or 0)
                ctx.db.update_progress(mid, pos, dur)
                self._send_json({"ok": True})
                return

            m_played = re.match(r"^/api/movies/(\d+)/played$", path)
            if m_played:
                ctx.db.mark_played(int(m_played.group(1)))
                self._send_json({"ok": True})
                return

            # Everything below is admin-only
            if sess["role"] != "admin":
                self._send_json({"error": "临时账号无权限执行此操作", "code": "forbidden"}, 403)
                return

            if path == "/api/temp-users":
                ok, msg, user_obj = ctx.config.add_temp_user(
                    username=str(body.get("username") or ""),
                    password=str(body.get("password") or ""),
                    expires_at=str(body.get("expires_at") or ""),
                    note=str(body.get("note") or ""),
                    enabled=bool(body.get("enabled", True)),
                )
                self._send_json(
                    {"ok": ok, "message": msg, "user": user_obj, "users": ctx.config.list_temp_users()},
                    status=200 if ok else 400,
                )
                return

            if path == "/api/scrape-subtitles":
                cnt = ctx.scanner.enqueue_missing_subtitles(include_failed=bool(body.get("include_failed", True)))
                self._send_json({"ok": True, "queued": cnt})
                return

            if path == "/api/translate-all":
                cnt = ctx.scanner.enqueue_translate_all(force=bool(body.get("force", False)))
                self._send_json({"ok": True, "queued": cnt})
                return

            if path == "/api/transcode/reprobe":
                if not ctx.transcoder:
                    self._send_json({"error": "转码模块未初始化"}, 503)
                    return
                self._send_json({"ok": True, "transcode": ctx.transcoder.probe()})
                return

            if path == "/api/faststart-all":
                if not ctx.transcoder:
                    self._send_json({"error": "转码模块未初始化"}, 503)
                    return
                ok, cnt, msg = ctx.transcoder.enqueue_faststart_all()
                self._send_json({"ok": ok, "queued": cnt, "message": msg}, status=200 if ok else 400)
                return

            m_fs = re.match(r"^/api/movies/(\d+)/faststart$", path)
            if m_fs:
                if not ctx.transcoder:
                    self._send_json({"error": "转码模块未初始化"}, 503)
                    return
                mid = int(m_fs.group(1))
                ok, msg = ctx.transcoder.faststart_movie(mid)
                mv = ctx.db.get_movie(mid)
                if mv:
                    mv["is_faststart"] = check_mp4_faststart(mv["file_path"])
                self._send_json({"ok": ok, "message": msg, "movie": mv}, status=200 if ok else 400)
                return

            if path == "/api/actors/merge":
                raw_ids = body.get("source_ids") or []
                try:
                    source_ids = [int(x) for x in raw_ids]
                except (TypeError, ValueError):
                    self._send_json({"error": "无效的演员 ID 列表"}, 400)
                    return
                target_name = str(body.get("target_name") or "").strip()
                remember = bool(body.get("remember_aliases", True))
                res = ctx.db.merge_actors(source_ids, target_name, remember_aliases=remember)
                if not res.get("ok"):
                    self._send_json(res, status=400)
                    return
                for mid in res.get("affected_movie_ids") or []:
                    ctx.scraper.sync_movie_info_files(int(mid))
                self._send_json(res)
                return

            m_rename_actor = re.match(r"^/api/actors/(\d+)/rename$", path)
            if m_rename_actor:
                aid = int(m_rename_actor.group(1))
                new_name = str(body.get("new_name") or "").strip()
                remember = bool(body.get("remember_alias", True))
                res = ctx.db.merge_actors([aid], new_name, remember_aliases=remember)
                if not res.get("ok"):
                    self._send_json(res, status=400)
                    return
                for mid in res.get("affected_movie_ids") or []:
                    ctx.scraper.sync_movie_info_files(int(mid))
                self._send_json(res)
                return

            if path == "/api/actors/aliases/delete":
                alias = str(body.get("alias") or "").strip()
                if not alias:
                    self._send_json({"error": "别名不能为空"}, 400)
                    return
                ctx.db.delete_alias(alias)
                self._send_json({"ok": True})
                return

            if path == "/api/backup/import-folder":
                folder = str(body.get("folder") or "").strip()
                res = import_from_local_folder(folder, ctx.config, ctx.db)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/scan":
                ctx.scanner.trigger_scan_async(scrape_after=body.get("auto_scrape"))
                self._send_json({"ok": True, "message": "已开始扫描媒体目录"})
                return

            if path == "/api/scrape-all":
                cnt = ctx.scanner.enqueue_all_unscraped(include_failed=bool(body.get("include_failed", True)))
                self._send_json({"ok": True, "queued": cnt})
                return

            if path == "/api/check-dir":
                raw_dir = str(body.get("path") or "").strip().strip('"').strip("'")
                if not raw_dir:
                    self._send_json({"ok": False, "message": "请输入目录路径"})
                    return
                p = Path(raw_dir)
                if not p.is_absolute():
                    self._send_json({"ok": False, "message": "请输入完整绝对路径（如 E:\\Movies）"})
                    return
                if not p.exists() or not p.is_dir():
                    self._send_json({"ok": False, "message": "目录不存在"})
                    return
                exts = ctx.config.get_extensions()
                count = 0
                try:
                    for root, dirnames, files in os.walk(p):
                        dirnames[:] = [d for d in dirnames if d.lower() != "info"]
                        for f in files:
                            if Path(f).suffix.lower() in exts:
                                count += 1
                                if count >= 9999:
                                    break
                except OSError as exc:
                    self._send_json({"ok": False, "message": f"无法读取：{exc}"})
                    return
                self._send_json({"ok": True, "path": str(p.resolve()), "video_count": count, "message": f"目录有效，检测到约 {count} 个视频文件"})
                return

            m_scrape = re.match(r"^/api/movies/(\d+)/scrape$", path)
            if m_scrape:
                mid = int(m_scrape.group(1))
                ok, msg = ctx.scraper.scrape_movie(
                    mid,
                    provider=str(body.get("provider") or "").strip(),
                    provider_id=str(body.get("provider_id") or "").strip(),
                    force_query=str(body.get("query") or "").strip(),
                )
                mv = ctx.db.get_movie(mid)
                self._send_json({"ok": ok, "message": msg, "movie": mv}, status=200 if ok else 400)
                return

            m_scrape_sub = re.match(r"^/api/movies/(\d+)/scrape-subtitle$", path)
            if m_scrape_sub:
                mid = int(m_scrape_sub.group(1))
                ok, msg = ctx.scraper.scrape_subtitle(mid, force=bool(body.get("force", True)))
                mv = ctx.db.get_movie(mid)
                self._send_json({"ok": ok, "message": msg, "movie": mv}, status=200 if ok else 400)
                return

            m_translate = re.match(r"^/api/movies/(\d+)/translate$", path)
            if m_translate:
                mid = int(m_translate.group(1))
                ok, msg = ctx.scraper.translate_movie(mid, force=bool(body.get("force", True)))
                mv = ctx.db.get_movie(mid)
                self._send_json({"ok": ok, "message": msg, "movie": mv}, status=200 if ok else 400)
                return

            m_imp_info = re.match(r"^/api/movies/(\d+)/import-info$", path)
            if m_imp_info:
                mid = int(m_imp_info.group(1))
                fname = str(body.get("filename") or "info.nfo")
                content_str = body.get("content")
                if content_str is not None:
                    raw = str(content_str).encode("utf-8")
                else:
                    b64 = str(body.get("data_base64") or "")
                    try:
                        raw = base64.b64decode(b64)
                    except Exception:
                        self._send_json({"error": "文件内容解码失败"}, 400)
                        return
                ok, msg = import_single_info_content(mid, fname, raw, ctx.config, ctx.db)
                self._send_json({"ok": ok, "message": msg, "movie": ctx.db.get_movie(mid)}, status=200 if ok else 400)
                return

            m_imp_sub = re.match(r"^/api/movies/(\d+)/subtitle$", path)
            if m_imp_sub:
                mid = int(m_imp_sub.group(1))
                fname = str(body.get("filename") or "sub.srt")
                b64 = str(body.get("data_base64") or "")
                try:
                    raw = base64.b64decode(b64)
                except Exception:
                    self._send_json({"error": "字幕解码失败"}, 400)
                    return
                ok, msg = import_single_subtitle_content(mid, fname, raw, ctx.config, ctx.db)
                self._send_json({"ok": ok, "message": msg, "movie": ctx.db.get_movie(mid)}, status=200 if ok else 400)
                return

            # (m_prog and m_played handled before admin gate above)

            m_fav = re.match(r"^/api/movies/(\d+)/favorite$", path)
            if m_fav:
                mid = int(m_fav.group(1))
                want = body.get("favorite") if "favorite" in body else None
                new_state = ctx.db.set_favorite(mid, None if want is None else bool(want))
                if new_state is None:
                    self._send_json({"error": "影片不存在"}, 404)
                    return
                mv = ctx.db.get_movie(mid)
                self._send_json({"ok": True, "is_favorite": new_state, "movie": mv})
                return

            m_poster = re.match(r"^/api/movies/(\d+)/poster$", path)
            if m_poster:
                mid = int(m_poster.group(1))
                mv = ctx.db.get_movie(mid)
                if not mv:
                    self._send_json({"error": "影片不存在"}, 404)
                    return
                data_url = str(body.get("data_url") or "")
                m = re.match(r"^data:image/(jpeg|jpg|png|webp);base64,(.+)$", data_url, re.IGNORECASE | re.DOTALL)
                if not m:
                    self._send_json({"error": "仅支持 JPG / PNG / WebP 图片"}, 400)
                    return
                ext = ".jpg" if m.group(1).lower() in ("jpg", "jpeg") else f".{m.group(1).lower()}"
                try:
                    raw_img = base64.b64decode(m.group(2))
                except Exception:
                    self._send_json({"error": "图片解码失败"}, 400)
                    return
                info_dir = Path(mv["media_dir"]) / ctx.config.snapshot()["library"]["info_subdir"]
                info_dir.mkdir(parents=True, exist_ok=True)
                out = info_dir / f"{mv['info_key']}-poster{ext}"
                out.write_bytes(raw_img)
                ctx.db.set_poster_path(mid, str(out))
                self._send_json({"ok": True, "poster_path": str(out)})
                return

            if path == "/api/open-folder":
                if not _is_loopback(self._client_ip()):
                    self._send_json({"error": "仅支持在本机打开文件夹"}, 403)
                    return
                raw_p = str(body.get("path") or "").strip()
                target = None
                if raw_p:
                    cand = Path(raw_p)
                    if cand.exists():
                        target = cand if cand.is_dir() else cand.parent
                if target is None:
                    dirs = ctx.config.snapshot()["library"]["media_dirs"]
                    target = Path(dirs[0]) if dirs else ctx.config.app_dir
                if os.name == "nt":
                    try:
                        os.startfile(str(target))
                    except OSError as exc:
                        self._send_json({"error": f"打开失败：{exc}"}, 500)
                        return
                self._send_json({"ok": True})
                return

            if path == "/api/shutdown":
                self._send_json({"ok": True})
                threading.Thread(target=ctx.on_shutdown, daemon=True).start()
                return

            self._send_json({"error": "Not found"}, 404)

        # ---------- PUT ----------
        def do_PUT(self) -> None:
            if not self._is_authed():
                self._send_json({"error": "请先登录", "code": "unauthorized"}, 401)
                return
            if not self._require_admin():
                return

            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            body, err = self._read_json()
            if err or body is None:
                self._send_json({"error": err or "请求无效"}, 400)
                return

            m_tu = re.match(r"^/api/temp-users/([^/]+)$", path)
            if m_tu:
                uname = urllib.parse.unquote(m_tu.group(1))
                ok, msg, user_obj = ctx.config.update_temp_user(uname, body)
                if ok and user_obj and user_obj.get("status") != "active":
                    ctx.sessions.revoke_user(uname, "temp")
                self._send_json(
                    {"ok": ok, "message": msg, "user": user_obj, "users": ctx.config.list_temp_users()},
                    status=200 if ok else 400,
                )
                return

            m_movie = re.match(r"^/api/movies/(\d+)$", path)
            if m_movie:
                mid = int(m_movie.group(1))
                ok, msg = ctx.scraper.save_manual_metadata(mid, body)
                mv = ctx.db.get_movie(mid)
                self._send_json({"ok": ok, "message": msg, "movie": mv}, status=200 if ok else 400)
                return

            if path == "/api/settings":
                old = ctx.config.snapshot()
                updates: dict = {}
                for sec in ("server", "library", "dlna", "scraper", "transcode"):
                    if sec in body and isinstance(body[sec], dict):
                        updates[sec] = body[sec]

                # Validate numeric fields gently
                if "server" in updates and "port" in updates["server"]:
                    p = int(updates["server"]["port"] or 8096)
                    if p < 1 or p > 65535:
                        self._send_json({"error": "端口号必须在 1-65535 之间"}, 400)
                        return
                    updates["server"]["port"] = p

                if "library" in updates:
                    if "min_file_size_mb" in updates["library"]:
                        updates["library"]["min_file_size_mb"] = max(0, int(updates["library"]["min_file_size_mb"] or 0))
                    if "scan_interval_seconds" in updates["library"]:
                        updates["library"]["scan_interval_seconds"] = max(0, int(updates["library"]["scan_interval_seconds"] or 0))

                if "scraper" in updates and "timeout_seconds" in updates["scraper"]:
                    updates["scraper"]["timeout_seconds"] = max(5, min(120, int(updates["scraper"]["timeout_seconds"] or 25)))

                if "transcode" in updates:
                    if "max_sessions" in updates["transcode"]:
                        updates["transcode"]["max_sessions"] = max(1, min(6, int(updates["transcode"]["max_sessions"] or 2)))
                    if "segment_seconds" in updates["transcode"]:
                        updates["transcode"]["segment_seconds"] = max(2, min(10, int(updates["transcode"]["segment_seconds"] or 4)))

                new_snap = ctx.config.update(updates)

                need_tc_reprobe = bool(
                    ctx.transcoder
                    and (
                        new_snap["transcode"]["ffmpeg_path"] != old["transcode"]["ffmpeg_path"]
                        or new_snap["transcode"]["hwaccel"] != old["transcode"]["hwaccel"]
                        or new_snap["transcode"]["enabled"] != old["transcode"]["enabled"]
                    )
                )
                if need_tc_reprobe and ctx.transcoder:
                    threading.Thread(target=ctx.transcoder.probe, daemon=True).start()

                need_scraper_restart = (
                    new_snap["scraper"]["mode"] != old["scraper"]["mode"]
                    or new_snap["scraper"]["proxy"] != old["scraper"]["proxy"]
                )
                need_app_restart = (
                    new_snap["server"]["host"] != old["server"]["host"]
                    or new_snap["server"]["port"] != old["server"]["port"]
                    or new_snap["dlna"]["enabled"] != old["dlna"]["enabled"]
                )
                need_rescan = (
                    new_snap["library"]["media_dirs"] != old["library"]["media_dirs"]
                    or new_snap["library"]["info_subdir"] != old["library"]["info_subdir"]
                    or new_snap["library"]["video_extensions"] != old["library"]["video_extensions"]
                    or new_snap["library"]["min_file_size_mb"] != old["library"]["min_file_size_mb"]
                )

                if need_scraper_restart:
                    threading.Thread(target=ctx.scraper.restart, daemon=True).start()
                if need_rescan:
                    ctx.scanner.trigger_scan_async()

                self._send_json({
                    "ok": True,
                    "settings": ctx.config.public_dict(),
                    "app_restart_needed": need_app_restart,
                    "scraper_restarted": need_scraper_restart,
                    "rescan_started": need_rescan,
                })
                return

            self._send_json({"error": "Not found"}, 404)

        # ---------- DELETE ----------
        def do_DELETE(self) -> None:
            if not self._is_authed():
                self._send_json({"error": "请先登录", "code": "unauthorized"}, 401)
                return
            if not self._require_admin():
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            m_tu = re.match(r"^/api/temp-users/([^/]+)$", path)
            if m_tu:
                uname = urllib.parse.unquote(m_tu.group(1))
                ok, msg = ctx.config.delete_temp_user(uname)
                if ok:
                    ctx.sessions.revoke_user(uname, "temp")
                self._send_json(
                    {"ok": ok, "message": msg, "users": ctx.config.list_temp_users()},
                    status=200 if ok else 404,
                )
                return
            self._send_json({"error": "Not found"}, 404)

    return Handler


def create_server(host: str, port: int, ctx: AppContext) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), make_handler(ctx))
    srv.daemon_threads = True
    return srv
