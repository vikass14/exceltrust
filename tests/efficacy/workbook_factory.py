"""Build workbooks that look as if Excel last saved them."""

from __future__ import annotations

import re
import shutil
import zipfile
from pathlib import Path
from typing import Any


def _cell_xml(
    coordinate: str,
    formula: str,
    value: Any,
    style: str = "",
) -> str:
    """Return worksheet XML for a formula cell carrying a cached value."""

    formula = (
        formula.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )

    if isinstance(value, bool):
        kind, cached = ' t="b"', str(int(value))

    elif isinstance(value, (int, float)):
        kind, cached = "", repr(value)

    elif isinstance(value, str) and value.startswith("#"):
        kind, cached = ' t="e"', value

    else:
        kind = ' t="str"'
        cached = (
            str(value)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )

    return (
        f'<c r="{coordinate}"{style}{kind}>'
        f"<f>{formula}</f><v>{cached}</v></c>"
    )


def inject_formula_caches(
    path: Path,
    caches: dict[str, dict[str, Any]],
) -> None:
    """Rewrite a saved workbook so formulas carry cached results.

    OpenPyXL never writes formula results, but Excel does. This simulates a
    workbook last saved by Excel so the values-only path can be exercised.

    ``caches`` maps a worksheet part (``sheet1.xml``) to
    ``{coordinate: cached_value}``.
    """

    temporary = path.with_suffix(".tmp")

    with zipfile.ZipFile(path) as source, zipfile.ZipFile(
        temporary, "w", zipfile.ZIP_DEFLATED
    ) as target:

        for item in source.infolist():

            data = source.read(item.filename)
            part = item.filename.rsplit("/", 1)[-1]

            if (
                item.filename.startswith("xl/worksheets/")
                and part in caches
            ):

                xml = data.decode("utf-8")

                for coordinate, value in caches[part].items():

                    pattern = re.compile(
                        rf'<c r="{coordinate}"( s="\d+")?[^>]*><f>(.*?)</f><v\s*/></c>'
                    )
                    match = pattern.search(xml)

                    if match is None:
                        raise AssertionError(
                            f"No formula cell {coordinate} in {part}"
                        )

                    formula = (
                        match.group(2)
                        .replace("&lt;", "<")
                        .replace("&gt;", ">")
                        .replace("&amp;", "&")
                    )

                    xml = (
                        xml[: match.start()]
                        + _cell_xml(
                            coordinate,
                            formula,
                            value,
                            match.group(1) or "",
                        )
                        + xml[match.end():]
                    )

                data = xml.encode("utf-8")

            target.writestr(item, data)

    shutil.move(temporary, path)


