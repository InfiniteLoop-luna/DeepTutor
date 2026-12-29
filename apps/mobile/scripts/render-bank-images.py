"""Render only the PDF regions referenced by an offline question bank."""

import base64
import io
import json
from math import ceil
from pathlib import Path
import re
import sys

import pymupdf
from PIL import Image


def render_region(root: Path, link: str) -> Image.Image:
    match = re.fullmatch(
        r"/api/question-notebook/practice/pdf-imports/([0-9a-f]{32})/"
        r"(excerpt|crop)/([1-9][0-9]*)/([0-9]+(?:/[0-9]+){1,3})",
        link,
    )
    if not match:
        raise ValueError("Unsupported image reference")
    source, kind, page, coords = match.groups()
    path = (root / (source + ".pdf")).resolve(strict=True)
    if path.parent != root:
        raise ValueError("Invalid PDF path")
    with pymupdf.open(path) as pdf:
        sheet = pdf[int(page) - 1]
        w, h = sheet.rect.width, sheet.rect.height
        if kind == "excerpt":
            top, bottom = map(int, coords.split("/"))
            if sheet.rotation or not 0 <= top < bottom <= ceil(h):
                raise ValueError("Invalid excerpt")
            clip = pymupdf.Rect(0, top, w, min(h, bottom))
            scale = min(2, 1600 / max(clip.width, clip.height))
        else:
            left, top, right, bottom = map(int, coords.split("/"))
            if not (0 <= left < right <= 1000 and 0 <= top < bottom <= 1000):
                raise ValueError("Invalid crop")
            clip = pymupdf.Rect(left * w / 1000, top * h / 1000, right * w / 1000, bottom * h / 1000)
            scale = min(3, 1800 / max(clip.width, clip.height))
        pixels = sheet.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False)
        return Image.frombytes("RGB", (pixels.width, pixels.height), pixels.samples)


def render_group(root: Path, links: list[str]) -> str:
    # A v1 backup has one image slot per side. Keep multi-page regions in reading order.
    if not 1 <= len(links) <= 12:
        raise ValueError("Invalid number of image regions")
    parts = [render_region(root, link) for link in links]
    width = max(part.width for part in parts)
    height = sum(part.height for part in parts) + 12 * (len(parts) - 1)
    image = Image.new("RGB", (width, height), "white")
    top = 0
    for part in parts:
        image.paste(part, ((width - part.width) // 2, top))
        top += part.height + 12
    image.thumbnail((1800, 4800))
    for quality in (87, 78, 65):
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=quality, optimize=True)
        if buf.tell() <= 2 * 1024 * 1024:
            return base64.b64encode(buf.getvalue()).decode("ascii")
    raise ValueError("Image exceeds 2 MiB")


if __name__ == "__main__":
    directory = Path(sys.argv[1]).resolve(strict=True)
    for group in json.load(sys.stdin):
        try:
            print(render_group(directory, group["links"]))
        except Exception as error:
            sys.exit(f"Cannot render question #{group['id']} ({type(error).__name__})")
