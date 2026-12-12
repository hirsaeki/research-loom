"""User-facing directories, independent of the durable workspace binding."""

from __future__ import annotations

import hashlib
import json
import shutil
import stat
from pathlib import Path
from typing import Any

from plugins.local_workspace_layout import LocalWorkspaceError, assert_safe_workspace_root

ROLES = {
    "intake": "Drop external originals here. Keep registered originals unchanged.",
    "work": "Editable drafts, research notes and conversions.",
    "deliverables": "Files for submission and sharing.",
}


def legacy_destination(name: str) -> str | None:
    name = name.casefold()
    if name == "publication":
        return "deliverables"
    if name == "working" or name.startswith("chapters"):
        return "work"
    return None


def check_path(path: Path, *, directory: bool, optional: bool = False) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        if optional:
            return False
        raise
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not expected(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError(f"Expected plain {'directory' if directory else 'file'} at {path}")
    return True


def layout_warnings(root: Path) -> list[dict[str, str]]:
    messages = []
    for name in ROLES:
        path = root / name
        try:
            if not check_path(path, directory=True, optional=True):
                messages.append(f"Missing optional directory {name}/")
            elif name == "intake":
                for entry in sorted(path.iterdir()):
                    dest = legacy_destination(entry.name)
                    if dest and entry.is_dir():
                        messages.append(
                            f"Legacy intake/{entry.name}/ retained. Use {dest}/ for new files."
                        )
        except (OSError, ValueError):
            messages.append(f"Cannot safely inspect {name}/")
    return [{"code": "WORKSPACE-LAYOUT-001", "message": m} for m in messages]


def file_digest(path: Path) -> str:
    check_path(path, directory=False)
    with path.open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def deliver_release(root: Path, release_id: str, filename: str, payload: bytes) -> dict[str, Any]:
    folder = root / "deliverables"
    try:
        if not check_path(folder, directory=True, optional=True):
            folder.mkdir()
        output = folder / f"{release_id}-{filename}"
        if not check_path(output, directory=False, optional=True):
            with output.open("xb") as stream:
                stream.write(payload)
        if file_digest(output) != "sha256:" + hashlib.sha256(payload).hexdigest():
            raise ValueError(f"Conflicting delivery copy at {output}")
        return {"delivery_path": str(output)}
    except (ValueError, OSError) as exc:
        return {
            "warnings": [
                {
                    "code": "PUBLICATION-DELIVERY-001",
                    "message": f"Delivery copy unavailable. Preserve conflicting files and retry release. {exc}",
                }
            ]
        }


def _plan(root: Path) -> list[dict[str, str]]:
    intake = root / "intake"
    for name in ROLES:
        check_path(root / name, directory=True, optional=True)
    rows = []
    if intake.exists():
        for folder in sorted(intake.iterdir()):
            dest = legacy_destination(folder.name)
            if not dest or stat.S_ISREG(folder.lstat().st_mode):
                continue
            check_path(folder, directory=True)

            def fail(error: OSError) -> None:
                raise error

            for parent, dirs, files in folder.walk(on_error=fail):
                for child in dirs:
                    check_path(parent / child, directory=True)
                for name in files:
                    source = parent / name
                    target = Path(dest) / "legacy-intake" / source.relative_to(intake)
                    rows.append(
                        {
                            "source": source.relative_to(root).as_posix(),
                            "copy": target.as_posix(),
                            "digest": file_digest(source),
                        }
                    )
    return sorted(rows, key=lambda row: row["source"])


def migrate_layout(workspace: str, *, apply: bool) -> dict[str, Any]:
    """Offline, copy-only migration. Never interpret a user-edited manifest as instructions."""
    from .workspace import LocalWorkspace

    root = assert_safe_workspace_root(Path(workspace))
    health = LocalWorkspace.doctor(root)
    if health["status"] != "OK":
        return dict(health)
    try:
        rows = _plan(root)
        bundles = sorted({Path(row["copy"]).parts[0] for row in rows})
        for name in bundles:
            target = root / name / "legacy-intake"
            if check_path(target, directory=True, optional=True):
                raise FileExistsError(
                    f"Preserve or archive existing directory {target} before retrying"
                )
        if apply:
            for name in ROLES:
                (root / name).mkdir(exist_ok=True)
            for name in bundles:
                bundle = root / name / "legacy-intake"
                bundle.mkdir()
                entries = [r for r in rows if Path(r["copy"]).parts[0] == name]
                with (bundle / "provenance.json").open("x", encoding="utf-8") as out:
                    json.dump(entries, out, indent=2, ensure_ascii=False)
                for row in entries:
                    source, target = root / row["source"], root / row["copy"]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with source.open("rb") as src, target.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
                    if file_digest(target) != row["digest"] or file_digest(source) != row["digest"]:
                        raise ValueError(f"Changed content for {source}")
        return {
            "status": "COPIED" if apply else "DRY_RUN",
            "directories": list(ROLES),
            "files": rows,
        }
    except (OSError, ValueError) as exc:
        raise LocalWorkspaceError(
            "WORKSPACE-MIGRATION-001",
            f"{exc}. Originals unchanged. Archive only newly created legacy-intake directories before retrying.",
        ) from exc
