# -*- coding: utf-8 -*-
"""Thread-safe SQLite media library database."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS movies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_dir TEXT NOT NULL,
    file_path TEXT NOT NULL UNIQUE,
    file_name TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    file_mtime REAL NOT NULL DEFAULT 0,
    code TEXT NOT NULL DEFAULT '',
    info_key TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    original_title TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    director TEXT NOT NULL DEFAULT '',
    maker TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',
    series TEXT NOT NULL DEFAULT '',
    release_date TEXT NOT NULL DEFAULT '',
    year INTEGER NOT NULL DEFAULT 0,
    runtime INTEGER NOT NULL DEFAULT 0,
    score REAL NOT NULL DEFAULT 0,
    provider TEXT NOT NULL DEFAULT '',
    provider_id TEXT NOT NULL DEFAULT '',
    homepage TEXT NOT NULL DEFAULT '',
    poster_path TEXT NOT NULL DEFAULT '',
    fanart_path TEXT NOT NULL DEFAULT '',
    subtitle_path TEXT NOT NULL DEFAULT '',
    subtitle_source TEXT NOT NULL DEFAULT '',
    subtitle_status TEXT NOT NULL DEFAULT '',
    preview_images TEXT NOT NULL DEFAULT '[]',
    has_sub INTEGER NOT NULL DEFAULT 0,
    is_uncensored INTEGER NOT NULL DEFAULT 0,
    is_favorite INTEGER NOT NULL DEFAULT 0,
    quality TEXT NOT NULL DEFAULT '',
    scraped INTEGER NOT NULL DEFAULT 0,
    scrape_status TEXT NOT NULL DEFAULT 'pending',
    scrape_error TEXT NOT NULL DEFAULT '',
    last_scrape_at REAL NOT NULL DEFAULT 0,
    play_count INTEGER NOT NULL DEFAULT 0,
    last_position REAL NOT NULL DEFAULT 0,
    duration_sec REAL NOT NULL DEFAULT 0,
    last_played_at REAL NOT NULL DEFAULT 0,
    added_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_movies_code ON movies(code);
CREATE INDEX IF NOT EXISTS idx_movies_maker ON movies(maker);
CREATE INDEX IF NOT EXISTS idx_movies_series ON movies(series);
CREATE INDEX IF NOT EXISTS idx_movies_scraped ON movies(scraped);
CREATE INDEX IF NOT EXISTS idx_movies_added ON movies(added_at DESC);

CREATE TABLE IF NOT EXISTS actors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    avatar_path TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS movie_actors (
    movie_id INTEGER NOT NULL,
    actor_id INTEGER NOT NULL,
    PRIMARY KEY (movie_id, actor_id),
    FOREIGN KEY (movie_id) REFERENCES movies(id) ON DELETE CASCADE,
    FOREIGN KEY (actor_id) REFERENCES actors(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_ma_actor ON movie_actors(actor_id);

CREATE TABLE IF NOT EXISTS movie_genres (
    movie_id INTEGER NOT NULL,
    genre TEXT NOT NULL,
    PRIMARY KEY (movie_id, genre),
    FOREIGN KEY (movie_id) REFERENCES movies(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_mg_genre ON movie_genres(genre);

CREATE TABLE IF NOT EXISTS actor_aliases (
    alias TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL
);
"""


_JP_SPACE_RE = re.compile(r"([\u3040-\u30ff\u4e00-\u9fff])\s+([\u3040-\u30ff\u4e00-\u9fff])")
_PAREN_ALIAS_RE = re.compile(r"^(.*?)[（(]([^）)]+)[）)]\s*$")


def normalize_actor_name(raw: str) -> tuple[str, str]:
    """Return (canonical_clean_name, extracted_paren_alias_or_empty)."""
    s = (raw or "").replace("\u3000", " ").strip()
    s = re.sub(r"\s+", " ", s)
    alias = ""
    m = _PAREN_ALIAS_RE.match(s)
    if m and m.group(1).strip():
        s = m.group(1).strip()
        alias = m.group(2).strip()
    # Collapse spaces between Japanese/Chinese characters: "岬 ななみ" -> "岬ななみ"
    prev = None
    while prev != s:
        prev = s
        s = _JP_SPACE_RE.sub(r"\1\2", s)
    return s.strip(), alias


def _norm_key(p: str) -> str:
    return str(Path(p).resolve())


class LibraryDB:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON;")
        self._conn.execute("PRAGMA journal_mode = WAL;")
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.commit()
        self._update_id = 1

    def _migrate(self) -> None:
        cols = {
            r["name"]
            for r in self._conn.execute("PRAGMA table_info(movies)").fetchall()
        }
        additions = [
            ("subtitle_path", "TEXT NOT NULL DEFAULT ''"),
            ("subtitle_source", "TEXT NOT NULL DEFAULT ''"),
            ("subtitle_status", "TEXT NOT NULL DEFAULT ''"),
            ("is_favorite", "INTEGER NOT NULL DEFAULT 0"),
        ]
        for name, ddl in additions:
            if name not in cols:
                self._conn.execute(f"ALTER TABLE movies ADD COLUMN {name} {ddl}")

    @property
    def system_update_id(self) -> int:
        with self._lock:
            return self._update_id

    def _bump_update_id(self) -> None:
        self._update_id += 1

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def upsert_scanned_file(
        self,
        media_dir: str,
        file_path: str,
        file_name: str,
        file_size: int,
        file_mtime: float,
        code: str,
        info_key: str,
        has_sub: bool,
        is_uncensored: bool,
        quality: str,
    ) -> tuple[int, bool]:
        """Insert or update file stat info. Returns (movie_id, is_new)."""
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT id, file_size, file_mtime, code, info_key FROM movies WHERE file_path = ?",
                (file_path,),
            ).fetchone()
            if row is None:
                cur = self._conn.execute(
                    """
                    INSERT INTO movies (
                        media_dir, file_path, file_name, file_size, file_mtime,
                        code, info_key, title, has_sub, is_uncensored, quality,
                        scraped, scrape_status, added_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'pending', ?, ?)
                    """,
                    (
                        media_dir,
                        file_path,
                        file_name,
                        file_size,
                        file_mtime,
                        code,
                        info_key,
                        Path(file_name).stem,
                        1 if has_sub else 0,
                        1 if is_uncensored else 0,
                        quality,
                        now,
                        now,
                    ),
                )
                self._conn.commit()
                self._bump_update_id()
                return int(cur.lastrowid), True

            mid = int(row["id"])
            if (
                row["file_size"] != file_size
                or abs(float(row["file_mtime"]) - file_mtime) > 1.0
                or row["code"] != code
                or row["info_key"] != info_key
            ):
                self._conn.execute(
                    """
                    UPDATE movies
                    SET media_dir=?, file_name=?, file_size=?, file_mtime=?,
                        code=?, info_key=?, has_sub=?, is_uncensored=?, quality=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        media_dir,
                        file_name,
                        file_size,
                        file_mtime,
                        code,
                        info_key,
                        1 if has_sub else 0,
                        1 if is_uncensored else 0,
                        quality,
                        now,
                        mid,
                    ),
                )
                self._conn.commit()
                self._bump_update_id()
            return mid, False

    def prune_missing(self, valid_paths: set[str], active_media_dirs: set[str]) -> int:
        """Delete DB records whose files no longer exist or whose media_dir was removed."""
        removed = 0
        with self._lock:
            rows = self._conn.execute("SELECT id, media_dir, file_path FROM movies").fetchall()
            to_del = []
            norm_dirs = {d.lower() for d in active_media_dirs}
            for r in rows:
                if r["media_dir"].lower() not in norm_dirs or r["file_path"] not in valid_paths:
                    to_del.append((int(r["id"]),))
            if to_del:
                self._conn.executemany("DELETE FROM movies WHERE id = ?", to_del)
                # Remove orphan actors with no remaining movies
                self._conn.execute(
                    "DELETE FROM actors WHERE id NOT IN (SELECT DISTINCT actor_id FROM movie_actors)"
                )
                self._conn.commit()
                self._bump_update_id()
                removed = len(to_del)
        return removed

    def apply_metadata(
        self,
        movie_id: int,
        meta: dict,
        poster_path: str = "",
        fanart_path: str = "",
        actor_avatars: dict[str, str] | None = None,
        scraped: bool = True,
    ) -> None:
        now = time.time()
        actors = [str(a).strip() for a in (meta.get("actors") or []) if str(a).strip()]
        genres = [str(g).strip() for g in (meta.get("genres") or []) if str(g).strip()]
        release_date = str(meta.get("release_date") or "").strip()[:10]
        year = 0
        if release_date[:4].isdigit():
            year = int(release_date[:4])
        elif str(meta.get("year") or "").isdigit():
            year = int(meta["year"])

        previews = meta.get("preview_images") or []
        if not isinstance(previews, list):
            previews = []

        with self._lock:
            cur_row = self._conn.execute(
                "SELECT poster_path, fanart_path, title, code FROM movies WHERE id = ?",
                (movie_id,),
            ).fetchone()
            if not cur_row:
                return
            final_poster = poster_path if poster_path else str(cur_row["poster_path"] or "")
            final_fanart = fanart_path if fanart_path else str(cur_row["fanart_path"] or "")
            final_title = str(meta.get("title") or "").strip() or str(cur_row["title"] or "")
            final_code = str(meta.get("code") or meta.get("number") or "").strip() or str(cur_row["code"] or "")

            self._conn.execute(
                """
                UPDATE movies
                SET code=?, title=?, original_title=?, summary=?, director=?,
                    maker=?, label=?, series=?, release_date=?, year=?, runtime=?,
                    score=?, provider=?, provider_id=?, homepage=?,
                    poster_path=?, fanart_path=?, preview_images=?,
                    scraped=?, scrape_status=?, scrape_error='',
                    last_scrape_at=?, updated_at=?
                WHERE id=?
                """,
                (
                    final_code,
                    final_title,
                    str(meta.get("original_title") or final_title),
                    str(meta.get("summary") or "").strip(),
                    str(meta.get("director") or "").strip(),
                    str(meta.get("maker") or "").strip(),
                    str(meta.get("label") or "").strip(),
                    str(meta.get("series") or "").strip(),
                    release_date,
                    year,
                    int(meta.get("runtime") or 0),
                    float(meta.get("score") or 0.0),
                    str(meta.get("provider") or "").strip(),
                    str(meta.get("provider_id") or "").strip(),
                    str(meta.get("homepage") or "").strip(),
                    final_poster,
                    final_fanart,
                    json.dumps(previews[:20], ensure_ascii=False),
                    1 if scraped else 0,
                    "ok" if scraped else "manual",
                    now,
                    now,
                    movie_id,
                ),
            )

            # Update actors (with normalization & alias resolution so same person never splits!)
            self._conn.execute("DELETE FROM movie_actors WHERE movie_id = ?", (movie_id,))
            resolved_actors: list[str] = []
            for raw_name in actors:
                clean_name, paren_alias = normalize_actor_name(raw_name)
                if not clean_name:
                    continue
                # Resolve alias chains (check both raw and cleaned and paren alias)
                canon = self._resolve_alias_locked(clean_name)
                if canon == clean_name and paren_alias:
                    cand = self._resolve_alias_locked(paren_alias)
                    if cand != paren_alias:
                        canon = cand
                if canon not in resolved_actors:
                    resolved_actors.append(canon)
                # Map avatar if stored under raw or clean name
                if actor_avatars and raw_name in actor_avatars and canon not in actor_avatars:
                    actor_avatars[canon] = actor_avatars[raw_name]

            for name in resolved_actors:
                av = (actor_avatars or {}).get(name, "")
                arow = self._conn.execute("SELECT id, avatar_path FROM actors WHERE name = ?", (name,)).fetchone()
                if arow is None:
                    cur = self._conn.execute(
                        "INSERT INTO actors (name, avatar_path, updated_at) VALUES (?, ?, ?)",
                        (name, av, now),
                    )
                    aid = int(cur.lastrowid)
                else:
                    aid = int(arow["id"])
                    if av and av != arow["avatar_path"]:
                        self._conn.execute(
                            "UPDATE actors SET avatar_path = ?, updated_at = ? WHERE id = ?",
                            (av, now, aid),
                        )
                self._conn.execute(
                    "INSERT OR IGNORE INTO movie_actors (movie_id, actor_id) VALUES (?, ?)",
                    (movie_id, aid),
                )

            # Clean orphan actors
            self._conn.execute(
                "DELETE FROM actors WHERE id NOT IN (SELECT DISTINCT actor_id FROM movie_actors)"
            )

            # Update genres
            self._conn.execute("DELETE FROM movie_genres WHERE movie_id = ?", (movie_id,))
            for g in dict.fromkeys(genres):
                self._conn.execute(
                    "INSERT OR IGNORE INTO movie_genres (movie_id, genre) VALUES (?, ?)",
                    (movie_id, g),
                )

            self._conn.commit()
            self._bump_update_id()

    def set_scrape_error(self, movie_id: int, status: str, error: str) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE movies SET scrape_status=?, scrape_error=?, last_scrape_at=?, updated_at=? WHERE id=?",
                (status, error[:300], now, now, movie_id),
            )
            self._conn.commit()

    def set_poster_path(self, movie_id: int, poster_path: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE movies SET poster_path=?, updated_at=? WHERE id=?",
                (poster_path, time.time(), movie_id),
            )
            self._conn.commit()
            self._bump_update_id()

    def set_subtitle(self, movie_id: int, subtitle_path: str, source: str = "", status: str = "ok") -> None:
        has_sub = 1 if (subtitle_path and Path(subtitle_path).is_file()) else 0
        with self._lock:
            if has_sub:
                self._conn.execute(
                    "UPDATE movies SET subtitle_path=?, subtitle_source=?, subtitle_status=?, has_sub=1, updated_at=? WHERE id=?",
                    (subtitle_path, source, status, time.time(), movie_id),
                )
            else:
                self._conn.execute(
                    "UPDATE movies SET subtitle_status=?, subtitle_source=?, updated_at=? WHERE id=?",
                    (status, source, time.time(), movie_id),
                )
            self._conn.commit()
            self._bump_update_id()

    def clear_subtitle(self, movie_id: int, status: str = "not_found", clear_has_sub: bool = True) -> None:
        with self._lock:
            if clear_has_sub:
                self._conn.execute(
                    "UPDATE movies SET subtitle_path='', subtitle_source='', subtitle_status=?, has_sub=0, updated_at=? WHERE id=?",
                    (status, time.time(), movie_id),
                )
            else:
                self._conn.execute(
                    "UPDATE movies SET subtitle_path='', subtitle_source='', subtitle_status=?, updated_at=? WHERE id=?",
                    (status, time.time(), movie_id),
                )
            self._conn.commit()
            self._bump_update_id()

    def get_missing_subtitle_ids(self, include_failed: bool = False) -> list[int]:
        from subtitle_scraper import is_valid_chinese_subtitle_file

        with self._lock:
            if include_failed:
                rows = self._conn.execute(
                    "SELECT id, subtitle_path, subtitle_source FROM movies ORDER BY added_at DESC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id, subtitle_path, subtitle_source FROM movies WHERE subtitle_status != 'not_found' ORDER BY added_at DESC"
                ).fetchall()
            out: list[int] = []
            for r in rows:
                sp = str(r["subtitle_path"] or "")
                src = str(r["subtitle_source"] or "").lower()
                if not sp or not Path(sp).is_file():
                    out.append(int(r["id"]))
                elif src != "manual" and not is_valid_chinese_subtitle_file(Path(sp)):
                    out.append(int(r["id"]))
            return out

    def _resolve_alias_locked(self, name: str) -> str:
        cur = name
        seen: set[str] = set()
        while cur not in seen:
            seen.add(cur)
            row = self._conn.execute(
                "SELECT canonical_name FROM actor_aliases WHERE alias = ?",
                (cur,),
            ).fetchone()
            if not row or not row["canonical_name"]:
                break
            cur = str(row["canonical_name"])
        return cur

    def merge_actors(self, source_ids: list[int], target_name: str, remember_aliases: bool = True) -> dict:
        """Merge multiple actor records into one canonical target_name and optionally save aliases."""
        clean_target, _ = normalize_actor_name(target_name)
        if not clean_target:
            return {"ok": False, "error": "目标演员名称不能为空"}
        ids = list(dict.fromkeys(int(x) for x in source_ids if int(x) > 0))
        if len(ids) < 1:
            return {"ok": False, "error": "请至少选择一位演员"}

        now = time.time()
        with self._lock:
            placeholders = ",".join("?" for _ in ids)
            rows = self._conn.execute(
                f"SELECT id, name, avatar_path FROM actors WHERE id IN ({placeholders})",
                ids,
            ).fetchall()
            if not rows:
                return {"ok": False, "error": "未找到所选演员"}

            # Find or create target actor
            t_row = self._conn.execute("SELECT id, name, avatar_path FROM actors WHERE name = ?", (clean_target,)).fetchone()
            best_avatar = str(t_row["avatar_path"] or "") if t_row else ""
            if not best_avatar or not Path(best_avatar).is_file():
                for r in rows:
                    ap = str(r["avatar_path"] or "")
                    if ap and Path(ap).is_file():
                        best_avatar = ap
                        break

            if t_row is None:
                cur = self._conn.execute(
                    "INSERT INTO actors (name, avatar_path, updated_at) VALUES (?, ?, ?)",
                    (clean_target, best_avatar, now),
                )
                target_id = int(cur.lastrowid)
            else:
                target_id = int(t_row["id"])
                if best_avatar and best_avatar != str(t_row["avatar_path"] or ""):
                    self._conn.execute(
                        "UPDATE actors SET avatar_path = ?, updated_at = ? WHERE id = ?",
                        (best_avatar, now, target_id),
                    )

            affected_movie_ids: set[int] = set()
            merged_names: list[str] = []

            for r in rows:
                sid = int(r["id"])
                sname = str(r["name"])
                mrows = self._conn.execute("SELECT movie_id FROM movie_actors WHERE actor_id = ?", (sid,)).fetchall()
                for mr in mrows:
                    mid = int(mr["movie_id"])
                    affected_movie_ids.add(mid)
                    self._conn.execute(
                        "INSERT OR IGNORE INTO movie_actors (movie_id, actor_id) VALUES (?, ?)",
                        (mid, target_id),
                    )
                if sid != target_id:
                    merged_names.append(sname)
                    self._conn.execute("DELETE FROM movie_actors WHERE actor_id = ?", (sid,))
                    self._conn.execute("DELETE FROM actors WHERE id = ?", (sid,))
                    if remember_aliases and sname != clean_target:
                        # Redirect any aliases pointing to sname directly to clean_target
                        self._conn.execute(
                            "UPDATE actor_aliases SET canonical_name = ? WHERE canonical_name = ?",
                            (clean_target, sname),
                        )
                        self._conn.execute(
                            "INSERT OR REPLACE INTO actor_aliases (alias, canonical_name) VALUES (?, ?)",
                            (sname, clean_target),
                        )
                        # Clean stale alias if target itself was previously aliased
                        self._conn.execute("DELETE FROM actor_aliases WHERE alias = ?", (clean_target,))

            self._conn.commit()
            self._bump_update_id()

        return {
            "ok": True,
            "target_id": target_id,
            "target_name": clean_target,
            "merged_names": merged_names,
            "affected_movie_ids": sorted(affected_movie_ids),
        }

    def list_aliases(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT alias, canonical_name FROM actor_aliases ORDER BY canonical_name, alias"
            ).fetchall()
            return [{"alias": r["alias"], "canonical_name": r["canonical_name"]} for r in rows]

    def set_aliases_bulk(self, aliases: list[dict]) -> None:
        with self._lock:
            for item in aliases or []:
                al = str(item.get("alias") or "").strip()
                cn = str(item.get("canonical_name") or "").strip()
                if al and cn and al != cn:
                    self._conn.execute(
                        "INSERT OR REPLACE INTO actor_aliases (alias, canonical_name) VALUES (?, ?)",
                        (al, cn),
                    )
            self._conn.commit()

    def delete_alias(self, alias: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM actor_aliases WHERE alias = ?", (alias.strip(),))
            self._conn.commit()

    def get_actor_aliases(self, canonical_name: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT alias FROM actor_aliases WHERE canonical_name = ? ORDER BY alias",
                (canonical_name,),
            ).fetchall()
            return [str(r["alias"]) for r in rows]

    def update_actor_avatar(self, name: str, avatar_path: str) -> None:
        if not name or not avatar_path:
            return
        with self._lock:
            self._conn.execute(
                "UPDATE actors SET avatar_path=?, updated_at=? WHERE name=?",
                (avatar_path, time.time(), name),
            )
            self._conn.commit()

    def update_progress(self, movie_id: int, position: float, duration: float = 0.0) -> None:
        now = time.time()
        with self._lock:
            if duration > 0:
                self._conn.execute(
                    "UPDATE movies SET last_position=?, duration_sec=?, last_played_at=? WHERE id=?",
                    (max(0.0, position), duration, now, movie_id),
                )
            else:
                self._conn.execute(
                    "UPDATE movies SET last_position=?, last_played_at=? WHERE id=?",
                    (max(0.0, position), now, movie_id),
                )
            self._conn.commit()

    def mark_played(self, movie_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE movies SET play_count = play_count + 1, last_played_at=? WHERE id=?",
                (time.time(), movie_id),
            )
            self._conn.commit()

    def update_file_stat(self, movie_id: int, file_size: int, file_mtime: float) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE movies SET file_size=?, file_mtime=?, updated_at=? WHERE id=?",
                (int(file_size), float(file_mtime), time.time(), movie_id),
            )
            self._conn.commit()

    def set_favorite(self, movie_id: int, favorite: bool | None = None) -> bool | None:
        """Set or toggle movie favorite flag. Returns new bool state or None if movie missing."""
        with self._lock:
            row = self._conn.execute("SELECT is_favorite FROM movies WHERE id = ?", (movie_id,)).fetchone()
            if not row:
                return None
            new_val = (not bool(row["is_favorite"])) if favorite is None else bool(favorite)
            self._conn.execute(
                "UPDATE movies SET is_favorite=?, updated_at=? WHERE id=?",
                (1 if new_val else 0, time.time(), movie_id),
            )
            self._conn.commit()
            self._bump_update_id()
            return new_val

    def _row_to_dict(self, r: sqlite3.Row, include_relations: bool = True) -> dict:
        mid = int(r["id"])
        try:
            previews = json.loads(r["preview_images"] or "[]")
        except Exception:
            previews = []
        d = {
            "id": mid,
            "media_dir": r["media_dir"],
            "file_path": r["file_path"],
            "file_name": r["file_name"],
            "file_size": int(r["file_size"] or 0),
            "file_mtime": float(r["file_mtime"] or 0),
            "code": r["code"],
            "info_key": r["info_key"],
            "title": r["title"],
            "original_title": r["original_title"],
            "summary": r["summary"],
            "director": r["director"],
            "maker": r["maker"],
            "label": r["label"],
            "series": r["series"],
            "release_date": r["release_date"],
            "year": int(r["year"] or 0),
            "runtime": int(r["runtime"] or 0),
            "score": float(r["score"] or 0),
            "provider": r["provider"],
            "provider_id": r["provider_id"],
            "homepage": r["homepage"],
            "has_poster": bool(r["poster_path"] and Path(r["poster_path"]).is_file()),
            "has_fanart": bool(r["fanart_path"] and Path(r["fanart_path"]).is_file()),
            "has_subtitle": bool(r["subtitle_path"] and Path(r["subtitle_path"]).is_file()),
            "poster_path": r["poster_path"],
            "fanart_path": r["fanart_path"],
            "subtitle_path": r["subtitle_path"],
            "subtitle_source": r["subtitle_source"],
            "subtitle_status": r["subtitle_status"],
            "preview_images": previews if isinstance(previews, list) else [],
            "has_sub": bool(r["has_sub"]),
            "is_uncensored": bool(r["is_uncensored"]),
            "is_favorite": bool(r["is_favorite"]),
            "quality": r["quality"],
            "scraped": bool(r["scraped"]),
            "scrape_status": r["scrape_status"],
            "scrape_error": r["scrape_error"],
            "last_scrape_at": float(r["last_scrape_at"] or 0),
            "play_count": int(r["play_count"] or 0),
            "last_position": float(r["last_position"] or 0),
            "duration_sec": float(r["duration_sec"] or 0),
            "last_played_at": float(r["last_played_at"] or 0),
            "added_at": float(r["added_at"] or 0),
        }
        if include_relations:
            arows = self._conn.execute(
                """
                SELECT a.id, a.name, a.avatar_path
                FROM actors a
                JOIN movie_actors ma ON ma.actor_id = a.id
                WHERE ma.movie_id = ?
                ORDER BY a.name
                """,
                (mid,),
            ).fetchall()
            d["actors"] = [
                {
                    "id": int(a["id"]),
                    "name": a["name"],
                    "has_avatar": bool(a["avatar_path"] and Path(a["avatar_path"]).is_file()),
                }
                for a in arows
            ]
            grows = self._conn.execute(
                "SELECT genre FROM movie_genres WHERE movie_id = ? ORDER BY genre",
                (mid,),
            ).fetchall()
            d["genres"] = [g["genre"] for g in grows]
        return d

    def get_movie(self, movie_id: int) -> dict | None:
        with self._lock:
            r = self._conn.execute("SELECT * FROM movies WHERE id = ?", (movie_id,)).fetchone()
            return self._row_to_dict(r) if r else None

    def get_unscraped_ids(self, include_failed: bool = False) -> list[int]:
        with self._lock:
            if include_failed:
                rows = self._conn.execute("SELECT id FROM movies WHERE scraped = 0 ORDER BY added_at DESC").fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id FROM movies WHERE scraped = 0 AND scrape_status = 'pending' ORDER BY added_at DESC"
                ).fetchall()
            return [int(r["id"]) for r in rows]

    def list_movies(
        self,
        q: str = "",
        actor: str = "",
        genre: str = "",
        maker: str = "",
        series: str = "",
        media_dir: str = "",
        filter_mode: str = "",
        sort: str = "added_desc",
        offset: int = 0,
        limit: int = 100,
    ) -> tuple[list[dict], int]:
        where: list[str] = []
        params: list = []

        if actor:
            where.append(
                "m.id IN (SELECT ma.movie_id FROM movie_actors ma JOIN actors a ON a.id = ma.actor_id WHERE a.name = ?)"
            )
            params.append(actor)
        if genre:
            where.append("m.id IN (SELECT mg.movie_id FROM movie_genres mg WHERE mg.genre = ?)")
            params.append(genre)
        if maker:
            where.append("m.maker = ?")
            params.append(maker)
        if series:
            where.append("m.series = ?")
            params.append(series)
        if media_dir:
            where.append("m.media_dir = ?")
            params.append(media_dir)
        if filter_mode == "unscraped":
            where.append("m.scraped = 0")
        elif filter_mode == "scraped":
            where.append("m.scraped = 1")
        elif filter_mode == "sub":
            where.append("m.has_sub = 1")
        elif filter_mode == "favorite":
            where.append("m.is_favorite = 1")
        elif filter_mode == "uncensored":
            where.append("m.is_uncensored = 1")
        elif filter_mode == "recent":
            pass

        if q.strip():
            like = f"%{q.strip()}%"
            where.append(
                "(m.code LIKE ? OR m.title LIKE ? OR m.file_name LIKE ? OR m.maker LIKE ? "
                "OR m.series LIKE ? OR m.summary LIKE ? "
                "OR m.id IN (SELECT ma.movie_id FROM movie_actors ma JOIN actors a ON a.id = ma.actor_id WHERE a.name LIKE ?) "
                "OR m.id IN (SELECT mg.movie_id FROM movie_genres mg WHERE mg.genre LIKE ?))"
            )
            params.extend([like] * 8)

        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        sort_map = {
            "added_desc": "m.added_at DESC, m.id DESC",
            "date_desc": "CASE WHEN m.release_date='' THEN 1 ELSE 0 END, m.release_date DESC, m.code DESC",
            "date_asc": "CASE WHEN m.release_date='' THEN 1 ELSE 0 END, m.release_date ASC, m.code ASC",
            "code_asc": "CASE WHEN m.code='' THEN 1 ELSE 0 END, m.code ASC, m.file_name ASC",
            "code_desc": "CASE WHEN m.code='' THEN 1 ELSE 0 END, m.code DESC, m.file_name DESC",
            "title_asc": "m.title COLLATE NOCASE ASC",
            "size_desc": "m.file_size DESC",
            "score_desc": "m.score DESC, m.release_date DESC",
            "played_desc": "m.last_played_at DESC, m.added_at DESC",
        }
        order_sql = sort_map.get(sort, sort_map["added_desc"])

        with self._lock:
            total = int(
                self._conn.execute(f"SELECT COUNT(*) AS c FROM movies m{where_sql}", params).fetchone()["c"]
            )
            rows = self._conn.execute(
                f"SELECT m.* FROM movies m{where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                params + [int(limit), int(offset)],
            ).fetchall()
            items = [self._row_to_dict(r) for r in rows]
        return items, total

    def list_actors(self, q: str = "", sort: str = "count_desc") -> list[dict]:
        where = ""
        params: list = []
        if q.strip():
            where = "WHERE a.name LIKE ?"
            params.append(f"%{q.strip()}%")
        order = "movie_count DESC, a.name ASC" if sort == "count_desc" else "a.name ASC"
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT a.id, a.name, a.avatar_path, COUNT(ma.movie_id) AS movie_count,
                       MAX(m.release_date) AS latest_date,
                       (SELECT m2.id FROM movies m2
                        JOIN movie_actors ma2 ON ma2.movie_id = m2.id
                        WHERE ma2.actor_id = a.id AND m2.poster_path != ''
                        ORDER BY m2.release_date DESC LIMIT 1) AS sample_movie_id
                FROM actors a
                JOIN movie_actors ma ON ma.actor_id = a.id
                JOIN movies m ON m.id = ma.movie_id
                {where}
                GROUP BY a.id
                ORDER BY {order}
                """,
                params,
            ).fetchall()
            alias_map: dict[str, list[str]] = {}
            for al in self._conn.execute("SELECT alias, canonical_name FROM actor_aliases").fetchall():
                alias_map.setdefault(str(al["canonical_name"]), []).append(str(al["alias"]))
            return [
                {
                    "id": int(r["id"]),
                    "name": r["name"],
                    "movie_count": int(r["movie_count"]),
                    "latest_date": r["latest_date"] or "",
                    "has_avatar": bool(r["avatar_path"] and Path(r["avatar_path"]).is_file()),
                    "sample_movie_id": int(r["sample_movie_id"]) if r["sample_movie_id"] else None,
                    "aliases": alias_map.get(str(r["name"]), []),
                }
                for r in rows
            ]

    def get_actor(self, actor_id: int) -> dict | None:
        with self._lock:
            r = self._conn.execute("SELECT id, name, avatar_path FROM actors WHERE id = ?", (actor_id,)).fetchone()
            if not r:
                return None
            return {
                "id": int(r["id"]),
                "name": r["name"],
                "avatar_path": r["avatar_path"],
                "has_avatar": bool(r["avatar_path"] and Path(r["avatar_path"]).is_file()),
            }

    def list_facets(self) -> dict:
        with self._lock:
            makers = self._conn.execute(
                """
                SELECT maker AS name, COUNT(*) AS count
                FROM movies WHERE maker != ''
                GROUP BY maker ORDER BY count DESC, maker ASC
                """
            ).fetchall()
            series = self._conn.execute(
                """
                SELECT series AS name, COUNT(*) AS count
                FROM movies WHERE series != ''
                GROUP BY series ORDER BY count DESC, series ASC
                """
            ).fetchall()
            genres = self._conn.execute(
                """
                SELECT genre AS name, COUNT(*) AS count
                FROM movie_genres
                GROUP BY genre ORDER BY count DESC, genre ASC
                """
            ).fetchall()
            dirs = self._conn.execute(
                """
                SELECT media_dir AS name, COUNT(*) AS count
                FROM movies
                GROUP BY media_dir ORDER BY media_dir ASC
                """
            ).fetchall()
            stats = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN scraped = 1 THEN 1 ELSE 0 END) AS scraped,
                    SUM(CASE WHEN scraped = 0 THEN 1 ELSE 0 END) AS unscraped,
                    SUM(CASE WHEN has_sub = 1 THEN 1 ELSE 0 END) AS sub,
                    SUM(CASE WHEN is_favorite = 1 THEN 1 ELSE 0 END) AS favorites,
                    COALESCE(SUM(file_size), 0) AS total_bytes
                FROM movies
                """
            ).fetchone()
            actor_count = int(self._conn.execute("SELECT COUNT(*) AS c FROM actors").fetchone()["c"])
            return {
                "stats": {
                    "total": int(stats["total"] or 0),
                    "scraped": int(stats["scraped"] or 0),
                    "unscraped": int(stats["unscraped"] or 0),
                    "sub": int(stats["sub"] or 0),
                    "favorites": int(stats["favorites"] or 0),
                    "actors": actor_count,
                    "total_bytes": int(stats["total_bytes"] or 0),
                },
                "makers": [{"name": r["name"], "count": int(r["count"])} for r in makers],
                "series": [{"name": r["name"], "count": int(r["count"])} for r in series],
                "genres": [{"name": r["name"], "count": int(r["count"])} for r in genres],
                "dirs": [{"name": r["name"], "count": int(r["count"])} for r in dirs],
            }
