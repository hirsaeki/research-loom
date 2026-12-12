"""単章・部分原稿DOCXエクスポートスクリプトの単体テスト。"""

from __future__ import annotations

import struct
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from xml.etree import ElementTree as ET

from scripts.export_chapter_docx import W_NS, export_chapter_docx, optimize_table_widths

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
                        "| **A** | 説明テキスト[^fn2] |",
                        "",
                        "注：これは表注である。",
                        "",
                        "## 脚注",
                        "",
                        "[^fn1]: *Sample Source (2026). https://example.com/report",
                        "[^fn2]: Table source",
                    ]
                ),
                encoding="utf-8",
            )
            out_docx = root / "out.docx"
            summary = export_chapter_docx(md_path, out_docx)

            self.assertEqual(summary["tables"], 1)
            self.assertEqual(summary["images"], 1)
            self.assertEqual(summary["footnotes"], 2)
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
            self.assertEqual(fn_refs, ["1", "2"])
            self.assertEqual(fn_defs, ["1", "2"])
            self.assertIsNotNone(doc_xml.find(f".//{{{W_NS}}}tc//{{{W_NS}}}footnoteReference"))
            self.assertNotIn("[^fn", all_text)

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

    def test_applies_nested_docx_layout_depth_indent_and_consecutive_exhibit_gap(self) -> None:
        spec_path = (
            Path(__file__).resolve().parents[2]
            / "profiles/publication/misco/1.6.0/resources/publication-formal-spec.json"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "media"
            media.mkdir()
            (media / "fig.png").write_bytes(_minimal_png_bytes())

            md_path = root / "ch.md"
            md_path.write_text(
                "\n".join(
                    [
                        "# 第6章　テスト",
                        "",
                        "## ６－１　節見出し",
                        "",
                        "### （１）　項見出し",
                        "",
                        "項配下の本文段落である。",
                        "",
                        "![図](media/fig.png)",
                        "図6-1　テスト図",
                        "出典：本研究会作成",
                        "",
                        "表6-1　テスト表",
                        "出典：本研究会作成",
                        "",
                        "| 列1 | 列2 |",
                        "| --- | --- |",
                        "| A | B |",
                    ]
                ),
                encoding="utf-8",
            )
            out_docx = root / "out.docx"
            export_chapter_docx(md_path, out_docx, layout_spec=spec_path)

            with zipfile.ZipFile(out_docx, "r") as zf:
                doc_xml = ET.fromstring(zf.read("word/document.xml"))
                styles_xml = ET.fromstring(zf.read("word/styles.xml"))

            # 40×40グリッド・上30mm/他25mm余白・脚注eachPageを確認
            sect_pr = doc_xml.find(f".//{{{W_NS}}}sectPr")
            self.assertIsNotNone(sect_pr)
            assert sect_pr is not None
            grid = sect_pr.find(f"{{{W_NS}}}docGrid")
            self.assertIsNotNone(grid)
            assert grid is not None
            self.assertEqual(grid.attrib.get(f"{{{W_NS}}}linePitch"), "342")
            self.assertEqual(grid.attrib.get(f"{{{W_NS}}}charSpace"), "3430")
            mar = sect_pr.find(f"{{{W_NS}}}pgMar")
            self.assertIsNotNone(mar)
            assert mar is not None
            self.assertEqual(mar.attrib.get(f"{{{W_NS}}}top"), "1701")
            fn_restart = sect_pr.find(f"{{{W_NS}}}footnotePr/{{{W_NS}}}numRestart")
            self.assertIsNotNone(fn_restart)
            assert fn_restart is not None
            self.assertEqual(fn_restart.attrib.get(f"{{{W_NS}}}val"), "eachPage")

            # 本文フォントがＭＳ 明朝であること
            normal_fonts = styles_xml.find(
                f".//{{{W_NS}}}style[@{{{W_NS}}}styleId='Normal']/{{{W_NS}}}rPr/{{{W_NS}}}rFonts"
            )
            self.assertIsNotNone(normal_fonts)
            assert normal_fonts is not None
            self.assertEqual(normal_fonts.attrib.get(f"{{{W_NS}}}eastAsia"), "ＭＳ 明朝")

            # 項見出し配下の本文が左1字＋先頭1字下げになっていること、図6-1出典と表6-1表題の間に空行があること
            body = doc_xml.find(f"{{{W_NS}}}body")
            assert body is not None
            elems = list(body)
            texts = ["".join(t.text or "" for t in el.iter(f"{{{W_NS}}}t")).strip() for el in elems]
            h3_body_idx = texts.index("項配下の本文段落である。")
            ind = elems[h3_body_idx].find(f"{{{W_NS}}}pPr/{{{W_NS}}}ind")
            self.assertIsNotNone(ind)
            assert ind is not None
            self.assertEqual(ind.attrib.get(f"{{{W_NS}}}left"), "227")
            self.assertEqual(ind.attrib.get(f"{{{W_NS}}}firstLine"), "227")

            fig_src_idx = texts.index("図6-1　テスト図") + 1
            tbl_cap_idx = texts.index("表6-1　テスト表")
            self.assertEqual(tbl_cap_idx, fig_src_idx + 2)
            self.assertEqual(texts[fig_src_idx + 1], "")

    def test_rejects_undefined_footnote_reference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            md_path = root / "bad.md"
            md_path.write_text("# 第1章\n\n未定義の脚注[^fn99]。\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                export_chapter_docx(md_path, root / "out.docx")

    def test_wide_table_fits_text_area(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md = Path(tmp) / "chapter.md"
            out = md.with_suffix(".docx")
            md.write_text(
                "| A " * 15 + "|\n" + "| --- " * 15 + "|\n" + "| B " * 15 + "|", encoding="utf-8"
            )
            export_chapter_docx(md, out)
            with zipfile.ZipFile(out) as archive:
                doc = ET.fromstring(archive.read("word/document.xml"))
            widths = [int(c.attrib[f"{{{W_NS}}}w"]) for c in doc.iter(f"{{{W_NS}}}gridCol")]
            self.assertEqual(len(widths), 15)
            self.assertGreater(min(widths), 0)
            self.assertEqual(sum(widths), 11906 - 2 * 1418)
            with self.assertRaisesRegex(ValueError, "表を分割"):
                optimize_table_widths(out.read_bytes(), 14)

    def test_image_requires_allowed_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            md = root / "input" / "chapter.md"
            md.parent.mkdir()
            out = md.with_suffix(".docx")
            (root / "sample.png").write_bytes(_minimal_png_bytes())
            md.write_text("![図](../sample.png)", encoding="utf-8")
            with self.assertRaises(FileNotFoundError):
                export_chapter_docx(md, out)
            self.assertFalse(out.exists())
            self.assertEqual(export_chapter_docx(md, out, media_dir=root)["images"], 1)


if __name__ == "__main__":
    unittest.main()
