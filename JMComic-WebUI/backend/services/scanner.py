from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from backend.config import IMAGE_EXTENSIONS, METADATA_EXTENSIONS, THUMBNAIL_DIR
from backend.database import Database
from continuous_comic.sorting import natural_path_key


ID_PATTERN = re.compile(r"^(?P<id>\d+)(?:\s+(?P<title>.*))?$")
BRACKET_PATTERN = re.compile(r"[\[【（(](.*?)[\]】）)]")
CHARACTER_PATTERN = re.compile(r"(?:角色|人物|character|キャラ)\s*[:：]\s*([^,，;；]+)", re.I)
WORK_PATTERN = re.compile(r"(?:作品|系列|ip|series|原作)\s*[:：]\s*([^,，;；]+)", re.I)


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class ScanCancelled(RuntimeError):
    pass


def normalize_tag(value: str) -> str:
    return " ".join(value.replace("　", " ").split()).strip(" []【】()（）")


def parse_root_name(name: str) -> tuple[str | None, str]:
    match = ID_PATTERN.match(name.strip())
    if not match:
        return None, name.strip()
    return match.group("id"), (match.group("title") or match.group("id")).strip()


def safe_item_id(root_relpath: str, external_id: str | None) -> str:
    if external_id:
        return f"comic:{external_id}"
    digest = hashlib.sha256(root_relpath.encode("utf-8")).hexdigest()[:20]
    return f"comic:path:{digest}"


def check_cancelled(is_cancelled: Callable[[], bool] | None) -> None:
    if is_cancelled and is_cancelled():
        raise ScanCancelled("任务已取消")


def iter_files(root: Path, is_cancelled: Callable[[], bool] | None = None) -> Iterable[Path]:
    for current, dirs, files in os.walk(root):
        check_cancelled(is_cancelled)
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for filename in sorted(files):
            check_cancelled(is_cancelled)
            path = Path(current) / filename
            if not path.is_symlink():
                yield path


def directory_fingerprint(root: Path, is_cancelled: Callable[[], bool] | None = None) -> str:
    """Return a cheap, stable fingerprint that notices changes below root."""
    digest = hashlib.sha256()
    for path in iter_files(root, is_cancelled):
        try:
            stat = path.stat()
        except OSError:
            digest.update(f"{path.relative_to(root).as_posix()}:unreadable".encode("utf-8", "replace"))
            continue
        digest.update(f"{path.relative_to(root).as_posix()}:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8", "replace"))
        digest.update(b"\n")
    return digest.hexdigest()


def read_metadata(root: Path, is_cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
    for path in iter_files(root, is_cancelled):
        if path.suffix.lower() not in METADATA_EXTENSIONS:
            continue
        try:
            if path.suffix.lower() == ".json":
                value = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(value, dict):
                    return value
        except (OSError, ValueError, UnicodeError):
            continue
    return {}


def _add_tag(tags: list[dict[str, Any]], name: str, kind: str, source: str = "auto", confidence: float | None = None) -> None:
    clean = normalize_tag(name)
    if not clean or len(clean) > 120:
        return
    key = (clean.casefold(), kind)
    if any((tag["name"].casefold(), tag["kind"]) == key for tag in tags):
        return
    tags.append({"name": clean, "kind": kind, "source": source, "confidence": confidence})


def extract_tags(title: str, metadata: dict[str, Any], aliases: dict[str, tuple[str, str]]) -> tuple[str, list[dict[str, Any]]]:
    tags: list[dict[str, Any]] = []
    author_parts: list[str] = []

    for key in ("characters", "character", "角色", "人物"):
        value = metadata.get(key)
        values = value if isinstance(value, list) else [value] if value else []
        for entry in values:
            _add_tag(tags, str(entry), "character", "auto", 0.95)
    for key in ("series", "work", "作品", "系列", "ip", "IP"):
        value = metadata.get(key)
        values = value if isinstance(value, list) else [value] if value else []
        for entry in values:
            _add_tag(tags, str(entry), "work", "auto", 0.95)
    for key in ("author", "authors", "作者"):
        value = metadata.get(key)
        values = value if isinstance(value, list) else [value] if value else []
        author_parts.extend(str(entry) for entry in values if entry)

    for match in CHARACTER_PATTERN.findall(title):
        _add_tag(tags, match, "character", "auto", 0.75)
    for match in WORK_PATTERN.findall(title):
        _add_tag(tags, match, "work", "auto", 0.85)

    groups = [normalize_tag(match) for match in BRACKET_PATTERN.findall(title)]
    for group in groups:
        lower = group.casefold()
        if any(marker in lower for marker in ("翻译", "漢化", "汉化", "個人漢化", "ai generated", "dl版", "無修正", "digital")):
            _add_tag(tags, group, "topic", "auto", 0.7)
            continue
        if group and ("(" in group or ")" in group):
            author_parts.append(group)
            continue
        # Parenthesized metadata in JM titles is usually the source work/IP.
        _add_tag(tags, group, "work", "auto", 0.6)

    for alias, (canonical, kind) in aliases.items():
        if alias.casefold() in title.casefold():
            _add_tag(tags, canonical, kind, "auto", 0.9)

    return ", ".join(dict.fromkeys(author_parts)), tags


class Scanner:
    def __init__(self, database: Database, downloads_dir: Path, thumbnail_service: Any | None = None):
        self.db = database
        self.downloads_dir = downloads_dir
        self.thumbnail_service = thumbnail_service

    def _load_aliases(self) -> dict[str, tuple[str, str]]:
        rows = self.db.execute("SELECT alias, canonical_name, kind FROM aliases").fetchall()
        return {row["alias"]: (row["canonical_name"], row["kind"]) for row in rows}

    def scan(
        self,
        changed_names: set[str] | None = None,
        force: bool = False,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, int | str]:
        started = time.monotonic()
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        aliases = self._load_aliases()
        candidates = [
            path for path in self.downloads_dir.iterdir()
            if path.is_dir() and not path.name.startswith(".") and (changed_names is None or path.name in changed_names)
        ]
        current_relpaths: set[str] = set()
        external_bindings: dict[str, str] = {}
        for row in self.db.execute("SELECT external_id, root_relpath FROM library_items WHERE external_id IS NOT NULL").fetchall():
            external_bindings.setdefault(str(row["external_id"]), str(row["root_relpath"]))
        added = changed = issues = 0
        for root in sorted(candidates, key=lambda item: item.name.casefold()):
            if is_cancelled and is_cancelled():
                raise ScanCancelled("任务已取消")
            relpath = root.relative_to(self.downloads_dir).as_posix()
            current_relpaths.add(relpath)
            before = self.db.execute("SELECT modified_ns, fingerprint FROM library_items WHERE root_relpath = ?", (relpath,)).fetchone()
            current_modified = root.stat().st_mtime_ns
            current_fingerprint = directory_fingerprint(root, is_cancelled)
            if before and before["fingerprint"] == current_fingerprint and not force and changed_names is None:
                continue
            is_new = before is None
            external_id, _title = parse_root_name(root.name)
            duplicate = bool(external_id and external_bindings.get(external_id) not in {None, relpath})
            self._scan_one(
                root,
                relpath,
                aliases,
                current_modified,
                current_fingerprint,
                is_cancelled,
                item_id_override=safe_item_id(relpath, None) if duplicate else None,
                extra_issues=[{"code": "duplicate_external_id", "message": f"JM 编号 {external_id} 与 {external_bindings[external_id]} 重复，需人工处理"}] if duplicate and external_id else None,
            )
            if external_id and not duplicate:
                external_bindings[external_id] = relpath
            added += int(is_new)
            changed += int(not is_new)
            row = self.db.execute("SELECT issues_json FROM library_items WHERE root_relpath = ?", (relpath,)).fetchone()
            if row and json.loads(row["issues_json"]):
                issues += 1

        if is_cancelled and is_cancelled():
            raise ScanCancelled("任务已取消")

        if changed_names is None:
            # A scan is an observation, not permission to delete user metadata.
            stored_count = int(self.db.execute("SELECT COUNT(*) AS count FROM library_items WHERE missing_count = 0").fetchone()["count"])
            missing_guard = not current_relpaths and stored_count > 0
            existing_rows = self.db.execute("SELECT id, root_relpath, missing_count, missing_at FROM library_items").fetchall()
            for row in existing_rows:
                root_exists = (self.downloads_dir / row["root_relpath"]).is_dir()
                if root_exists:
                    if row["missing_count"]:
                        self.db.execute("UPDATE library_items SET missing_count=0, missing_at=NULL, updated_at=? WHERE id=?", (utc_now(), row["id"]))
                    continue
                next_count = int(row["missing_count"] or 0) + 1
                self.db.execute(
                    "UPDATE library_items SET missing_count=?, missing_at=COALESCE(missing_at, ?), updated_at=? WHERE id=?",
                    (next_count, utc_now(), utc_now(), row["id"]),
                )
            if missing_guard:
                self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('last_scan_guard', ?)", ("empty-root",))
        self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('last_scan_at', ?)", (utc_now(),))
        self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('last_scan_seconds', ?)", (f"{time.monotonic() - started:.3f}",))
        self.db.commit()
        return {"added": added, "changed": changed, "issues": issues, "seconds": round(time.monotonic() - started, 3)}

    def _scan_one(
        self,
        root: Path,
        relpath: str,
        aliases: dict[str, tuple[str, str]],
        modified_ns: int,
        fingerprint: str,
        is_cancelled: Callable[[], bool] | None = None,
        item_id_override: str | None = None,
        extra_issues: list[dict[str, str]] | None = None,
    ) -> None:
        external_id, title = parse_root_name(root.name)
        item_id = item_id_override or safe_item_id(relpath, external_id)
        now = utc_now()
        metadata = read_metadata(root, is_cancelled)
        author_text, auto_tags = extract_tags(title, metadata, aliases)
        pages = sorted(
            [path for path in iter_files(root, is_cancelled) if path.suffix.lower() in IMAGE_EXTENSIONS],
            key=lambda path: natural_path_key(path, root),
        )
        issues: list[dict[str, str]] = list(extra_issues or [])
        if not pages:
            issues.append({"code": "empty_comic", "message": "没有找到可阅读的图片"})
        if any(path.parent == root for path in pages):
            issues.append({"code": "incomplete_structure", "message": "图片直接位于漫画根目录，章节结构不完整"})
        chapter_dirs = [path for path in root.iterdir() if path.is_dir() and not path.name.startswith(".")]
        if chapter_dirs:
            empty_chapters = [path.name for path in chapter_dirs if not any(item.parent == path for item in pages)]
            if empty_chapters:
                issues.append({"code": "empty_chapter", "message": f"空章节：{', '.join(empty_chapters[:3])}"})
        unsupported = [path for path in iter_files(root, is_cancelled) if path.suffix.lower() not in IMAGE_EXTENSIONS | METADATA_EXTENSIONS]
        if unsupported:
            issues.append({"code": "unsupported_file", "message": f"存在 {len(unsupported)} 个未识别文件"})

        for path in pages:
            check_cancelled(is_cancelled)
            try:
                file_size = path.stat().st_size
                if file_size < 128:
                    issues.append({"code": "abnormal_size", "message": f"文件过小：{path.name}"})
                if self.thumbnail_service:
                    self.thumbnail_service.validate_image(path)
            except Exception as error:
                issues.append({"code": "unreadable_image", "message": f"无法读取：{path.name}（{error}）"})

        # Keep the first occurrence of each issue so a scan does not flood the card.
        unique_issues: list[dict[str, str]] = []
        seen_issue_keys: set[tuple[str, str]] = set()
        for issue in issues:
            key = (issue["code"], issue["message"])
            if key not in seen_issue_keys:
                unique_issues.append(issue)
                seen_issue_keys.add(key)

        existing = self.db.execute(
            "SELECT created_at, hidden, issue_ignored, rating, note, display_title, display_title_source, display_title_updated_at, reading_direction, spread_cover_single, reading_layout, reading_layout_source, reading_layout_locked, cover_page_index, cover_source, cover_updated_at FROM library_items WHERE id = ?",
            (item_id,),
        ).fetchone()
        manual_cover_index = None
        if existing and existing["cover_source"] == "manual" and existing["cover_page_index"] is not None:
            try:
                candidate = int(existing["cover_page_index"])
            except (TypeError, ValueError):
                candidate = -1
            if 0 <= candidate < len(pages):
                manual_cover_index = candidate
        selected_cover_index = manual_cover_index if manual_cover_index is not None else (0 if pages else None)
        cover_page_index = manual_cover_index
        cover_source = "manual" if manual_cover_index is not None else "auto"
        cover_relpath = pages[selected_cover_index].relative_to(self.downloads_dir).as_posix() if selected_cover_index is not None else None
        try:
            cover_fingerprint = self.thumbnail_service.source_version(pages[selected_cover_index]) if self.thumbnail_service and selected_cover_index is not None else ""
        except OSError:
            cover_fingerprint = ""
        total_bytes = sum(path.stat().st_size for path in pages if path.exists())
        check_cancelled(is_cancelled)
        created_at = existing["created_at"] if existing else now

        with self.db.transaction() as connection:
            connection.execute(
                """INSERT INTO library_items
                (id, media_type, external_id, title, source_title, display_title, display_title_source, display_title_updated_at,
                 reading_direction, spread_cover_single, reading_layout, reading_layout_source, reading_layout_locked, root_relpath, cover_relpath, cover_page_index, cover_source, cover_updated_at, added_at, modified_ns, fingerprint,
                 page_count, file_count, total_bytes, cover_fingerprint, author_text, metadata_json, issues_json, hidden,
                 issue_ignored, missing_count, missing_at, rating, note, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                 external_id=excluded.external_id, title=excluded.title, source_title=excluded.source_title, root_relpath=excluded.root_relpath,
                 cover_relpath=excluded.cover_relpath, cover_page_index=excluded.cover_page_index, cover_source=excluded.cover_source, cover_updated_at=COALESCE(library_items.cover_updated_at, excluded.cover_updated_at), modified_ns=excluded.modified_ns, fingerprint=excluded.fingerprint, page_count=excluded.page_count,
                 file_count=excluded.file_count, total_bytes=excluded.total_bytes, cover_fingerprint=excluded.cover_fingerprint, author_text=excluded.author_text,
                 metadata_json=excluded.metadata_json, issues_json=excluded.issues_json, updated_at=excluded.updated_at""",
                (item_id, "comic", external_id, title, title, existing["display_title"] if existing else "", existing["display_title_source"] if existing else "original",
                 existing["display_title_updated_at"] if existing else None, existing["reading_direction"] if existing else "inherit",
                 existing["spread_cover_single"] if existing else 1, existing["reading_layout"] if existing else "paged",
                 existing["reading_layout_source"] if existing else "auto", existing["reading_layout_locked"] if existing else 0,
                 relpath, cover_relpath, cover_page_index, cover_source, existing["cover_updated_at"] if existing else None, now, modified_ns, fingerprint, len(pages), len(pages), total_bytes, cover_fingerprint,
                 author_text, self.db.json(metadata), self.db.json(unique_issues), existing["hidden"] if existing else 0,
                 existing["issue_ignored"] if existing else 0, 0, None, existing["rating"] if existing else 0, existing["note"] if existing else "", created_at, now),
            )
            connection.execute("DELETE FROM pages WHERE item_id = ?", (item_id,))
            connection.executemany(
                "INSERT INTO pages(item_id, page_index, relpath, file_size) VALUES (?, ?, ?, ?)",
                [(item_id, index, page.relative_to(self.downloads_dir).as_posix(), page.stat().st_size) for index, page in enumerate(pages)],
            )
            connection.execute("DELETE FROM item_tags WHERE item_id = ? AND source = 'auto' AND locked = 0", (item_id,))
            for tag in auto_tags:
                canonical = aliases.get(tag["name"], (tag["name"], tag["kind"]))[0]
                kind = aliases.get(tag["name"], (tag["name"], tag["kind"]))[1]
                connection.execute("INSERT OR IGNORE INTO tags(name, canonical_name, kind, source) VALUES (?, ?, ?, 'auto')", (tag["name"], canonical, kind))
                tag_row = connection.execute("SELECT id FROM tags WHERE canonical_name = ? AND kind = ?", (canonical, kind)).fetchone()
                connection.execute("INSERT OR IGNORE INTO item_tags(item_id, tag_id, source, locked, confidence) VALUES (?, ?, 'auto', 0, ?)", (item_id, tag_row["id"], tag["confidence"]))

            tag_rows = connection.execute("SELECT t.name, t.canonical_name, t.kind FROM tags t JOIN item_tags it ON it.tag_id = t.id WHERE it.item_id = ?", (item_id,)).fetchall()
            display_title = existing["display_title"] if existing else ""
            search_content = " ".join([external_id or "", title, display_title, relpath, author_text, existing["note"] if existing else ""] + [row["name"] + " " + row["canonical_name"] for row in tag_rows])
            connection.execute("DELETE FROM library_fts WHERE item_id = ?", (item_id,))
            connection.execute("INSERT INTO library_fts(item_id, content) VALUES (?, ?)", (item_id, search_content))

        if self.thumbnail_service and pages:
            try:
                self.thumbnail_service.ensure_thumbnail(item_id, pages[selected_cover_index], cover_fingerprint)
            except Exception:
                pass
