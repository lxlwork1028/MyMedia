# -*- coding: utf-8 -*-
"""Backup & manual import for scraped /info metadata, posters, subtitles, and actor avatars."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import time
import zipfile
from pathlib import Path

from code_parser import extract_code, normalize_code, safe_file_name
from config_manager import APP_VERSION, ConfigManager
from database import LibraryDB
from scraper import find_local_actor_avatar, read_local_info, write_local_info
from subtitle_scraper import find_existing_subtitle

ALLOWED_INFO_EXTS = {".json", ".nfo", ".jpg", ".jpeg", ".png", ".webp", ".srt", ".vtt"}


def _safe_rel_parts(name: str) -> list[str] | None:
    """Validate ZIP member path against traversal / absolute paths."""
    raw = (name or "").replace("\\", "/").strip()
    if not raw or raw.startswith("/") or ":" in raw:
        return None
    parts = [p for p in raw.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        return None
    return parts


def _match_movie_for_key(db: LibraryDB, key_hint: str) -> dict | None:
    items, _ = db.list_movies(limit=10_000)
    norm_hint = normalize_code(key_hint)
    low_hint = key_hint.strip().lower()
    for m in items:
        if m["info_key"].lower() == low_hint:
            return m
    if norm_hint:
        for m in items:
            if m["code"] and normalize_code(m["code"]) == norm_hint:
                return m
    for m in items:
        stem = Path(m["file_name"]).stem.lower()
        if stem == low_hint or low_hint.startswith(stem):
            return m
    return None


def _strip_info_suffix(filename: str) -> str:
    stem = Path(filename).stem
    for sfx in ("-poster", "-fanart", "-thumb", "-cover", ".zh", ".chs", ".cht"):
        if stem.lower().endswith(sfx):
            stem = stem[: -len(sfx)]
    return stem


def export_backup_zip(config: ConfigManager, db: LibraryDB, include_config: bool = False) -> tuple[bytes, str]:
    """Create an in-memory ZIP containing all /info contents across all media dirs."""
    snap = config.snapshot()
    info_subdir = snap["library"]["info_subdir"]
    media_dirs = snap["library"]["media_dirs"]

    buf = io.BytesIO()
    exported_files = 0
    manifest_dirs: list[dict] = []

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for idx, raw_dir in enumerate(media_dirs):
            info_dir = Path(raw_dir) / info_subdir
            if not info_dir.is_dir():
                continue
            dir_entry = {"index": idx, "media_dir": raw_dir, "files": 0}
            for root, _, filenames in os.walk(info_dir):
                for fname in filenames:
                    fpath = Path(root) / fname
                    if fpath.suffix.lower() not in ALLOWED_INFO_EXTS:
                        continue
                    rel = fpath.relative_to(info_dir).as_posix()
                    arc_name = f"info/{rel}" if idx == 0 else f"dirs/{idx}/info/{rel}"
                    zf.write(fpath, arcname=arc_name)
                    exported_files += 1
                    dir_entry["files"] += 1
            manifest_dirs.append(dir_entry)

        if include_config and config.config_path.is_file():
            zf.write(config.config_path, arcname="config.ini")

        stats = db.list_facets()["stats"]
        manifest = {
            "app": "MyMedia",
            "version": APP_VERSION,
            "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "info_subdir": info_subdir,
            "file_count": exported_files,
            "movie_stats": stats,
            "media_dirs": manifest_dirs,
            "actor_aliases": db.list_aliases(),
        }
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))

    ts = time.strftime("%Y%m%d_%H%M%S")
    return buf.getvalue(), f"MyMedia_info_backup_{ts}.zip"


def _sync_info_into_db(config: ConfigManager, db: LibraryDB) -> tuple[int, int]:
    """Scan all movies and re-import metadata/poster/fanart/subtitle from /info/."""
    info_subdir = config.snapshot()["library"]["info_subdir"]
    movies, _ = db.list_movies(limit=10_000)
    imported_meta = 0
    imported_subs = 0
    for mv in movies:
        info_dir = Path(mv["media_dir"]) / info_subdir
        if not info_dir.is_dir():
            continue
        meta, poster, fanart, avatars = read_local_info(info_dir, mv["info_key"])
        if meta:
            db.apply_metadata(mv["id"], meta, poster, fanart, avatars, scraped=True)
            imported_meta += 1
        elif poster and not mv["has_poster"]:
            db.set_poster_path(mv["id"], poster)
        sub = find_existing_subtitle(mv, info_subdir)
        if sub and (sub != mv.get("subtitle_path") or not mv.get("has_subtitle")):
            db.set_subtitle(mv["id"], sub, source="local", status="ok")
            imported_subs += 1
    return imported_meta, imported_subs


def import_backup_zip(raw_zip: bytes, config: ConfigManager, db: LibraryDB) -> dict:
    """Safely extract backup ZIP (or any scraped info ZIP) into /info directories and re-import."""
    snap = config.snapshot()
    info_subdir = snap["library"]["info_subdir"]
    media_dirs = snap["library"]["media_dirs"]
    if not media_dirs:
        return {"ok": False, "error": "没有配置媒体目录"}
    default_info_dir = Path(media_dirs[0]) / info_subdir
    default_info_dir.mkdir(parents=True, exist_ok=True)

    restored = 0
    skipped = 0
    manifest_dir_map: dict[str, Path] = {}
    aliases_to_restore: list[dict] = []

    try:
        with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
            if "manifest.json" in zf.namelist():
                try:
                    man = json.loads(zf.read("manifest.json").decode("utf-8-sig"))
                    for entry in man.get("media_dirs") or []:
                        idx = str(entry.get("index"))
                        mdir = str(entry.get("media_dir") or "")
                        if mdir and Path(mdir).is_dir():
                            manifest_dir_map[idx] = Path(mdir) / info_subdir
                    if isinstance(man.get("actor_aliases"), list):
                        aliases_to_restore = man["actor_aliases"]
                except Exception:
                    pass

            for zi in zf.infolist():
                if zi.is_dir():
                    continue
                # Safety limit per extracted file (25 MB)
                if zi.file_size > 25 * 1024 * 1024:
                    skipped += 1
                    continue
                parts = _safe_rel_parts(zi.filename)
                if not parts:
                    skipped += 1
                    continue
                if parts == ["manifest.json"] or parts == ["config.ini"]:
                    continue

                ext = Path(parts[-1]).suffix.lower()
                if ext not in ALLOWED_INFO_EXTS:
                    skipped += 1
                    continue

                # Determine target /info dir and relative path
                target_info_dir = default_info_dir
                rel_parts = parts
                if parts[0].lower() == "info" and len(parts) >= 2:
                    rel_parts = parts[1:]
                elif parts[0].lower() == "dirs" and len(parts) >= 4 and parts[2].lower() == "info":
                    target_info_dir = manifest_dir_map.get(parts[1], default_info_dir)
                    rel_parts = parts[3:]
                elif parts[0].lower() == "actors" and len(parts) >= 2:
                    rel_parts = parts

                # Smart route flat movie files to matching movie's media_dir/info/
                if len(rel_parts) == 1:
                    key_hint = _strip_info_suffix(rel_parts[0])
                    matched = _match_movie_for_key(db, key_hint)
                    if matched:
                        target_info_dir = Path(matched["media_dir"]) / info_subdir

                dest = (target_info_dir / Path(*rel_parts)).resolve()
                try:
                    dest.relative_to(target_info_dir.resolve())
                except ValueError:
                    skipped += 1
                    continue

                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(zf.read(zi))
                restored += 1
    except zipfile.BadZipFile:
        return {"ok": False, "error": "无效的 ZIP 备份文件"}
    except Exception as exc:
        return {"ok": False, "error": f"导入失败：{exc}"}

    if aliases_to_restore:
        db.set_aliases_bulk(aliases_to_restore)
    imp_meta, imp_subs = _sync_info_into_db(config, db)
    return {
        "ok": True,
        "restored_files": restored,
        "skipped_files": skipped,
        "imported_movies": imp_meta,
        "imported_subtitles": imp_subs,
        "restored_aliases": len(aliases_to_restore),
    }


def import_from_local_folder(folder_str: str, config: ConfigManager, db: LibraryDB) -> dict:
    """Bulk-import .nfo/.json/posters/fanart/subtitles/actors from any local folder into /info/."""
    raw = (folder_str or "").strip().strip('"').strip("'")
    src = Path(raw)
    if not raw or not src.is_absolute() or not src.is_dir():
        return {"ok": False, "error": "请输入有效的本地文件夹完整路径"}

    info_subdir = config.snapshot()["library"]["info_subdir"]
    media_dirs = config.snapshot()["library"]["media_dirs"]
    if not media_dirs:
        return {"ok": False, "error": "没有配置媒体目录"}
    default_info_dir = Path(media_dirs[0]) / info_subdir
    default_info_dir.mkdir(parents=True, exist_ok=True)

    copied = 0
    for root, _, filenames in os.walk(src):
        root_p = Path(root)
        is_actors = root_p.name.lower() == "actors"
        for fname in filenames:
            fpath = root_p / fname
            ext = fpath.suffix.lower()
            if ext not in ALLOWED_INFO_EXTS:
                continue
            try:
                if fpath.stat().st_size > 25 * 1024 * 1024:
                    continue
            except OSError:
                continue

            if is_actors:
                dest = default_info_dir / "actors" / fname
            else:
                key_hint = _strip_info_suffix(fname)
                matched = _match_movie_for_key(db, key_hint)
                target_info = (Path(matched["media_dir"]) / info_subdir) if matched else default_info_dir
                # Normalize filename to movie's info_key when matched cleanly
                if matched:
                    if ext in (".json", ".nfo", ".srt", ".vtt"):
                        dest_name = f"{matched['info_key']}{ext}"
                    elif "fanart" in fpath.stem.lower() or "backdrop" in fpath.stem.lower():
                        dest_name = f"{matched['info_key']}-fanart{ext}"
                    else:
                        dest_name = f"{matched['info_key']}-poster{ext}"
                    dest = target_info / dest_name
                else:
                    dest = target_info / fname

            if fpath.resolve() == dest.resolve():
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fpath, dest)
            copied += 1

    imp_meta, imp_subs = _sync_info_into_db(config, db)
    return {
        "ok": True,
        "copied_files": copied,
        "imported_movies": imp_meta,
        "imported_subtitles": imp_subs,
    }


def import_single_info_content(movie_id: int, filename: str, content: bytes, config: ConfigManager, db: LibraryDB) -> tuple[bool, str]:
    """Import a single .nfo or .json file directly for one movie into /info/."""
    mv = db.get_movie(movie_id)
    if not mv:
        return False, "影片不存在"
    ext = Path(filename or "").suffix.lower()
    if ext not in (".nfo", ".json"):
        return False, "仅支持 .nfo 或 .json 文件"

    info_subdir = config.snapshot()["library"]["info_subdir"]
    info_dir = Path(mv["media_dir"]) / info_subdir
    info_dir.mkdir(parents=True, exist_ok=True)
    key = mv["info_key"] or safe_file_name(Path(mv["file_name"]).stem)
    out = info_dir / f"{key}{ext}"
    out.write_bytes(content)

    meta, poster, fanart, avatars = read_local_info(info_dir, key)
    if not meta:
        return False, "无法解析该 NFO/JSON 内容，请检查文件格式"
    # Keep paired JSON + NFO synced
    write_local_info(info_dir, key, meta, poster_path=poster or mv["poster_path"], fanart_path=fanart or mv["fanart_path"])
    for a in meta.get("actors") or []:
        av = find_local_actor_avatar(info_dir, str(a))
        if av:
            avatars[str(a)] = av
    db.apply_metadata(movie_id, meta, poster, fanart, avatars, scraped=True)
    return True, f"已导入 {ext.upper()} 并同步到 /info 目录"


def import_single_subtitle_content(movie_id: int, filename: str, content: bytes, config: ConfigManager, db: LibraryDB) -> tuple[bool, str]:
    """Import a single .srt or .vtt subtitle file directly for one movie into /info/."""
    mv = db.get_movie(movie_id)
    if not mv:
        return False, "影片不存在"
    ext = Path(filename or "").suffix.lower()
    if ext not in (".srt", ".vtt"):
        return False, "仅支持 .srt 或 .vtt 字幕文件"

    info_subdir = config.snapshot()["library"]["info_subdir"]
    info_dir = Path(mv["media_dir"]) / info_subdir
    info_dir.mkdir(parents=True, exist_ok=True)
    key = mv["info_key"] or safe_file_name(Path(mv["file_name"]).stem)
    out = info_dir / f"{key}{ext}"
    out.write_bytes(content)
    db.set_subtitle(movie_id, str(out), source="manual", status="ok")
    return True, f"字幕已保存到 {out.name}"
