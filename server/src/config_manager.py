# -*- coding: utf-8 -*-
"""Plaintext config.ini manager for MyMediaHub."""

from __future__ import annotations

import configparser
import hmac
import os
import threading
from pathlib import Path

APP_NAME = "私人影音库 (MyMedia)"
APP_VERSION = "1.5.0"

DEFAULT_EXTENSIONS = ".mp4,.mkv,.avi,.wmv,.mov,.m4v,.webm,.ts,.flv,.mpg,.mpeg,.rmvb"
DEFAULT_PROVIDERS = "FANZA,JAV321,JavBus,MGS,FALENO,DAHLIA,SOD,FC2,FC2DB,FC2PPVDB,HEYZO,1Pondo,Caribbeancom,TOKYO-HOT"


def detect_windows_system_proxy() -> str:
    """Read Windows IE/system HTTP proxy URL if enabled, else return ''."""
    if os.name != "nt":
        return ""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enabled:
                return ""
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
            server = str(server or "").strip()
            if not server:
                return ""
            # Handle format "http=127.0.0.1:7890;https=127.0.0.1:7890"
            if "=" in server:
                mapping: dict[str, str] = {}
                for part in server.split(";"):
                    if "=" in part:
                        k, v = part.split("=", 1)
                        mapping[k.strip().lower()] = v.strip()
                server = mapping.get("https") or mapping.get("http") or ""
            if not server:
                return ""
            if "://" not in server:
                server = "http://" + server
            return server
    except OSError:
        return ""


def resolve_proxy(proxy_setting: str) -> str:
    raw = (proxy_setting or "").strip()
    low = raw.lower()
    if low in ("direct", "none", "off", "false", "no"):
        return ""
    if low in ("", "auto", "system"):
        env_p = (
            os.environ.get("HTTPS_PROXY")
            or os.environ.get("HTTP_PROXY")
            or os.environ.get("https_proxy")
            or os.environ.get("http_proxy")
            or ""
        ).strip()
        if env_p:
            return env_p
        return detect_windows_system_proxy()
    if "://" not in raw:
        return "http://" + raw
    return raw


def _parse_bool(p: configparser.ConfigParser, sec: str, key: str, default: bool) -> bool:
    try:
        return p.getboolean(sec, key, fallback=default)
    except ValueError:
        return default


def _parse_int(
    p: configparser.ConfigParser,
    sec: str,
    key: str,
    default: int,
    lo: int = 0,
    hi: int = 10_000_000,
) -> int:
    try:
        v = p.getint(sec, key, fallback=default)
        return max(lo, min(hi, v))
    except ValueError:
        return default


def _parse_dirs(raw: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for part in (raw or "").replace("\n", ";").split(";"):
        s = part.strip().strip('"').strip("'")
        if not s:
            continue
        try:
            norm = str(Path(s).resolve())
        except OSError:
            norm = s
        key = norm.lower() if os.name == "nt" else norm
        if key not in seen:
            seen.add(key)
            out.append(norm)
    return out


class ConfigManager:
    """Thread-safe plaintext config.ini manager (stored in app_dir/config.ini)."""

    def __init__(self, app_dir: Path) -> None:
        self.app_dir = app_dir.resolve()
        self.config_path = self.app_dir / "config.ini"
        self.data_dir = self.app_dir / "data"
        self._lock = threading.RLock()
        self._data: dict = {}
        self.load()

    def _defaults(self) -> dict:
        return {
            "server": {
                "initialized": False,
                "host": "0.0.0.0",
                "port": 8096,
                "open_browser": True,
                "username": "admin",
                "access_password": "",
            },
            "library": {
                "media_dirs": [str(self.app_dir)],
                "video_extensions": DEFAULT_EXTENSIONS,
                "info_subdir": "info",
                "min_file_size_mb": 20,
                "scan_interval_seconds": 60,
                "auto_scrape": True,
            },
            "dlna": {
                "enabled": True,
                "friendly_name": "MyMedia 私人影音库",
                "require_auth": False,
            },
            "scraper": {
                "mode": "builtin",
                "external_url": "",
                "external_token": "",
                "proxy": "auto",
                "preferred_providers": DEFAULT_PROVIDERS,
                "fetch_actor_avatars": True,
                "fetch_fanart": True,
                "auto_scrape_subtitles": True,
                "subtitle_sources": "subtitlecat,jav50,javbuzz",
                "auto_translate_zh": True,
                "translate_provider": "auto",
                "translate_api_url": "",
                "translate_api_key": "",
                "translate_model": "gpt-4o-mini",
                "timeout_seconds": 25,
                "builtin_port": 18190,
            },
            "transcode": {
                "enabled": True,
                "ffmpeg_path": "auto",
                "hwaccel": "auto",
                "default_wan_quality": "720p",
                "max_sessions": 2,
                "segment_seconds": 4,
                "hls_bitrate_1080p": "4000k",
                "hls_bitrate_720p": "2000k",
                "hls_bitrate_480p": "1000k",
                "hls_bitrate_360p": "600k",
                "auto_faststart": False,
            },
        }

    def load(self) -> dict:
        with self._lock:
            cfg = self._defaults()
            if not self.config_path.exists():
                self._data = cfg
                self._write_locked()
                return self.snapshot()

            p = configparser.ConfigParser(interpolation=None)
            p.read(self.config_path, encoding="utf-8-sig")

            cfg["server"]["host"] = p.get("server", "host", fallback="0.0.0.0").strip() or "0.0.0.0"
            cfg["server"]["port"] = _parse_int(p, "server", "port", 8096, 1, 65535)
            cfg["server"]["open_browser"] = _parse_bool(p, "server", "open_browser", True)
            cfg["server"]["username"] = p.get("server", "username", fallback="admin").strip() or "admin"
            cfg["server"]["access_password"] = p.get("server", "access_password", fallback="").strip()
            has_init_key = p.has_option("server", "initialized")
            if has_init_key:
                cfg["server"]["initialized"] = _parse_bool(p, "server", "initialized", False)
            else:
                # Backward-compatible: if upgrading from v1.0 without password, show setup wizard once.
                cfg["server"]["initialized"] = bool(cfg["server"]["access_password"])

            raw_dirs = p.get("library", "media_dirs", fallback=str(self.app_dir))
            dirs = _parse_dirs(raw_dirs)
            cfg["library"]["media_dirs"] = dirs if dirs else [str(self.app_dir)]
            exts = p.get("library", "video_extensions", fallback=DEFAULT_EXTENSIONS).strip()
            cfg["library"]["video_extensions"] = exts or DEFAULT_EXTENSIONS
            info_sub = p.get("library", "info_subdir", fallback="info").strip().strip("\\/")
            cfg["library"]["info_subdir"] = info_sub or "info"
            cfg["library"]["min_file_size_mb"] = _parse_int(p, "library", "min_file_size_mb", 20, 0, 100_000)
            cfg["library"]["scan_interval_seconds"] = _parse_int(p, "library", "scan_interval_seconds", 60, 0, 86400)
            cfg["library"]["auto_scrape"] = _parse_bool(p, "library", "auto_scrape", True)

            cfg["dlna"]["enabled"] = _parse_bool(p, "dlna", "enabled", True)
            cfg["dlna"]["friendly_name"] = p.get("dlna", "friendly_name", fallback="MyMedia 私人影音库").strip() or "MyMedia 私人影音库"
            cfg["dlna"]["require_auth"] = _parse_bool(p, "dlna", "require_auth", False)

            mode = p.get("scraper", "mode", fallback="builtin").strip().lower()
            if mode not in ("builtin", "external", "local_only"):
                mode = "builtin"
            cfg["scraper"]["mode"] = mode
            cfg["scraper"]["external_url"] = p.get("scraper", "external_url", fallback="").strip().rstrip("/")
            cfg["scraper"]["external_token"] = p.get("scraper", "external_token", fallback="").strip()
            cfg["scraper"]["proxy"] = p.get("scraper", "proxy", fallback="auto").strip() or "auto"
            cfg["scraper"]["preferred_providers"] = p.get("scraper", "preferred_providers", fallback=DEFAULT_PROVIDERS).strip()
            cfg["scraper"]["fetch_actor_avatars"] = _parse_bool(p, "scraper", "fetch_actor_avatars", True)
            cfg["scraper"]["fetch_fanart"] = _parse_bool(p, "scraper", "fetch_fanart", True)
            cfg["scraper"]["auto_scrape_subtitles"] = _parse_bool(p, "scraper", "auto_scrape_subtitles", True)
            cfg["scraper"]["subtitle_sources"] = p.get("scraper", "subtitle_sources", fallback="subtitlecat,jav50,javbuzz").strip() or "subtitlecat,jav50,javbuzz"
            cfg["scraper"]["auto_translate_zh"] = _parse_bool(p, "scraper", "auto_translate_zh", True)
            cfg["scraper"]["translate_provider"] = p.get("scraper", "translate_provider", fallback="auto").strip().lower() or "auto"
            cfg["scraper"]["translate_api_url"] = p.get("scraper", "translate_api_url", fallback="").strip()
            cfg["scraper"]["translate_api_key"] = p.get("scraper", "translate_api_key", fallback="").strip()
            cfg["scraper"]["translate_model"] = p.get("scraper", "translate_model", fallback="gpt-4o-mini").strip() or "gpt-4o-mini"
            cfg["scraper"]["timeout_seconds"] = _parse_int(p, "scraper", "timeout_seconds", 25, 5, 120)
            cfg["scraper"]["builtin_port"] = _parse_int(p, "scraper", "builtin_port", 18190, 1024, 65535)

            cfg["transcode"]["enabled"] = _parse_bool(p, "transcode", "enabled", True)
            cfg["transcode"]["ffmpeg_path"] = p.get("transcode", "ffmpeg_path", fallback="auto").strip() or "auto"
            hw = p.get("transcode", "hwaccel", fallback="auto").strip().lower()
            if hw not in ("auto", "qsv", "nvenc", "amf", "cpu"):
                hw = "auto"
            cfg["transcode"]["hwaccel"] = hw
            dwq = p.get("transcode", "default_wan_quality", fallback="720p").strip().lower()
            if dwq not in ("direct", "1080p", "720p", "480p", "360p"):
                dwq = "720p"
            cfg["transcode"]["default_wan_quality"] = dwq
            cfg["transcode"]["max_sessions"] = _parse_int(p, "transcode", "max_sessions", 2, 1, 6)
            cfg["transcode"]["segment_seconds"] = _parse_int(p, "transcode", "segment_seconds", 4, 2, 10)
            cfg["transcode"]["hls_bitrate_1080p"] = p.get("transcode", "hls_bitrate_1080p", fallback="4000k").strip() or "4000k"
            cfg["transcode"]["hls_bitrate_720p"] = p.get("transcode", "hls_bitrate_720p", fallback="2000k").strip() or "2000k"
            cfg["transcode"]["hls_bitrate_480p"] = p.get("transcode", "hls_bitrate_480p", fallback="1000k").strip() or "1000k"
            cfg["transcode"]["hls_bitrate_360p"] = p.get("transcode", "hls_bitrate_360p", fallback="600k").strip() or "600k"
            cfg["transcode"]["auto_faststart"] = _parse_bool(p, "transcode", "auto_faststart", False)

            self._data = cfg
            return self.snapshot()

    def _write_locked(self) -> None:
        s = self._data["server"]
        l = self._data["library"]
        d = self._data["dlna"]
        sc = self._data["scraper"]
        tc = self._data["transcode"]

        b = lambda v: "true" if v else "false"
        dirs_line = ";".join(l["media_dirs"])

        content = (
            "# ==========================================================\n"
            "# 私人影音库 (MyMedia) 配置文件（纯明文存放）\n"
            "# 说明：修改监听地址/端口或 DLNA 开关后需重启软件生效\n"
            "# ==========================================================\n\n"
            "[server]\n"
            "# 是否已完成首次初始化（改为 false 重启后可重新走初始化向导设置用户名密码）\n"
            f"initialized = {b(s['initialized'])}\n"
            "# Web 监听地址：0.0.0.0 允许局域网访问，127.0.0.1 仅本机\n"
            f"host = {s['host']}\n"
            "# Web 与 DLNA 共用端口（默认 8096，与 Jellyfin 一致）\n"
            f"port = {s['port']}\n"
            "# 启动时是否自动打开浏览器\n"
            f"open_browser = {b(s['open_browser'])}\n"
            "# 登录用户名\n"
            f"username = {s['username']}\n"
            "# 访问密码（明文；留空表示免登录直接打开）\n"
            f"access_password = {s['access_password']}\n\n"
            "[library]\n"
            "# 媒体文件夹列表，多个目录用英文分号 ; 分隔\n"
            f"media_dirs = {dirs_line}\n"
            "# 扫描的视频扩展名（逗号分隔）\n"
            f"video_extensions = {l['video_extensions']}\n"
            "# 刮削结果存放子目录名（每个媒体目录下自动创建，如 D:\\Movies\\info）\n"
            f"info_subdir = {l['info_subdir']}\n"
            "# 忽略小于此大小的文件（MB），用于跳过广告/预览碎片\n"
            f"min_file_size_mb = {l['min_file_size_mb']}\n"
            "# 自动定时扫描间隔（秒，0 表示关闭定时扫描）\n"
            f"scan_interval_seconds = {l['scan_interval_seconds']}\n"
            "# 扫描到新影片后是否自动刮削\n"
            f"auto_scrape = {b(l['auto_scrape'])}\n\n"
            "[dlna]\n"
            "# 是否开启 DLNA / UPnP 媒体服务器（供 Kodi / VLC / 电视发现浏览）\n"
            f"enabled = {b(d['enabled'])}\n"
            "# DLNA 设备显示名称\n"
            f"friendly_name = {d['friendly_name']}\n"
            "# 是否对 DLNA、M3U 播放列表及视频/字幕直链启用用户名密码验证（HTTP Basic Auth，复用 [server] 账号密码）\n"
            "# 注意：传统电视等标准 DLNA 设备不支持登录弹框，开启后适用于 Kodi / VLC / 浏览器 / MyMedia 安卓端\n"
            f"require_auth = {b(d['require_auth'])}\n\n"
            "[scraper]\n"
            "# 刮削模式：builtin（内置 MetaTube）、external（外部 MetaTube）、local_only（仅本地 info）\n"
            f"mode = {sc['mode']}\n"
            "# external 模式下的 MetaTube 服务地址与令牌（例如 http://127.0.0.1:8080）\n"
            f"external_url = {sc['external_url']}\n"
            f"external_token = {sc['external_token']}\n"
            "# 代理设置：auto（自动读取系统代理）、direct（直连），或 http://127.0.0.1:7897\n"
            f"proxy = {sc['proxy']}\n"
            "# 刮削源优先级（逗号分隔）\n"
            f"preferred_providers = {sc['preferred_providers']}\n"
            "# 是否自动下载演员头像到 info/actors/\n"
            f"fetch_actor_avatars = {b(sc['fetch_actor_avatars'])}\n"
            "# 是否自动下载横版背景图（fanart）\n"
            f"fetch_fanart = {b(sc['fetch_fanart'])}\n"
            "# 是否自动刮削中文字幕（保存到 info/<番号>.srt）\n"
            f"auto_scrape_subtitles = {b(sc['auto_scrape_subtitles'])}\n"
            "# 中文字幕源优先级（逗号分隔：subtitlecat,jav50,javbuzz）\n"
            f"subtitle_sources = {sc['subtitle_sources']}\n"
            "# 是否自动将刮削的日文片名/简介/片商/系列/标签翻译为简体中文\n"
            f"auto_translate_zh = {b(sc['auto_translate_zh'])}\n"
            "# 翻译引擎：auto（MyMemory 免梯子优先，回退 Google）、mymemory、google_free 或 openai\n"
            f"translate_provider = {sc['translate_provider']}\n"
            "# openai 翻译模式下的接口地址/密钥/模型（明文）\n"
            f"translate_api_url = {sc['translate_api_url']}\n"
            f"translate_api_key = {sc['translate_api_key']}\n"
            f"translate_model = {sc['translate_model']}\n"
            "# 单次刮削超时时间（秒）\n"
            f"timeout_seconds = {sc['timeout_seconds']}\n"
            "# 内置 MetaTube 监听端口（仅 127.0.0.1）\n"
            f"builtin_port = {sc['builtin_port']}\n\n"
            "[transcode]\n"
            "# 是否启用 FFmpeg 实时转码（外网低码率 HLS，支持 Intel J4125 QuickSync 核显硬编）\n"
            f"enabled = {b(tc['enabled'])}\n"
            "# ffmpeg.exe 路径：auto（自动查找同目录、tools\\、bin\\ 或 PATH），或填写完整路径\n"
            f"ffmpeg_path = {tc['ffmpeg_path']}\n"
            "# 硬件加速：auto（自动优先 qsv -> nvenc -> amf -> cpu）、qsv、nvenc、amf 或 cpu\n"
            f"hwaccel = {tc['hwaccel']}\n"
            "# 推荐外网默认画质：direct（原画）、1080p、720p、480p、360p\n"
            f"default_wan_quality = {tc['default_wan_quality']}\n"
            "# 最大并发转码路数（J4125 核显建议 1-2）\n"
            f"max_sessions = {tc['max_sessions']}\n"
            "# HLS 分片时长（秒）\n"
            f"segment_seconds = {tc['segment_seconds']}\n"
            f"hls_bitrate_1080p = {tc['hls_bitrate_1080p']}\n"
            f"hls_bitrate_720p = {tc['hls_bitrate_720p']}\n"
            f"hls_bitrate_480p = {tc['hls_bitrate_480p']}\n"
            f"hls_bitrate_360p = {tc['hls_bitrate_360p']}\n"
            "# 扫描新 MP4 时是否自动无损执行 faststart（默认关闭，建议在 Web 设置里按需手动优化）\n"
            f"auto_faststart = {b(tc['auto_faststart'])}\n"
        )
        self.app_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.config_path.with_suffix(".ini.tmp")
        tmp.write_text(content, encoding="utf-8", newline="\n")
        os.replace(tmp, self.config_path)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "server": dict(self._data["server"]),
                "library": {
                    **self._data["library"],
                    "media_dirs": list(self._data["library"]["media_dirs"]),
                },
                "dlna": dict(self._data["dlna"]),
                "scraper": dict(self._data["scraper"]),
                "transcode": dict(self._data["transcode"]),
            }

    @property
    def is_initialized(self) -> bool:
        with self._lock:
            return bool(self._data["server"]["initialized"])

    @property
    def auth_enabled(self) -> bool:
        with self._lock:
            return bool(self._data["server"]["access_password"])

    def complete_setup(
        self,
        username: str,
        password: str,
        media_dirs: list[str] | None = None,
        allow_lan: bool = True,
    ) -> dict:
        with self._lock:
            self._data["server"]["initialized"] = True
            self._data["server"]["username"] = username.strip() or "admin"
            self._data["server"]["access_password"] = password
            self._data["server"]["host"] = "0.0.0.0" if allow_lan else "127.0.0.1"
            if media_dirs:
                parsed = _parse_dirs(";".join(media_dirs))
                if parsed:
                    self._data["library"]["media_dirs"] = parsed
            self._write_locked()
            return self.snapshot()

    def get_subtitle_sources(self) -> list[str]:
        raw = self.snapshot()["scraper"]["subtitle_sources"]
        return [s.strip().lower() for s in raw.split(",") if s.strip()]

    def check_credentials(self, username: str, password: str) -> bool:
        with self._lock:
            s = self._data["server"]
            if not s["access_password"]:
                return True
            u_ok = hmac.compare_digest(username.strip(), s["username"])
            p_ok = hmac.compare_digest(password, s["access_password"])
            return u_ok and p_ok

    def get_extensions(self) -> set[str]:
        raw = self.snapshot()["library"]["video_extensions"]
        exts = set()
        for part in raw.replace(";", ",").split(","):
            e = part.strip().lower()
            if e and not e.startswith("."):
                e = "." + e
            if e:
                exts.add(e)
        return exts

    def get_providers(self) -> list[str]:
        raw = self.snapshot()["scraper"]["preferred_providers"]
        return [p.strip() for p in raw.split(",") if p.strip()]

    def update(self, section_updates: dict) -> dict:
        with self._lock:
            for sec, vals in section_updates.items():
                if sec not in self._data or not isinstance(vals, dict):
                    continue
                if sec == "library" and "media_dirs" in vals:
                    raw = vals["media_dirs"]
                    if isinstance(raw, list):
                        vals = {**vals, "media_dirs": _parse_dirs(";".join(str(x) for x in raw))}
                    else:
                        vals = {**vals, "media_dirs": _parse_dirs(str(raw))}
                self._data[sec].update(vals)
            self._write_locked()
            return self.snapshot()

    def public_dict(self) -> dict:
        snap = self.snapshot()
        return {
            **snap,
            "config_path": str(self.config_path),
            "effective_proxy": resolve_proxy(snap["scraper"]["proxy"]),
        }
