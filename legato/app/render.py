"""Draw a score as SVG pages and as a PDF."""

from __future__ import annotations

import copy
import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

import typst
import verovio

# US Letter, in tenths of a millimeter
PAGE_WIDTH, PAGE_HEIGHT = 2159, 2794
OPTIONS = {
    "breaks": "line",
    "footer": "none",
    "justifyVertically": True,
    "pageHeight": PAGE_HEIGHT,
    "pageMarginBottom": 110,
    "pageMarginLeft": 120,
    "pageMarginRight": 110,
    "pageMarginTop": 110,
    "pageWidth": PAGE_WIDTH,
    "spacingSystem": 6,
    "svgTextAsPaths": True,  # so that no fonts are needed to show or print it
    "svgViewBox": True,
    "unit": 7.6,
}


def pages(tree: ET.ElementTree) -> list[str]:
    """One SVG drawing per page. Bars are the elements with class "measure", in order."""
    root = copy.deepcopy(tree.getroot())
    for name in root.iter("part-name"):
        name.text = ""  # a solo piece does not need its instrument named
    for harmony in root.iter("harmony"):
        for degree in harmony.findall("degree"):  # Verovio prints it even when marked hidden
            harmony.remove(degree)
    # Verovio remembers where its fonts are per thread, and each request has its own thread.
    verovio.setDefaultResourcePath(str(Path(verovio.__file__).parent / "data"))
    toolkit = verovio.toolkit()
    toolkit.setOptions(OPTIONS)
    if not toolkit.loadData(ET.tostring(root, encoding="unicode")):
        raise ValueError("The score could not be drawn.")
    heading = _heading(root.findtext("work/work-title") or "", root.findtext("identification/creator") or "")
    mei = re.sub(r"<pgHead.*?</pgHead>", "", toolkit.getMEI(), flags=re.S)
    mei = re.sub(r"<scoreDef\b[^>]*>", lambda m: m[0] + heading, mei, count=1)
    if not toolkit.loadData(mei):
        raise ValueError("The score could not be drawn.")
    return [toolkit.renderToSVG(i) for i in range(1, toolkit.getPageCount() + 1)]


def _heading(title: str, artist: str) -> str:
    """Title and artist as a page header. Verovio's own header leaves out the artist."""
    lines = f'<rend halign="center" valign="top" fontsize="190%">{escape(title)}</rend>'
    if artist:
        lines += f'<rend halign="right" valign="bottom" fontsize="110%">{escape(artist)}</rend>'
    return f'<pgHead func="first">{lines}</pgHead>'


def pdf(svgs: list[str]) -> bytes:
    with tempfile.TemporaryDirectory() as folder:
        source = ["#set page(width: 8.5in, height: 11in, margin: 0in)"]
        for i, svg in enumerate(svgs):
            Path(folder, f"{i}.svg").write_text(svg, encoding="utf-8")
            source.append(f'#page(image("{i}.svg", width: 100%, height: 100%))')
        main = Path(folder, "score.typ")
        main.write_text("\n".join(source), encoding="utf-8")
        return typst.compile(str(main))
