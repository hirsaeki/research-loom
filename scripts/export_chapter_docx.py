"""単章または部分原稿のMarkdownをWordコピペ用DOCXへ変換するユーティリティ。

見出し・本文（**太字**保持）・表（最適列幅・出典・注記）・図（画像埋込・出典）・
Wordネイティブ脚注（[^fnN]形式）を1コマンドでDOCX化し、共同作業中のWord文書へ
そのまま貼り付けられる形で出力する。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import struct
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.local_application.publication import publication_docx  # noqa: E402

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

_TABLE_CAPTION_RE = re.compile(r"^表[0-9A-Za-z０-９]+[-－][0-9０-９]+")
_FIG_CAPTION_RE = re.compile(r"^図[0-9A-Za-z０-９]+[-－][0-9０-９]+")
_MD_IMAGE_RE = re.compile(r"^!\[(?P<alt>[^\]]*)\]\((?P<src>[^)]+)\)$")
_FN_DEF_RE = re.compile(r"(?m)^\[\^(?P<key>[^\]]+)\]:\s*(?P<text>.+)$")
_FN_REF_RE = re.compile(r"\*?\[\^(?P<key>[^\]]+)\]")


def _png_dimensions(data: bytes) -> tuple[int, int]:
    """PNGバイナリから幅と高さ（px）を取得する。"""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("PNG形式ではない画像が指定されました。")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def _clean_inline_keep_bold(text: str) -> str:
    """**太字**は保持しつつ、URL山括弧と単独斜体のみ整形する。"""
    cleaned = re.sub(r"<(https?://[^>]+)>", r"\1", text)
    cleaned = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", cleaned)
    return cleaned.strip()


def _parse_md_table(lines: list[str]) -> list[list[str]]:
    """Markdownパイプ表を行リストへ変換する。"""
    rows: list[list[str]] = []
    for idx, line in enumerate(lines):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if idx == 1 and all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells):
            continue
        rows.append(cells)
    if not rows:
        raise ValueError("空のMarkdown表が検出されました。")
    col_count = max(len(r) for r in rows)
    return [r + [""] * (col_count - len(r)) for r in rows]


def _visual_len(text: str) -> float:
    """全角1.0・半角0.55換算で表示幅の重みを見積もる。"""
    total = 0.0
    for ch in text:
        total += 0.55 if ord(ch) < 128 else 1.0
    return total


def optimize_table_widths(docx_raw: bytes, content_width_twips: int) -> bytes:
    """DOCX内の全表に対し、文字量に応じた重み付き固定列幅を適用する。"""
    ET.register_namespace("w", W_NS)
    ET.register_namespace("r", R_NS)
    with zipfile.ZipFile(io.BytesIO(docx_raw), "r") as zin:
        files = {name: zin.read(name) for name in zin.namelist()}

    doc_xml = ET.fromstring(files["word/document.xml"])
    for tbl in doc_xml.iter(f"{{{W_NS}}}tbl"):
        trs = tbl.findall(f"{{{W_NS}}}tr")
        if not trs:
            continue
        col_count = max(len(tr.findall(f"{{{W_NS}}}tc")) for tr in trs)
        if col_count <= 0:
            continue
        if col_count > content_width_twips:
            raise ValueError(
                f"本文幅 {content_width_twips} twip に {col_count} 列を配置できません。"
                "原稿の表を分割するか、本文幅を広げて再出力してください。"
            )

        weights: list[float] = []
        for col_idx in range(col_count):
            lens: list[float] = []
            for tr in trs:
                tcs = tr.findall(f"{{{W_NS}}}tc")
                if col_idx < len(tcs):
                    txt = "".join(t.text or "" for t in tcs[col_idx].iter(f"{{{W_NS}}}t")).strip()
                    lens.append(_visual_len(txt))
            if not lens:
                weights.append(4.0)
            else:
                lens_sorted = sorted(lens)
                p80 = lens_sorted[min(len(lens_sorted) - 1, int(len(lens_sorted) * 0.8))]
                weights.append(max(4.0, (p80**0.65) + 1.5))

        weight_sum = sum(weights)
        min_col = min(max(720, int(content_width_twips * 0.07)), content_width_twips // col_count)
        remaining = content_width_twips - col_count * min_col
        col_widths = [min_col + int(remaining * w / weight_sum) for w in weights]
        diff = content_width_twips - sum(col_widths)
        widest = max(range(col_count), key=lambda idx: col_widths[idx])
        col_widths[widest] += diff

        tbl_pr = tbl.find(f"{{{W_NS}}}tblPr")
        if tbl_pr is None:
            tbl_pr = ET.Element(f"{{{W_NS}}}tblPr")
            tbl.insert(0, tbl_pr)
        for tag in ("tblW", "tblLayout"):
            old = tbl_pr.find(f"{{{W_NS}}}{tag}")
            if old is not None:
                tbl_pr.remove(old)
        ET.SubElement(
            tbl_pr,
            f"{{{W_NS}}}tblW",
            {f"{{{W_NS}}}w": str(content_width_twips), f"{{{W_NS}}}type": "dxa"},
        )
        ET.SubElement(tbl_pr, f"{{{W_NS}}}tblLayout", {f"{{{W_NS}}}type": "fixed"})

        old_grid = tbl.find(f"{{{W_NS}}}tblGrid")
        if old_grid is not None:
            tbl.remove(old_grid)
        new_grid = ET.Element(f"{{{W_NS}}}tblGrid")
        for width in col_widths:
            ET.SubElement(new_grid, f"{{{W_NS}}}gridCol", {f"{{{W_NS}}}w": str(width)})
        pr_pos = list(tbl).index(tbl_pr)
        tbl.insert(pr_pos + 1, new_grid)

        for tr in trs:
            for col_idx, tc in enumerate(tr.findall(f"{{{W_NS}}}tc")):
                if col_idx >= col_count:
                    break
                tc_pr = tc.find(f"{{{W_NS}}}tcPr")
                if tc_pr is None:
                    tc_pr = ET.Element(f"{{{W_NS}}}tcPr")
                    tc.insert(0, tc_pr)
                old_w = tc_pr.find(f"{{{W_NS}}}tcW")
                if old_w is not None:
                    tc_pr.remove(old_w)
                ET.SubElement(
                    tc_pr,
                    f"{{{W_NS}}}tcW",
                    {f"{{{W_NS}}}w": str(col_widths[col_idx]), f"{{{W_NS}}}type": "dxa"},
                )

    files["word/document.xml"] = ET.tostring(doc_xml, encoding="utf-8", xml_declaration=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for name, data in files.items():
            zout.writestr(name, data)
    return buf.getvalue()


def _inject_native_footnotes(
    docx_raw: bytes,
    footnotes: list[dict[str, str]],
    *,
    body_font: str,
    ascii_font: str,
) -> bytes:
    """マーカーをWordネイティブ脚注参照へ置換しword/footnotes.xmlを注入する。"""
    if not footnotes:
        return docx_raw

    ET.register_namespace("w", W_NS)
    ET.register_namespace("r", R_NS)
    with zipfile.ZipFile(io.BytesIO(docx_raw), "r") as zin:
        files = {name: zin.read(name) for name in zin.namelist()}

    doc_xml = ET.fromstring(files["word/document.xml"])
    rels_xml = ET.fromstring(files["word/_rels/document.xml.rels"])
    ct_xml = ET.fromstring(files["[Content_Types].xml"])

    notes_root = ET.Element(f"{{{W_NS}}}footnotes")
    for id_, kind in (("-1", "separator"), ("0", "continuationSeparator")):
        fn_el = ET.SubElement(
            notes_root, f"{{{W_NS}}}footnote", {f"{{{W_NS}}}id": id_, f"{{{W_NS}}}type": kind}
        )
        p_el = ET.SubElement(fn_el, f"{{{W_NS}}}p")
        r_el = ET.SubElement(p_el, f"{{{W_NS}}}r")
        ET.SubElement(r_el, f"{{{W_NS}}}{kind}")

    for idx, item in enumerate(footnotes, 1):
        marker = item["marker"]
        placed = False
        for p in doc_xml.iter(f"{{{W_NS}}}p"):
            for r_idx, run in enumerate(list(p)):
                if run.tag != f"{{{W_NS}}}r":
                    continue
                t_el = run.find(f"{{{W_NS}}}t")
                if t_el is not None and t_el.text and marker in t_el.text:
                    before, after = t_el.text.split(marker, 1)
                    t_el.text = before
                    t_el.set(XML_SPACE, "preserve")
                    ref_r = ET.Element(f"{{{W_NS}}}r")
                    ref_rpr = ET.SubElement(ref_r, f"{{{W_NS}}}rPr")
                    ET.SubElement(
                        ref_rpr, f"{{{W_NS}}}vertAlign", {f"{{{W_NS}}}val": "superscript"}
                    )
                    ET.SubElement(
                        ref_r, f"{{{W_NS}}}footnoteReference", {f"{{{W_NS}}}id": str(idx)}
                    )
                    p.insert(r_idx + 1, ref_r)
                    if after:
                        after_r = ET.Element(f"{{{W_NS}}}r")
                        orig_rpr = run.find(f"{{{W_NS}}}rPr")
                        if orig_rpr is not None:
                            after_r.append(ET.fromstring(ET.tostring(orig_rpr)))
                        at = ET.SubElement(after_r, f"{{{W_NS}}}t")
                        at.set(XML_SPACE, "preserve")
                        at.text = after
                        p.insert(r_idx + 2, after_r)
                    placed = True
                    break
            if placed:
                break
        if not placed:
            raise RuntimeError(f"脚注マーカーの配置先が見つかりません: {marker}")

        fn_el = ET.SubElement(notes_root, f"{{{W_NS}}}footnote", {f"{{{W_NS}}}id": str(idx)})
        np = ET.SubElement(fn_el, f"{{{W_NS}}}p")
        nr = ET.SubElement(np, f"{{{W_NS}}}r")
        nrpr = ET.SubElement(nr, f"{{{W_NS}}}rPr")
        ET.SubElement(nrpr, f"{{{W_NS}}}vertAlign", {f"{{{W_NS}}}val": "superscript"})
        ET.SubElement(nr, f"{{{W_NS}}}footnoteRef")
        tr = ET.SubElement(np, f"{{{W_NS}}}r")
        trpr = ET.SubElement(tr, f"{{{W_NS}}}rPr")
        ET.SubElement(
            trpr,
            f"{{{W_NS}}}rFonts",
            {
                f"{{{W_NS}}}ascii": ascii_font,
                f"{{{W_NS}}}hAnsi": ascii_font,
                f"{{{W_NS}}}eastAsia": body_font,
            },
        )
        ET.SubElement(trpr, f"{{{W_NS}}}sz", {f"{{{W_NS}}}val": "18"})
        ET.SubElement(trpr, f"{{{W_NS}}}szCs", {f"{{{W_NS}}}val": "18"})
        tt = ET.SubElement(tr, f"{{{W_NS}}}t")
        tt.set(XML_SPACE, "preserve")
        tt.text = " " + item["text"]

    if not any(el.attrib.get("Target") == "footnotes.xml" for el in rels_xml):
        ET.SubElement(
            rels_xml,
            f"{{{REL_NS}}}Relationship",
            {
                "Id": "rIdChapterFootnotes",
                "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes",
                "Target": "footnotes.xml",
            },
        )
    if not any(el.attrib.get("PartName") == "/word/footnotes.xml" for el in ct_xml):
        ET.SubElement(
            ct_xml,
            f"{{{CT_NS}}}Override",
            {
                "PartName": "/word/footnotes.xml",
                "ContentType": "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml",
            },
        )

    files["word/document.xml"] = ET.tostring(doc_xml, encoding="utf-8", xml_declaration=True)
    files["word/footnotes.xml"] = ET.tostring(notes_root, encoding="utf-8", xml_declaration=True)
    files["word/_rels/document.xml.rels"] = ET.tostring(
        rels_xml, encoding="utf-8", xml_declaration=True
    )
    files["[Content_Types].xml"] = ET.tostring(ct_xml, encoding="utf-8", xml_declaration=True)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for name, data in files.items():
            zout.writestr(name, data)
    return buf.getvalue()


def _apply_chapter_typography(docx_raw: bytes, layout: dict[str, Any]) -> bytes:
    """見出し前の条件付き空行・連続図表間の1行空き・深さ別字下げ・脚注頁毎採番を適用する。"""
    ET.register_namespace("w", W_NS)
    ET.register_namespace("r", R_NS)
    with zipfile.ZipFile(io.BytesIO(docx_raw), "r") as zin:
        files = {name: zin.read(name) for name in zin.namelist()}

    doc_xml = ET.fromstring(files["word/document.xml"])
    body = doc_xml.find(f"{{{W_NS}}}body")
    if body is None:
        return docx_raw

    first_line = int(layout.get("first_line_indent_twips") or 227)
    depth_left = {1: 0, 2: 0, 3: first_line, 4: 453, 5: 680, 6: 907, 7: 1134}

    def _blank_p() -> ET.Element:
        p_el = ET.Element(f"{{{W_NS}}}p")
        ppr = ET.SubElement(p_el, f"{{{W_NS}}}pPr")
        ET.SubElement(ppr, f"{{{W_NS}}}pStyle", {f"{{{W_NS}}}val": "Normal"})
        return p_el

    children = list(body)
    sect_pr = None
    if children and children[-1].tag == f"{{{W_NS}}}sectPr":
        sect_pr = children.pop()

    # 1. 見出し前の条件付き空行および連続図表間の1行空きを挿入
    spaced: list[ET.Element] = []
    for el in children:
        st_el = el.find(f"{{{W_NS}}}pPr/{{{W_NS}}}pStyle")
        name = st_el.attrib.get(f"{{{W_NS}}}val", "") if st_el is not None else ""
        prev = spaced[-1] if spaced else None
        prev_st_el = prev.find(f"{{{W_NS}}}pPr/{{{W_NS}}}pStyle") if prev is not None else None
        prev_name = prev_st_el.attrib.get(f"{{{W_NS}}}val", "") if prev_st_el is not None else ""
        prev_has_text = prev is not None and bool(
            "".join(t.text or "" for t in prev.iter(f"{{{W_NS}}}t"))
        )
        is_new_exhibit = name == "Caption" or any(sub.tag.endswith("}blip") for sub in el.iter())
        prev_is_exhibit_end = prev is not None and (
            prev.tag == f"{{{W_NS}}}tbl" or prev_name == "SourceCaption"
        )
        if (
            prev_has_text
            and (name in {"Heading2", "Heading3"} or (name == "Heading4" and prev_name == "Normal"))
        ) or (prev_is_exhibit_end and is_new_exhibit):
            spaced.append(_blank_p())
        spaced.append(el)

    # 2. 見出し深さに応じた本文インデント（先頭1字下げ＋深さ3以降で左字下げ）を適用
    depth = 1
    for el in spaced:
        if el.tag != f"{{{W_NS}}}p":
            continue
        st_el = el.find(f"{{{W_NS}}}pPr/{{{W_NS}}}pStyle")
        name = st_el.attrib.get(f"{{{W_NS}}}val", "") if st_el is not None else ""
        if re.fullmatch(r"Heading[1-7]", name):
            depth = int(name[-1])
            continue
        if (
            name in ("", "Normal")
            and "".join(t.text or "" for t in el.iter(f"{{{W_NS}}}t")).strip()
        ):
            if any(sub.tag.endswith("}blip") for sub in el.iter()):
                continue
            ppr = el.find(f"{{{W_NS}}}pPr")
            if ppr is None:
                ppr = ET.Element(f"{{{W_NS}}}pPr")
                el.insert(0, ppr)
            for old_ind in list(ppr.findall(f"{{{W_NS}}}ind")):
                ppr.remove(old_ind)
            ind_attrs = {f"{{{W_NS}}}firstLine": str(first_line)}
            left_val = depth_left.get(depth, 0)
            if left_val > 0:
                ind_attrs[f"{{{W_NS}}}left"] = str(left_val)
            ET.SubElement(ppr, f"{{{W_NS}}}ind", ind_attrs)

    # 3. 脚注の頁ごと採番再開（eachPage）を設定
    if sect_pr is not None:
        if sect_pr.find(f"{{{W_NS}}}footnotePr") is None:
            fn_pr = ET.SubElement(sect_pr, f"{{{W_NS}}}footnotePr")
            ET.SubElement(fn_pr, f"{{{W_NS}}}numRestart", {f"{{{W_NS}}}val": "eachPage"})
        spaced.append(sect_pr)

    for ch in list(body):
        body.remove(ch)
    for ch in spaced:
        body.append(ch)

    files["word/document.xml"] = ET.tostring(doc_xml, encoding="utf-8", xml_declaration=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for name, data in files.items():
            zout.writestr(name, data)
    return buf.getvalue()


def _resolve_image_path(src: str, input_dir: Path, media_dir: Path | None) -> Path:
    """Markdown画像参照から実画像ファイルを解決する。"""
    root = input_dir.resolve()
    if not Path(src).anchor:
        direct = (root / src).resolve()
        if direct.is_relative_to(root) and direct.is_file():
            return direct
    if media_dir is not None:
        root = media_dir.resolve()
        candidate = (root / Path(src).name).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            return candidate
    raise FileNotFoundError(f"画像ファイルが見つかりません: {src}")


def export_chapter_docx(
    input_md: Path,
    output_docx: Path,
    *,
    layout_spec: Path | None = None,
    media_dir: Path | None = None,
    figure_override: dict[str, Path] | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """単章・部分原稿MarkdownをWordコピペ用DOCXへ変換して書き出す。"""
    if not input_md.is_file():
        raise FileNotFoundError(f"入力Markdownが見つかりません: {input_md}")
    if output_docx.exists() and not overwrite:
        raise FileExistsError(
            f"出力ファイルが既に存在します（--overwriteで上書き可）: {output_docx}"
        )

    raw = input_md.read_text(encoding="utf-8")
    fn_split = re.split(r"(?m)^##\s+脚注\s*$", raw, maxsplit=1)
    body_part = fn_split[0].rstrip("- \r\n")
    fn_part = fn_split[1] if len(fn_split) > 1 else ""

    fn_map: dict[str, str] = {}
    for m in _FN_DEF_RE.finditer(fn_part):
        fn_map[m.group("key")] = m.group("text").strip().lstrip("*").strip()

    footnotes: list[dict[str, str]] = []
    fn_marker_by_key: dict[str, str] = {}

    def replace_fn_refs(text: str) -> str:
        def _repl(match: re.Match[str]) -> str:
            key = match.group("key")
            if key not in fn_map:
                raise ValueError(f"未定義の脚注参照があります: [^{key}]")
            if key not in fn_marker_by_key:
                idx = len(footnotes) + 1
                marker = f"<<RLCHFN_{idx}>>"
                fn_marker_by_key[key] = marker
                footnotes.append({"marker": marker, "text": fn_map[key]})
                return marker
            return ""

        return _FN_REF_RE.sub(_repl, text)

    doc_lines: list[tuple[str, Any]] = []
    exh_seq = 0
    lines = body_part.splitlines()
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s:
            i += 1
            continue
        if s.startswith("# "):
            doc_lines.append(("heading1", s[2:].strip()))
            i += 1
            continue
        if s.startswith("## "):
            doc_lines.append(("heading2", s[3:].strip()))
            i += 1
            continue
        if s.startswith("### "):
            doc_lines.append(("heading3", s[4:].strip()))
            i += 1
            continue
        img_match = _MD_IMAGE_RE.match(s)
        if img_match:
            src_ref = img_match.group("src").strip()
            cap = img_match.group("alt").strip() or "図"
            src_txt = ""
            j = i + 1
            while j < len(lines):
                nxt = lines[j].strip()
                if not nxt:
                    j += 1
                    continue
                if _FIG_CAPTION_RE.match(nxt):
                    cap = nxt
                    j += 1
                    continue
                if nxt.startswith(("出典：", "出所：")):
                    src_txt = nxt if nxt.startswith("出典：") else "出典：" + nxt[3:]
                    j += 1
                    continue
                break
            override_path = (figure_override or {}).get(src_ref) or (figure_override or {}).get(
                Path(src_ref).name
            )
            img_path = (
                override_path
                if override_path is not None
                else _resolve_image_path(src_ref, input_md.parent, media_dir)
            )
            im_bytes = img_path.read_bytes()
            width_px, height_px = _png_dimensions(im_bytes)
            exh_seq += 1
            fig_exh: dict[str, Any] = {
                "kind": "image",
                "ref": f"CH-EXH-{exh_seq:03d}",
                "caption": cap,
                "data": im_bytes,
                "width": width_px,
                "height": height_px,
                "asset_digest": "sha256:" + hashlib.sha256(im_bytes).hexdigest(),
                "provenance": {"source": input_md.name},
            }
            if src_txt:
                fig_exh["source_text"] = src_txt
            doc_lines.append(("exhibit", fig_exh))
            i = j
            continue
        if s.startswith("|"):
            tbl_lines: list[str] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                tbl_lines.append(lines[i].strip())
                i += 1
            rows = _parse_md_table(tbl_lines)
            rows = [[_clean_inline_keep_bold(replace_fn_refs(c)) for c in row] for row in rows]
            src_txt = ""
            cap_txt = ""
            if (
                doc_lines
                and doc_lines[-1][0] == "body"
                and str(doc_lines[-1][1]).startswith(("出典：", "出所："))
            ):
                prev_src = str(doc_lines.pop()[1])
                src_txt = prev_src if prev_src.startswith("出典：") else "出典：" + prev_src[3:]
            if (
                doc_lines
                and doc_lines[-1][0] == "body"
                and _TABLE_CAPTION_RE.match(str(doc_lines[-1][1]))
            ):
                cap_txt = str(doc_lines.pop()[1])
            note_parts: list[str] = []
            while i < len(lines):
                nxt = lines[i].strip()
                if not nxt:
                    i += 1
                    continue
                if nxt.startswith(("注：", "注）", "注1：", "注2：")):
                    note_parts.append(_clean_inline_keep_bold(nxt))
                    i += 1
                    continue
                if nxt.startswith(("出典：", "出所：")) and not src_txt:
                    src_txt = nxt if nxt.startswith("出典：") else "出典：" + nxt[3:]
                    i += 1
                    continue
                break
            exh_seq += 1
            tbl_exh: dict[str, Any] = {
                "kind": "table",
                "ref": f"CH-EXH-{exh_seq:03d}",
                "caption": cap_txt or f"表{exh_seq}",
                "rows": rows,
                "provenance": {"source": input_md.name},
            }
            if src_txt:
                tbl_exh["source_text"] = src_txt
            if note_parts:
                tbl_exh["explanatory_note"] = "\n".join(note_parts)
            doc_lines.append(("exhibit", tbl_exh))
            continue

        body_txt = "・" + s[2:].strip() if s.startswith("- ") else s
        body_txt = _clean_inline_keep_bold(replace_fn_refs(body_txt))
        if body_txt:
            doc_lines.append(("body", body_txt))
        i += 1

    # 正式仕様JSONのレイアウト定義を読み込む（formal_spec_profile.docx_layout または layout）
    layout: dict[str, Any] = {}
    if layout_spec is not None:
        if not layout_spec.is_file():
            raise FileNotFoundError(f"レイアウト仕様JSONが見つかりません: {layout_spec}")
        spec_data = json.loads(layout_spec.read_text(encoding="utf-8"))
        nested = spec_data.get("formal_spec_profile", {}).get("docx_layout")
        if isinstance(nested, dict):
            layout = dict(nested)
        elif isinstance(spec_data.get("layout"), dict):
            layout = dict(spec_data["layout"])
    layout["formal_document"] = True

    docx_raw = publication_docx.docx_bytes(doc_lines, layout=layout)
    body_font = str(layout.get("body_font") or "ＭＳ 明朝")
    ascii_font = str(layout.get("body_latin_font") or layout.get("body_ascii_font") or "Century")
    docx_raw = _inject_native_footnotes(
        docx_raw, footnotes, body_font=body_font, ascii_font=ascii_font
    )
    docx_raw = _apply_chapter_typography(docx_raw, layout)

    page_w = int(layout.get("page_width_twips") or 11906)
    margin_l = int(layout.get("margin_left_twips") or 1418)
    margin_r = int(layout.get("margin_right_twips") or 1418)
    content_w = max(4000, page_w - margin_l - margin_r)
    docx_final = optimize_table_widths(docx_raw, content_w)

    output_docx.parent.mkdir(parents=True, exist_ok=True)
    output_docx.write_bytes(docx_final)

    with zipfile.ZipFile(io.BytesIO(docx_final), "r") as zf:
        d_xml = ET.fromstring(zf.read("word/document.xml"))
    bold_runs = 0
    for p in d_xml.iter(f"{{{W_NS}}}p"):
        st_el = p.find(f"{{{W_NS}}}pPr/{{{W_NS}}}pStyle")
        st = st_el.attrib.get(f"{{{W_NS}}}val") if st_el is not None else ""
        if st in ("Heading1", "Heading2", "Heading3", "Caption", "SourceCaption"):
            continue
        for r in p.findall(f"{{{W_NS}}}r"):
            rpr = r.find(f"{{{W_NS}}}rPr")
            if rpr is not None and rpr.find(f"{{{W_NS}}}b") is not None:
                bold_runs += 1

    return {
        "output": str(output_docx),
        "bytes": len(docx_final),
        "tables": len(list(d_xml.iter(f"{{{W_NS}}}tbl"))),
        "images": len([el for el in d_xml.iter() if el.tag.endswith("}blip")]),
        "footnotes": len(footnotes),
        "bold_runs": bold_runs,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input", required=True, type=Path, help="入力する単章・部分原稿Markdownファイル"
    )
    parser.add_argument("--output", type=Path, help="出力するDOCXファイルパス")
    parser.add_argument(
        "--workspace", type=Path, help="既定の出力先はワークスペースの deliverables/ 配下"
    )
    parser.add_argument(
        "--layout-spec", type=Path, default=None, help="組版レイアウト仕様JSON（任意）"
    )
    parser.add_argument("--media-dir", type=Path, default=None, help="画像検索ディレクトリ（任意）")
    parser.add_argument(
        "--figure-map",
        action="append",
        default=[],
        help="画像パスの差し替え指定（例: media/image3.png=path/to/fig6-1.png）",
    )
    parser.add_argument("--overwrite", action="store_true", help="既存DOCXの上書きを許可する")
    args = parser.parse_args(argv)
    if args.output is None:
        root = args.workspace or next(
            (p for p in args.input.absolute().parents if (p / ".research-loom").is_dir()), None
        )
        if root is None:
            parser.error("ワークスペース外の入力には --workspace または --output が必要です")
        folder = root / "deliverables"
        args.output = folder / args.input.with_suffix(".docx").name
        if folder.is_symlink() or folder.is_junction() or args.output.is_symlink():
            parser.error("出力先のリンクは使用できません")

    overrides: dict[str, Path] = {}
    for item in args.figure_map:
        if "=" not in item:
            parser.error(f"--figure-map は SRC=PATH 形式で指定してください: {item}")
        src_key, target_str = item.split("=", 1)
        overrides[src_key.strip()] = Path(target_str.strip())

    summary = export_chapter_docx(
        args.input,
        args.output,
        layout_spec=args.layout_spec,
        media_dir=args.media_dir,
        figure_override=overrides,
        overwrite=args.overwrite,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
