"""MISCO formal manuscript checks. Scope names describe evidence, never a verdict."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

from ..publication.publication_docx import W

NS = {"w": W}
VAL = f"{{{W}}}val"

# Only the listed structural facts are machine-verifiable. A clause's meaning
# and final appearance still require the named, PDF-bound review.
SCOPES = {
    "misco-structure": "DOCX sections and required content; PDF page order and parity",
    "misco-abstract": "PDF abstract page range",
    "misco-appendix-limit": "PDF appendix page range",
    "misco-pdf": "PDF byte digest and release binding",
    "manual-page-layout": "DOCX size, margins and grid; PDF page size",
    "manual-heading-breaks": "DOCX heading keepNext and neighboring blank paragraphs",
    "manual-headings": "DOCX heading levels and labels against manuscript outline",
    "manual-figures": "DOCX exhibit scope, sequence, references, order and alignment",
    "manual-footnotes": "DOCX note identity, text, superscript and per-page restart",
    "manual-bibliography": "Resolved citation metadata and exhibit source markers",
    "manual-numbering": "DOCX section restarts and footer applicability; PDF page numbers",
    "fonts-heading-body": "DOCX heading and body fonts, sizes and indentation",
    "fonts-front-matter": "DOCX front styles, cover positions and TOC indents",
    "fonts-formal-styles": "DOCX formal styles, paragraph indents and heading spacing",
    "fonts-exhibits": "DOCX caption and source styles and alignment",
    "fonts-appendix-notes": "DOCX appendix, footnote and page number styles",
    "template-structures": "DOCX sections, fields, grid, footers and notes; PDF text",
    "misco-cover-diagram": "DOCX cover text boxes, positions and typography",
    "cautions-citation": "Citation resolution against bound research objects",
}

_NUMBER = re.compile(
    r"(図|表)\s*((?:付(?:録)?)?(?:[A-Z]|\d+))\s*-\s*(\d+)(?:\s*-\s*(\d+))?(?!\d|\s*-\s*\d)"
)
_APPENDIX = re.compile(r"付(?:録)?\s*([A-Z]|\d+)")
_SECTION = re.compile(r"(?:付(?:録)?)?\s*([A-Z]|\d+)\s*-\s*(\d+)")
_SOURCE = re.compile(r"（出典）\s*\S")


def _style(node):
    style = node.find("w:pPr/w:pStyle", NS)
    return style.get(VAL, "") if style is not None else ""


def _text(node):
    return "".join(t.text or "" for t in node.iter(f"{{{W}}}t")).strip()


def _normalized(text):
    return unicodedata.normalize("NFKC", text).replace("−", "-").replace("‐", "-")


def _parts(document):
    nodes = []
    for node in document.find("w:body", NS):
        section = node.find("w:pPr/w:sectPr", NS)
        if section is not None:
            yield section.get("{urn:research-loom:publication}part"), nodes
            nodes = []
        else:
            nodes.append(node)


def _key(match):
    kind, chapter, section, number = match.groups()
    chapter = chapter.replace("付録", "付")
    return kind, chapter, section, number


def inspect(document, styles, outline):
    problems = []
    for name in ("Caption", "SourceCaption"):
        align = styles.find(f'w:style[@w:styleId="{name}"]/w:pPr/w:jc', NS)
        if align is None or align.get(VAL) != "center":
            problems.append("fonts-exhibits:alignment:" + name)
    for run in document.findall(".//w:r[w:footnoteReference]", NS):
        align = run.find("w:rPr/w:vertAlign", NS)
        if align is None or align.get(VAL) != "superscript" or _text(run) != "*":
            problems.append("manual-footnotes:marker")

    seen = set()
    refs = set()
    counts = Counter()
    heading = 0
    for part, nodes in _parts(document):
        if part not in {"body", "appendix"}:
            continue
        chapter = section = None
        names = [_style(node) for node in nodes]
        texts = [_text(node) for node in nodes]
        claimed = set()
        for i, name in enumerate(names):
            text = texts[i]
            value = _normalized(text)
            if part == "body" and re.fullmatch("Heading[1-7]", name):
                if heading >= len(outline):
                    problems.append("manual-headings:extra:" + text[:40])
                    continue
                expected = outline[heading]
                heading += 1
                chapter, section = str(expected["chapter"]), str(expected["section"])
                if name != f"Heading{expected['level']}" or not text.startswith(
                    expected["label"] + "　"
                ):
                    problems.append(f"manual-headings:label:{heading}")
                keep = styles.find(f'w:style[@w:styleId="{name}"]/w:pPr/w:keepNext', NS)
                if keep is None or keep.get(VAL) in {"0", "false", "off"}:
                    problems.append("manual-heading-breaks:keep:" + name)
                if expected["level"] <= 2 and (
                    i + 1 >= len(nodes) or texts[i + 1] or nodes[i + 1].tag != f"{{{W}}}p"
                ):
                    problems.append(f"manual-heading-breaks:blank:{heading}")
                continue
            if name == "FormalAppendixTitle":
                title = _APPENDIX.match(value)
                chapter = title[1] if title else None
                section = None
                continue
            if name == "FormalAppendixHeading2":
                scope = _SECTION.match(value)
                if scope and chapter and chapter != scope[1]:
                    problems.append("manual-headings:appendix:" + text[:40])
                section = scope[2] if scope else None
                continue
            if name != "Caption":
                if name.startswith("FormalBody") or name == "FormalFrontBody":
                    refs.update(_key(m) for m in _NUMBER.finditer(value))
                continue

            match = _NUMBER.match(value)
            if not match or not match[4] or not value[match.end() :].strip():
                problems.append("manual-figures:number:" + text[:48])
                continue
            key = _key(match)
            kind, prefix, sec, seq = key
            if key in seen:
                problems.append("manual-figures:duplicate:" + match[0])
            seen.add(key)
            if (
                prefix.removeprefix("付") != chapter
                or sec != section
                or sec.startswith("0")
                or (part == "body" and prefix.startswith("付"))
            ):
                problems.append("manual-figures:scope:" + match[0])
            counts[key[:3]] += 1
            if seq != str(counts[key[:3]]):
                problems.append("manual-figures:sequence:" + match[0])
            if (
                i + 1 >= len(nodes)
                or names[i + 1] != "SourceCaption"
                or not _SOURCE.match(texts[i + 1])
            ):
                problems.append("manual-bibliography:source:" + match[0])
            else:
                claimed.add(i + 1)
            if kind == "表":
                j = i + 2
                valid = j < len(nodes) and nodes[j].tag == f"{{{W}}}tbl"
                if (
                    valid
                    and j + 1 < len(nodes)
                    and names[j + 1] == "SourceCaption"
                    and not _SOURCE.match(texts[j + 1])
                ):
                    claimed.add(j + 1)
            else:
                j = i - 1
                if j >= 0 and names[j] == "SourceCaption" and not _SOURCE.match(texts[j]):
                    claimed.add(j)
                    j -= 1
                valid = j >= 0 and nodes[j].find(".//w:drawing", NS) is not None
                # A generated chart can have a native legend immediately after its source.
                if part == "body" and i + 2 < len(nodes) and nodes[i + 2].tag == f"{{{W}}}tbl":
                    claimed.add(i + 2)
            if valid:
                claimed.add(j)
            else:
                problems.append("manual-figures:order:" + match[0])
        for i, node in enumerate(nodes):
            if names[i] in {"Caption", "SourceCaption"}:
                align = node.find("w:pPr/w:jc", NS)
                if align is not None and align.get(VAL) != "center":
                    problems.append(f"manual-figures:alignment:{part}:{i}")
            if i in claimed:
                continue
            if node.tag == f"{{{W}}}tbl" or node.find(".//w:drawing", NS) is not None:
                problems.append(f"manual-figures:missing-caption:{part}:{i}")
            if names[i] == "SourceCaption":
                problems.append(f"manual-figures:unexpected-note:{part}:{i}")
    if heading != len(outline):
        problems.append("manual-headings:missing")
    for kind, chapter, section, seq in refs - seen:
        problems.append(f"manual-figures:reference:{kind}{chapter}-{section}-{seq or '?'}")
    return problems
