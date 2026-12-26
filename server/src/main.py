# -*- coding: utf-8 -*-
"""Entry point for MyMediaHub (portable single-file Jellyfin-like JAV server)."""

from __future__ import annotations

import atexit
import hashlib
import os
import shutil
import signal
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from config_manager import APP_NAME, APP_VERSION, ConfigManager
from database import LibraryDB
from dlna import SsdpBroadcaster, get_lan_ipv4_list, make_udn
from scanner import LibraryScanner
from scraper import ScraperManager
from server import AppContext, create_server
from transcoder import TranscodeManager


def _resolve_paths() -> tuple[Path, Path]:
    if getattr(sys, "frozen", False):
        app_dir = Path(sys.executable).resolve().parent
        res_dir = Path(getattr(sys, "_MEIPASS", app_dir))
    else:
        app_dir = Path(__file__).resolve().parent.parent
        res_dir = app_dir
    return app_dir, res_dir


def _prepare_persistent_bin(res_bin_dir: Path, data_dir: Path) -> Path:
    target = data_dir / "bin"
    target.mkdir(parents=True, exist_ok=True)
    src = res_bin_dir / "metatube-server.exe"
    dst = target / "metatube-server.exe"
    if not src.exists():
        return res_bin_dir
    need_copy = True
    if dst.exists() and dst.stat().st_size == src.stat().st_size:
        try:
            need_copy = hashlib.sha256(src.read_bytes()).hexdigest() != hashlib.sha256(dst.read_bytes()).hexdigest()
        except OSError:
            need_copy = False
    if need_copy:
        try:
            shutil.copy2(src, dst)
        except OSError:
            if not dst.exists():
                return res_bin_dir
    return target


def _setup_console() -> None:
    if os.name == "nt":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleTitleW(f"{APP_NAME} v{APP_VERSION}")
        except Exception:
            pass


def _already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=0.8) as resp:
            return '"MyMedia"' in resp.read().decode("utf-8", errors="replace")
    except Exception:
        return False


def main() -> int:
    _setup_console()
    app_dir, res_dir = _resolve_paths()

    print("=" * 60)
    print(f"  {APP_NAME} v{APP_VERSION}")
    print("=" * 60)

    config = ConfigManager(app_dir)
    snap = config.snapshot()
    srv_cfg = snap["server"]
    host = srv_cfg["host"]
    port = int(srv_cfg["port"])

    if _already_running(port):
        url = f"http://127.0.0.1:{port}/"
        print(f"  检测到程序已在运行：{url}")
        if srv_cfg["open_browser"] and os.environ.get("MM_NO_BROWSER") != "1":
            webbrowser.open(url)
        return 0

    data_dir = app_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    bin_dir = _prepare_persistent_bin(res_dir / "bin", data_dir)
    web_dir = res_dir / "web"

    db = LibraryDB(data_dir / "library.db")
    scraper = ScraperManager(bin_dir=bin_dir, data_dir=data_dir, config=config, db=db)
    scanner = LibraryScanner(config=config, db=db, scraper=scraper)
    transcoder = TranscodeManager(app_dir=app_dir, data_dir=data_dir, config=config, db=db)

    udn = make_udn(app_dir)
    ssdp = SsdpBroadcaster(udn=udn, http_port=port)
    dlna_active = False

    shutdown_event = threading.Event()
    server_ref: list = []

    def shutdown() -> None:
        if shutdown_event.is_set():
            return
        shutdown_event.set()
        print("\n正在安全停止服务...")
        scanner.stop()
        transcoder.stop()
        if dlna_active:
            ssdp.stop()
        scraper.stop()
        if server_ref:
            try:
                server_ref[0].shutdown()
            except Exception:
                pass
        db.close()
        print("已安全退出。")

    ctx = AppContext(
        config=config,
        db=db,
        scraper=scraper,
        scanner=scanner,
        web_dir=web_dir,
        udn=udn,
        dlna_active=False,
        on_shutdown=shutdown,
        transcoder=transcoder,
    )

    try:
        httpd = create_server(host, port, ctx)
    except OSError as exc:
        print(f"  错误：无法监听 {host}:{port}（{exc}）")
        print(f"  请修改 {config.config_path} 中的 port 后重试。")
        if os.name == "nt":
            input("按回车键退出...")
        return 1
    server_ref.append(httpd)

    # Start builtin scraper daemon (MetaTube)
    sc_mode = snap["scraper"]["mode"]
    if sc_mode == "builtin":
        print("  正在启动内置刮削引擎 (MetaTube)...")
        ok_mt = scraper.start()
        print("    内置刮削引擎已就绪" if ok_mt else f"    刮削引擎警告：{scraper.last_error}")
    else:
        print(f"  刮削模式：{sc_mode}")

    # Start DLNA/UPnP SSDP broadcaster
    if snap["dlna"]["enabled"]:
        dlna_active = ssdp.start()
        ctx.dlna_active = dlna_active
        print("  DLNA / UPnP 媒体服务器已启动（Kodi 可自动发现）" if dlna_active else "  DLNA 警告：UDP 1900 端口已被占用，仅保留 HTTP/M3U 播放入口")

    # Start background scanner & auto-scraper & transcode session reaper
    transcoder.start()
    scanner.start()
    tc_st = transcoder.get_status()
    if tc_st["ffmpeg_available"]:
        print(f"  FFmpeg 转码已就绪：{tc_st['encoder_label']}")
    else:
        print(f"  FFmpeg 提示：{tc_st['error'] or '未启用'}")

    atexit.register(shutdown)

    def _sig(_s, _f) -> None:
        threading.Thread(target=shutdown, daemon=True).start()

    for s in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(s, _sig)
        except Exception:
            pass

    if os.name == "nt":
        try:
            import ctypes

            @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)
            def _ctrl(ctrl_type):
                if ctrl_type in (2, 6):
                    shutdown()
                    return True
                return False

            ctypes.windll.kernel32.SetConsoleCtrlHandler(_ctrl, True)
            main._ctrl = _ctrl  # type: ignore[attr-defined]
        except Exception:
            pass

    local_url = f"http://127.0.0.1:{port}/"
    print("")
    print(f"  配置文件：{config.config_path}")
    print(f"  媒体目录：{'; '.join(snap['library']['media_dirs'])}")
    print(f"  本机访问：{local_url}")
    if host == "0.0.0.0":
        for ip in get_lan_ipv4_list():
            print(f"  局域网访问：http://{ip}:{port}/")
    print(f"  Kodi M3U 列表：{local_url}kodi/playlist.m3u")
    if not config.is_initialized:
        print("  首次运行：请在浏览器中设置用户名、密码和默认媒体目录。")
    print("  关闭此窗口或按 Ctrl+C 退出服务。")
    print("=" * 60)

    if srv_cfg["open_browser"] and os.environ.get("MM_NO_BROWSER") != "1":
        def _open() -> None:
            time.sleep(0.5)
            try:
                webbrowser.open(local_url)
            except Exception:
                pass
        threading.Thread(target=_open, daemon=True).start()

    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        shutdown()
        try:
            httpd.server_close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
