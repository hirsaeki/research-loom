"""単章・部分原稿DOCXエクスポートスクリプトの単体テスト。"""

from __future__ import annotations

import struct
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from xml.etree import ElementTree as ET

from scripts.export_chapter_docx import W_NS, export_chapter_docx

CI_WINDOWS = True


def _minimal_png_bytes(width: int = 8, height: int = 4) -> bytes:
    """テスト用の最小PNGバイナリを生成する。"""

    def _chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\xff\xff\xff" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw))
        + _chunk(b"IEND", b"")
    )


class ExportChapterDocxTest(unittest.TestCase):
    """scripts.export_chapter_docx の変換・検証・エラー処理を検証する。"""

    def test_exports_bold_table_figure_and_deduplicated_footnotes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "media"
            media.mkdir()
            (media / "sample.png").write_bytes(_minimal_png_bytes())

            md_path = root / "chapter.md"
            md_path.write_text(
                "\n".join(
                    [
                        "# 第6章　テスト章",
                        "",
                        "本文に**太字の強調**と脚注*[^fn1]を含める。再参照[^fn1]は重複しない。",
                        "",
                        "- **箇条書き見出し**：詳細説明。",
                        "",
                        "## 6-1　図表のテスト",
                        "",
                        "![図](media/sample.png)",
                        "図6-1　サンプル図",
                        "出典：本研究会作成",
                        "",
                        "表6-1　サンプル表",
                        "出典：本研究会作成",
                        "",
                        "| 項目 | 内容 |",
                        "| --- | --- |",
                        "| **A** | 説明テキスト |",
                        "",
                        "注：これは表注である。",
                        "",
                        "## 脚注",
                        "",
                        "[^fn1]: *Sample Source (2026). https://example.com/report",
                    ]
                ),
                encoding="utf-8",
            )
            out_docx = root / "out.docx"
            summary = export_chapter_docx(md_path, out_docx)

            self.assertEqual(summary["tables"], 1)
            self.assertEqual(summary["images"], 1)
            self.assertEqual(summary["footnotes"], 1)
            self.assertGreaterEqual(summary["bold_runs"], 2)
            self.assertTrue(out_docx.is_file())

            with zipfile.ZipFile(out_docx, "r") as zf:
                doc_xml = ET.fromstring(zf.read("word/document.xml"))
                fn_xml = ET.fromstring(zf.read("word/footnotes.xml"))

            all_text = "".join(t.text or "" for t in doc_xml.iter(f"{{{W_NS}}}t"))
            self.assertNotIn("**", all_text)
            self.assertIn("太字の強調", all_text)

            fn_refs = [
                el.attrib.get(f"{{{W_NS}}}id")
                for el in doc_xml.iter(f"{{{W_NS}}}footnoteReference")
                if int(el.attrib.get(f"{{{W_NS}}}id", "0")) > 0
            ]
            fn_defs = [
                el.attrib.get(f"{{{W_NS}}}id")
                for el in fn_xml.findall(f"{{{W_NS}}}footnote")
                if int(el.attrib.get(f"{{{W_NS}}}id", "0")) > 0
            ]
            self.assertEqual(fn_refs, ["1"])
            self.assertEqual(fn_defs, ["1"])

            tbl = doc_xml.find(f".//{{{W_NS}}}tbl")
            self.assertIsNotNone(tbl)
            assert tbl is not None
            layout_el = tbl.find(f"{{{W_NS}}}tblPr/{{{W_NS}}}tblLayout")
            self.assertIsNotNone(layout_el)
            assert layout_el is not None
            self.assertEqual(layout_el.attrib.get(f"{{{W_NS}}}type"), "fixed")

            # 既存ファイルの上書き保護を確認
            with self.assertRaises(FileExistsError):
                export_chapter_docx(md_path, out_docx)

    def test_rejects_undefined_footnote_reference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            md_path = root / "bad.md"
            md_path.write_text("# 第1章\n\n未定義の脚注[^fn99]。\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                export_chapter_docx(md_path, root / "out.docx")


if __name__ == "__main__":
    unittest.main()
