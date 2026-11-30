"""Account-scoped logical folder and file-reference management."""

import os
import sqlite3
import uuid
from pathlib import Path


def _label(value, limit=120):
    text = " ".join(str(value).split()).strip(" .\"'")
    if not text:
        raise ValueError("A name is required")
    return text[:limit]


def connect(directory):
    if any(path.is_symlink() for path in (directory.parent.parent, directory.parent, directory, directory / "catalog.sqlite3")):
        raise OSError("Logical view storage is unavailable")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    database = sqlite3.connect(directory / "catalog.sqlite3", timeout=10)
    database.row_factory = sqlite3.Row
    database.execute("""CREATE TABLE IF NOT EXISTS logical_folders (
        id TEXT PRIMARY KEY,
        parent_id TEXT,
        name TEXT NOT NULL,
        ai_name TEXT,
        user_named INTEGER NOT NULL DEFAULT 0,
        archived INTEGER NOT NULL DEFAULT 0,
        revision INTEGER NOT NULL DEFAULT 1,
        created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(parent_id) REFERENCES logical_folders(id)
    )""")
    database.execute("""CREATE INDEX IF NOT EXISTS logical_folders_parent
                       ON logical_folders(parent_id, archived)""")
    database.execute("""CREATE TABLE IF NOT EXISTS logical_entries (
        id TEXT PRIMARY KEY,
        source_path TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL,
        ai_name TEXT,
        folder_id TEXT,
        suggested_folder_id TEXT,
        picture_id TEXT,
        sha256 TEXT,
        status TEXT NOT NULL DEFAULT 'pending',
        error TEXT,
        user_named INTEGER NOT NULL DEFAULT 0,
        user_moved INTEGER NOT NULL DEFAULT 0,
        archived INTEGER NOT NULL DEFAULT 0,
        revision INTEGER NOT NULL DEFAULT 1,
        created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(folder_id) REFERENCES logical_folders(id),
        FOREIGN KEY(suggested_folder_id) REFERENCES logical_folders(id)
    )""")
    database.execute("""CREATE INDEX IF NOT EXISTS logical_entries_folder
                       ON logical_entries(folder_id, archived)""")
    return database


def _folder(database, folder_id):
    if folder_id is None:
        return None
    if not isinstance(folder_id, str) or not _valid_id(folder_id):
        raise ValueError("Invalid folder")
    row = database.execute(
        "SELECT * FROM logical_folders WHERE id=? AND archived=0", (folder_id,)
    ).fetchone()
    if row is None:
        raise ValueError("Folder not found")
    return row


def _valid_id(value):
    try:
        return uuid.UUID(hex=value).hex == value
    except (ValueError, TypeError, AttributeError):
        return False


def _assert_sibling_name(database, parent_id, name, excluding=None):
    row = database.execute(
        """SELECT id FROM logical_folders
           WHERE archived=0 AND ((parent_id IS NULL AND ? IS NULL) OR parent_id=?)
             AND lower(name)=lower(?) AND id<>?""",
        (parent_id, parent_id, name, excluding or ""),
    ).fetchone()
    if row:
        raise ValueError("A folder with that name already exists here")


def _ai_folder(database, name):
    name = _label(name, 60)
    row = database.execute(
        "SELECT * FROM logical_folders WHERE ai_name=? AND archived=0",
        (name,),
    ).fetchone()
    if row:
        return row
    archived = database.execute(
        "SELECT 1 FROM logical_folders WHERE ai_name=? AND archived=1 LIMIT 1",
        (name,),
    ).fetchone()
    if archived:
        return None
    # Preserve an existing manually named folder rather than creating a duplicate name.
    row = database.execute(
        "SELECT * FROM logical_folders WHERE parent_id IS NULL AND lower(name)=lower(?) AND archived=0",
        (name,),
    ).fetchone()
    if row:
        database.execute("UPDATE logical_folders SET ai_name=? WHERE id=? AND ai_name IS NULL",
                         (name, row["id"]))
        return row
    folder_id = uuid.uuid4().hex
    database.execute(
        "INSERT INTO logical_folders (id, name, ai_name) VALUES (?, ?, ?)",
        (folder_id, name, name),
    )
    return database.execute("SELECT * FROM logical_folders WHERE id=?", (folder_id,)).fetchone()


def sync(directory, workspace):
    database = connect(directory)
    try:
        workspace = workspace.resolve()
        visible = set()
        for current, directories, filenames in os.walk(workspace, followlinks=False):
            directories[:] = [
                name for name in directories
                if not name.startswith(".") and not (Path(current) / name).is_symlink()
            ]
            for filename in filenames:
                if filename.startswith("."):
                    continue
                path = Path(current) / filename
                if path.is_symlink() or not path.is_file():
                    continue
                relative = str(path.relative_to(workspace))
                visible.add(relative)
                catalog = database.execute("SELECT * FROM files WHERE path=?", (relative,)).fetchone()
                entry = database.execute(
                    "SELECT * FROM logical_entries WHERE source_path=?", (relative,)
                ).fetchone()
                ai_name = catalog["name"] if catalog and catalog["name"] else filename
                status = catalog["status"] if catalog else "complete"
                error = catalog["error"] if catalog else None
                picture_id = catalog["picture_id"] if catalog else None
                sha256 = catalog["sha256"] if catalog else None
                suggested_folder = _ai_folder(database, catalog["folder"]) if catalog and catalog["folder"] else None
                if entry is None:
                    entry_id = uuid.uuid4().hex
                    database.execute(
                        """INSERT INTO logical_entries
                           (id, source_path, display_name, ai_name, folder_id, suggested_folder_id,
                            picture_id, sha256, status, error)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (entry_id, relative, ai_name, ai_name,
                         suggested_folder["id"] if suggested_folder else None,
                         suggested_folder["id"] if suggested_folder else None,
                         picture_id, sha256, status, error),
                    )
                    continue
                display_name = entry["display_name"] if entry["user_named"] else ai_name
                folder_id = entry["folder_id"]
                if not entry["user_moved"]:
                    folder_id = suggested_folder["id"] if suggested_folder else None
                database.execute(
                    """UPDATE logical_entries
                       SET display_name=?, ai_name=?, folder_id=?, suggested_folder_id=?,
                           picture_id=?, sha256=?, status=?, error=?, updated=CURRENT_TIMESTAMP
                       WHERE id=?""",
                    (display_name, ai_name, folder_id,
                     suggested_folder["id"] if suggested_folder else None,
                     picture_id, sha256, status, error, entry["id"]),
                )
        if visible:
            placeholders = ",".join("?" for _ in visible)
            database.execute(
                f"UPDATE logical_entries SET archived=1 WHERE source_path NOT IN ({placeholders})",
                tuple(visible),
            )
        else:
            database.execute("UPDATE logical_entries SET archived=1")
        database.commit()
    finally:
        database.close()


def view(directory, parent_id=None, media=None):
    from pymd_editor.server.organizer import IMAGE_EXTS, VIDEO_EXTS

    if media in (None, "", "all"):
        media_exts = None
    elif media == "image":
        media_exts = IMAGE_EXTS
    elif media == "video":
        media_exts = VIDEO_EXTS
    else:
        raise ValueError("Invalid media filter")

    database = connect(directory)
    try:
        _folder(database, parent_id)
        current = database.execute(
            "SELECT id, name, parent_id, revision FROM logical_folders WHERE id=? AND archived=0",
            (parent_id,),
        ).fetchone() if parent_id else None

        if media_exts is None:
            folder_rows = database.execute(
                """SELECT id, name, parent_id, revision,
                          (SELECT count(*) FROM logical_folders child
                           WHERE child.parent_id=f.id AND child.archived=0)
                          + (SELECT count(*) FROM logical_entries entry
                             WHERE entry.folder_id=f.id AND entry.archived=0) AS item_count
                   FROM logical_folders f
                   WHERE archived=0 AND ((parent_id IS NULL AND ? IS NULL) OR parent_id=?)
                   ORDER BY name COLLATE NOCASE""",
                (parent_id, parent_id),
            ).fetchall()
            entry_rows = database.execute(
                """SELECT id, source_path, display_name AS name, picture_id, sha256, status, error, revision
                   FROM logical_entries
                   WHERE archived=0 AND ((folder_id IS NULL AND ? IS NULL) OR folder_id=?)
                   ORDER BY display_name COLLATE NOCASE""",
                (parent_id, parent_id),
            ).fetchall()
            return {
                "folder": dict(current) if current else None,
                "folders": [dict(row) | {"type": "dir"} for row in folder_rows],
                "entries": [dict(row) | {
                    "type": "file",
                    "ext": Path(row["source_path"]).suffix.lower().lstrip("."),
                    "path": row["source_path"],
                } for row in entry_rows],
            }

        all_folders = [
            dict(row) for row in database.execute(
                "SELECT id, name, parent_id, revision FROM logical_folders WHERE archived=0 ORDER BY name COLLATE NOCASE"
            )
        ]
        matching_entries = [
            dict(row) | {
                "type": "file",
                "ext": Path(row["source_path"]).suffix.lower().lstrip("."),
                "path": row["source_path"],
            }
            for row in database.execute(
                """SELECT id, source_path, display_name AS name, picture_id, sha256, status, error, revision, folder_id
                   FROM logical_entries
                   WHERE archived=0
                   ORDER BY display_name COLLATE NOCASE"""
            )
            if Path(row["source_path"]).suffix.lower() in media_exts
        ]
        parent_by_id = {row["id"]: row["parent_id"] for row in all_folders}
        direct_counts = {}
        non_empty_folders = set()
        for entry in matching_entries:
            fid = entry["folder_id"]
            if fid is not None:
                direct_counts[fid] = direct_counts.get(fid, 0) + 1
            cursor = fid
            while cursor and cursor not in non_empty_folders:
                non_empty_folders.add(cursor)
                cursor = parent_by_id.get(cursor)

        child_folder_counts = {}
        for folder in all_folders:
            if folder["id"] in non_empty_folders and folder["parent_id"] is not None:
                pid = folder["parent_id"]
                child_folder_counts[pid] = child_folder_counts.get(pid, 0) + 1

        folders = [
            folder | {"type": "dir", "item_count": direct_counts.get(folder["id"], 0) + child_folder_counts.get(folder["id"], 0)}
            for folder in all_folders
            if folder["parent_id"] == parent_id and folder["id"] in non_empty_folders
        ]
        entries = [
            {key: value for key, value in entry.items() if key != "folder_id"}
            for entry in matching_entries
            if entry["folder_id"] == parent_id
        ]
        return {
            "folder": dict(current) if current else None,
            "folders": folders,
            "entries": entries,
        }
    finally:
        database.close()


def folder_tree(directory):
    database = connect(directory)
    try:
        return [dict(row) for row in database.execute(
            """SELECT id, parent_id, name
               FROM logical_folders WHERE archived=0
               ORDER BY parent_id, name COLLATE NOCASE"""
        )]
    finally:
        database.close()


def create_folder(directory, name, parent_id=None):
    database = connect(directory)
    try:
        name = _label(name, 120)
        _folder(database, parent_id)
        _assert_sibling_name(database, parent_id, name)
        folder_id = uuid.uuid4().hex
        database.execute(
            "INSERT INTO logical_folders (id, parent_id, name, user_named) VALUES (?, ?, ?, 1)",
            (folder_id, parent_id, name),
        )
        database.commit()
        return dict(database.execute("SELECT * FROM logical_folders WHERE id=?", (folder_id,)).fetchone())
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()


def rename_folder(directory, folder_id, name):
    database = connect(directory)
    try:
        folder = _folder(database, folder_id)
        name = _label(name, 120)
        _assert_sibling_name(database, folder["parent_id"], name, folder_id)
        result = database.execute(
            """UPDATE logical_folders SET name=?, user_named=1, revision=revision+1,
               updated=CURRENT_TIMESTAMP WHERE id=? AND archived=0""",
            (name, folder_id),
        )
        if not result.rowcount:
            raise ValueError("Folder not found")
        database.commit()
        return dict(database.execute("SELECT * FROM logical_folders WHERE id=?", (folder_id,)).fetchone())
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()


def move_folder(directory, folder_id, parent_id=None):
    database = connect(directory)
    try:
        folder = _folder(database, folder_id)
        _folder(database, parent_id)
        cursor = parent_id
        while cursor:
            if cursor == folder_id:
                raise ValueError("A folder cannot be moved inside itself")
            cursor_row = database.execute(
                "SELECT parent_id FROM logical_folders WHERE id=? AND archived=0", (cursor,)
            ).fetchone()
            if cursor_row is None:
                break
            cursor = cursor_row["parent_id"]
        _assert_sibling_name(database, parent_id, folder["name"], folder_id)
        database.execute(
            """UPDATE logical_folders SET parent_id=?, revision=revision+1,
               updated=CURRENT_TIMESTAMP WHERE id=? AND archived=0""",
            (parent_id, folder_id),
        )
        database.commit()
        return dict(database.execute("SELECT * FROM logical_folders WHERE id=?", (folder_id,)).fetchone())
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()


def archive_folder(directory, folder_id):
    database = connect(directory)
    try:
        folder = _folder(database, folder_id)
        parent_id = folder["parent_id"]
        for child in database.execute(
            "SELECT name FROM logical_folders WHERE parent_id=? AND archived=0", (folder_id,)
        ):
            _assert_sibling_name(database, parent_id, child["name"])
        database.execute(
            """UPDATE logical_folders SET parent_id=?, revision=revision+1,
               updated=CURRENT_TIMESTAMP
               WHERE parent_id=? AND archived=0""",
            (parent_id, folder_id),
        )
        database.execute(
            """UPDATE logical_entries SET folder_id=?, user_moved=1, revision=revision+1,
               updated=CURRENT_TIMESTAMP
               WHERE folder_id=? AND archived=0""",
            (parent_id, folder_id),
        )
        database.execute(
            "UPDATE logical_folders SET archived=1, revision=revision+1, updated=CURRENT_TIMESTAMP WHERE id=?",
            (folder_id,),
        )
        database.commit()
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()


def entry_by_id(database, entry_id):
    if not _valid_id(entry_id):
        raise ValueError("Invalid entry")
    row = database.execute(
        "SELECT * FROM logical_entries WHERE id=? AND archived=0", (entry_id,)
    ).fetchone()
    if row is None:
        raise ValueError("File not found")
    return row


def rename_entry(directory, entry_id, name):
    database = connect(directory)
    try:
        entry_by_id(database, entry_id)
        name = _label(name)
        database.execute(
            """UPDATE logical_entries SET display_name=?, user_named=1, revision=revision+1,
               updated=CURRENT_TIMESTAMP WHERE id=?""",
            (name, entry_id),
        )
        database.commit()
        return dict(database.execute("SELECT * FROM logical_entries WHERE id=?", (entry_id,)).fetchone())
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()


def move_entry(directory, entry_id, folder_id):
    database = connect(directory)
    try:
        entry_by_id(database, entry_id)
        _folder(database, folder_id)
        database.execute(
            """UPDATE logical_entries SET folder_id=?, user_moved=1, revision=revision+1,
               updated=CURRENT_TIMESTAMP WHERE id=?""",
            (folder_id, entry_id),
        )
        database.commit()
        return dict(database.execute("SELECT * FROM logical_entries WHERE id=?", (entry_id,)).fetchone())
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()


def archive_entry(directory, entry_id):
    database = connect(directory)
    try:
        entry_by_id(database, entry_id)
        database.execute(
            "UPDATE logical_entries SET archived=1, revision=revision+1, updated=CURRENT_TIMESTAMP WHERE id=?",
            (entry_id,),
        )
        database.commit()
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()


def assign_source(directory, source_path, folder_id=None, name=None):
    database = connect(directory)
    try:
        source_path = str(source_path)
        _folder(database, folder_id)
        display_name = _label(name or Path(source_path).name)
        row = database.execute(
            "SELECT * FROM logical_entries WHERE source_path=?", (source_path,)
        ).fetchone()
        if row:
            database.execute(
                """UPDATE logical_entries SET display_name=?, folder_id=?, archived=0,
                   user_named=?, user_moved=1, revision=revision+1, updated=CURRENT_TIMESTAMP
                   WHERE id=?""",
                (display_name if name is not None else row["display_name"], folder_id,
                 int(name is not None or row["user_named"]), row["id"]),
            )
            entry_id = row["id"]
        else:
            entry_id = uuid.uuid4().hex
            database.execute(
                """INSERT INTO logical_entries
                   (id, source_path, display_name, folder_id, user_named, user_moved, status)
                   VALUES (?, ?, ?, ?, ?, 1, 'pending')""",
                (entry_id, source_path, display_name, folder_id, int(name is not None)),
            )
        database.commit()
        return dict(database.execute("SELECT * FROM logical_entries WHERE id=?", (entry_id,)).fetchone())
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()


def restore_source(directory, source_path):
    database = connect(directory)
    try:
        database.execute(
            "UPDATE logical_entries SET archived=0, revision=revision+1, updated=CURRENT_TIMESTAMP WHERE source_path=?",
            (str(source_path),),
        )
        database.commit()
    finally:
        database.close()


def removed(directory, workspace):
    database = connect(directory)
    try:
        workspace = workspace.resolve()
        return {
            "folders": [dict(row) for row in database.execute(
                "SELECT id, name, parent_id FROM logical_folders WHERE archived=1 ORDER BY updated DESC"
            )],
            "entries": [
                dict(row) for row in database.execute(
                    """SELECT id, source_path, display_name AS name, folder_id
                       FROM logical_entries WHERE archived=1 ORDER BY updated DESC"""
                )
                if (workspace / row["source_path"]).is_file()
            ],
        }
    finally:
        database.close()


def restore_folder(directory, folder_id):
    database = connect(directory)
    try:
        folder = database.execute(
            "SELECT * FROM logical_folders WHERE id=? AND archived=1", (folder_id,)
        ).fetchone()
        if folder is None:
            raise ValueError("Folder not found")
        parent_id = folder["parent_id"]
        parent = database.execute(
            "SELECT 1 FROM logical_folders WHERE id=? AND archived=0", (parent_id,)
        ).fetchone() if parent_id else None
        if parent_id and parent is None:
            parent_id = None
        _assert_sibling_name(database, parent_id, folder["name"])
        database.execute(
            """UPDATE logical_folders SET parent_id=?, archived=0, revision=revision+1,
               updated=CURRENT_TIMESTAMP WHERE id=?""",
            (parent_id, folder_id),
        )
        database.commit()
        return dict(database.execute("SELECT * FROM logical_folders WHERE id=?", (folder_id,)).fetchone())
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()


def restore_entry(directory, entry_id, workspace):
    database = connect(directory)
    try:
        entry = database.execute(
            "SELECT * FROM logical_entries WHERE id=? AND archived=1", (entry_id,)
        ).fetchone()
        if entry is None:
            raise ValueError("File not found")
        root = Path(workspace).resolve()
        source = root / entry["source_path"]
        if (not source.resolve().is_relative_to(root) or source.is_symlink()
                or not source.resolve().is_file()):
            raise ValueError("Uploaded file is unavailable")
        folder_id = entry["folder_id"]
        folder = database.execute(
            "SELECT 1 FROM logical_folders WHERE id=? AND archived=0", (folder_id,)
        ).fetchone() if folder_id else None
        if folder_id and folder is None:
            folder_id = None
        database.execute(
            """UPDATE logical_entries SET folder_id=?, archived=0, revision=revision+1,
               updated=CURRENT_TIMESTAMP WHERE id=?""",
            (folder_id, entry_id),
        )
        database.commit()
        return dict(database.execute("SELECT * FROM logical_entries WHERE id=?", (entry_id,)).fetchone())
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()


def update_picture_labels(directory, picture_id, name, folder_name):
    database = connect(directory)
    try:
        folder = _ai_folder(database, folder_name)
        rows = database.execute(
            "SELECT id FROM logical_entries WHERE picture_id=? AND archived=0", (picture_id,)
        ).fetchall()
        for row in rows:
            database.execute(
                """UPDATE logical_entries
                   SET display_name=?, folder_id=?, user_named=1, user_moved=1,
                       suggested_folder_id=?, revision=revision+1, updated=CURRENT_TIMESTAMP
                   WHERE id=?""",
                (name, folder["id"] if folder else None,
                 folder["id"] if folder else None, row["id"]),
            )
        database.commit()
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()
