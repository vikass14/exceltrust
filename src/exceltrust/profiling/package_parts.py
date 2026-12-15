"""Read facts from the raw OOXML parts that openpyxl does not expose."""

from __future__ import annotations

import posixpath
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

COMMENTS_REL = REL_NS + "/comments"
VML_DRAWING_REL = REL_NS + "/vmlDrawing"


def _resolve(base_part: str, target: str) -> str:
    """Resolve a relationship target relative to its source part."""

    if target.startswith("/"):
        return target.lstrip("/")

    return posixpath.normpath(
        posixpath.join(posixpath.dirname(base_part), target)
    )


def _relationships(archive: ZipFile, part: str) -> list[tuple[str, str]]:
    """Return (type, resolved target) pairs for a part's relationships."""

    folder, name = posixpath.split(part)
    rels_part = posixpath.join(folder, "_rels", name + ".rels")

    if rels_part not in archive.namelist():
        return []

    root = fromstring(archive.read(rels_part))

    return [
        (
            item.get("Type", ""),
            _resolve(part, item.get("Target", "")),
        )
        for item in root.iter(f"{{{PKG_REL_NS}}}Relationship")
        if item.get("TargetMode") != "External"
    ]


def worksheet_parts(archive: ZipFile) -> dict[str, str]:
    """Map each worksheet title to its part name."""

    workbook = fromstring(archive.read("xl/workbook.xml"))

    relationships = fromstring(
        archive.read("xl/_rels/workbook.xml.rels")
    )

    targets = {
        item.get("Id"): _resolve("xl/workbook.xml", item.get("Target", ""))
        for item in relationships.iter(f"{{{PKG_REL_NS}}}Relationship")
    }

    parts = {}

    for sheet in workbook.iter(f"{{{MAIN_NS}}}sheet"):

        target = targets.get(sheet.get(f"{{{REL_NS}}}id"))

        if target and target in archive.namelist():
            parts[sheet.get("name")] = target

    return parts


def blank_text_formula_results(archive: ZipFile) -> dict[str, set[str]]:
    """Find formula cells whose cached result is an empty string.

    Excel stores these as ``t="str"`` with an empty ``<v>``. openpyxl reads
    them back as ``None``, which is indistinguishable from "no cache" unless
    the XML is inspected.
    """

    results: dict[str, set[str]] = {}

    for title, part in worksheet_parts(archive).items():

        root = fromstring(archive.read(part))
        blanks = set()

        for cell in root.iter(f"{{{MAIN_NS}}}c"):

            if cell.get("t") != "str":
                continue

            formula = cell.find(f"{{{MAIN_NS}}}f")
            value = cell.find(f"{{{MAIN_NS}}}v")

            if (
                formula is not None
                and value is not None
                and not (value.text or "")
            ):
                blanks.add(cell.get("r"))

        if blanks:
            results[title] = blanks

    return results


def comment_drawings(archive: ZipFile) -> set[str]:
    """Return VML drawing parts that only serve cell comments.

    A VML drawing counts as a comment drawing when it hangs off a worksheet
    that also has a comments part. Form controls use VML too, but they also
    need ``xl/ctrlProps`` parts, which the profiler treats as advanced.
    """

    drawings: set[str] = set()

    for part in worksheet_parts(archive).values():

        relationships = _relationships(archive, part)
        types = {kind for kind, _ in relationships}

        if COMMENTS_REL not in types:
            continue

        drawings.update(
            target.lower()
            for kind, target in relationships
            if kind == VML_DRAWING_REL and target.lower().endswith(".vml")
        )

    return drawings
