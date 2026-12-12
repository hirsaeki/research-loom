from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from plugins.local_application import LocalApplicationFacade
from plugins.local_application.workspace.user_layout import migrate_layout
from plugins.local_workspace_layout import LocalWorkspaceError
from scripts.export_chapter_docx import main
from tests.runtime.test_issue91_external_material_content import _cli
from tests.runtime.test_research_question_review import _workspace


class WorkspaceLayoutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = _workspace(Path(temp.name))
        self.intake = self.root / "intake"

    def test_drop_scan_preserves_originals_and_skips_legacy_and_staging(self):
        for name in ("intake", "work", "deliverables", ".research-loom"):
            self.assertTrue((self.root / name).is_dir())
        for name in ("chat", "working", "chapters-revised", "publication", "material-sources"):
            (self.intake / name).mkdir()
            (self.intake / name / "skip").write_bytes(b"skip")
        original = self.intake / "report.pdf"
        original.write_bytes(b"original")
        with LocalApplicationFacade.open_workspace(self.root) as facade:
            result = facade.scan_project_inputs()
            self.assertEqual(result["status"], "OK")
            (item,) = result["registered"]
            self.assertEqual(Path(item["source_path"]), Path("intake/report.pdf"))
            self.assertEqual(
                item["content_digest"], "sha256:" + hashlib.sha256(b"original").hexdigest()
            )
            self.assertEqual(
                facade.scan_project_inputs()["reused"][0]["input_id"], item["input_id"]
            )
            self.assertEqual(original.read_bytes(), b"original")

    def test_legacy_copy_retains_pins_and_can_be_archived(self):
        for name in ("work", "deliverables"):
            (self.root / name).rmdir()
        for name in ("working", "chapters-author-revised", "publication"):
            (self.intake / name).mkdir()
            (self.intake / name / "draft").write_bytes(name.encode())
        with LocalApplicationFacade.open_workspace(self.root) as facade:
            snapshot = facade.resume_context()["research_state"]["snapshot"]
            pinned = facade.register_project_input(
                {
                    "file": "intake/working/draft",
                    "role": "other",
                    "expected_snapshot_id": snapshot["snapshot_id"],
                    "expected_snapshot_digest": snapshot["content_digest"],
                }
            )["project_input"]
        doctor = LocalApplicationFacade.doctor_workspace(self.root)
        self.assertEqual(doctor["status"], "OK")
        self.assertEqual(len(doctor["warnings"]), 5)
        plan = migrate_layout(str(self.root), apply=False)
        self.assertFalse((self.root / "work").exists())
        self.assertEqual(len(plan["files"]), 3)
        self.assertEqual(migrate_layout(str(self.root), apply=True)["files"], plan["files"])
        for row in plan["files"]:
            self.assertEqual(
                (self.root / row["copy"]).read_bytes(), (self.root / row["source"]).read_bytes()
            )
        copy = self.root / "work/legacy-intake/working/draft"
        self.assertIn(
            pinned["content_digest"],
            (copy.parents[1] / "provenance.json").read_text(encoding="utf-8"),
        )
        self.assertTrue((self.root / "deliverables/legacy-intake/publication/draft").is_file())
        copy.write_bytes(b"edits")
        with self.assertRaises(LocalWorkspaceError):
            migrate_layout(str(self.root), apply=True)
        self.assertEqual(copy.read_bytes(), b"edits")
        for name in ("work", "deliverables"):
            (self.root / name / "legacy-intake").rename(self.root.parent / name)
            (self.root / name).rmdir()
        with LocalApplicationFacade.open_workspace(self.root) as facade:
            self.assertEqual(facade.list_project_inputs()["project_inputs"], [pinned])
            facade.show_project_input(pinned["input_id"])

    def test_cli_defaults_to_dry_run_and_partial_copies_are_recoverable(self):
        folder = self.intake / "working"
        folder.mkdir()
        source = folder / "memo"
        source.write_bytes(b"notes")
        command, result = _cli("migrate-layout", "--workspace", str(self.root), "--json")
        self.assertEqual(command.returncode, 0, command.stdout)
        self.assertEqual(result["status"], "DRY_RUN")
        bundle = self.root / "work/legacy-intake"
        self.assertFalse(bundle.exists())
        with patch("shutil.copyfileobj", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(LocalWorkspaceError, "interrupted"):
                migrate_layout(str(self.root), apply=True)
        self.assertEqual(source.read_bytes(), b"notes")
        self.assertTrue((bundle / "provenance.json").is_file())
        bundle.rename(self.root.parent / "partial")
        self.assertEqual(migrate_layout(str(self.root), apply=True)["status"], "COPIED")

    def test_default_chapter_path_and_explicit_override(self):
        source = self.root / "work/chapter.md"
        with patch("scripts.export_chapter_docx.export_chapter_docx", return_value={}) as export:
            main(["--input", str(source)])
            self.assertEqual(export.call_args.args[1], self.root / "deliverables/chapter.docx")
            main(["--input", str(source), "--output", "custom.docx"])
            self.assertEqual(export.call_args.args[1], Path("custom.docx"))
