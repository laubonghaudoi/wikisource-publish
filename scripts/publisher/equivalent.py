"""Narrow exception for two wrappers of the same set of single-image scans."""
import base64
from functools import lru_cache
import hashlib
import io
import re
import subprocess
from xml.etree import ElementTree as ET

from PIL import Image, ImageOps

from publisher.models import PublicationError, checked_local

SVG = "{http://www.w3.org/2000/svg}"
HREF = "{http://www.w3.org/1999/xlink}href"


def _scan(path, n):
    """Check what Poppler paints, excluding any second layer or visible vector marks."""
    bad = PublicationError(f"第 {n} 張未能證實係單幅完整正向書影。")
    try:
        result = subprocess.run(["pdftocairo", "-svg", "-f", str(n), "-l", str(n), path, "-"],
                                capture_output=True, timeout=60, check=True)
        root = ET.fromstring(result.stdout)
        _, _, w, h = map(float, root.attrib["viewBox"].split())
        if len(root) == 0:
            return "blank"
        images = list(root.iter(SVG+"image"))
        uses = list(root.iter(SVG+"use"))
        if len(images) != 1 or len(uses) != 1:
            raise bad
        im, use = images[0], uses[0]
        if use.get(HREF) != "#" + im.get("id", ""):
            raise bad
        # Poppler represents a one-bit stencil as a black rectangle painted
        # through a luminance mask. Compare the resulting black-on-white pixels.
        stencil = root.find(f".//{SVG}mask") is not None
        allowed = {"svg", "defs", "clipPath", "image", "use", "g"}
        if stencil:
            rects = list(root.iter(SVG+"rect"))
            if (len(rects) != 1 or rects[0].get("fill") != "rgb(0%, 0%, 0%)"
                    or rects[0].get("fill-opacity") != "1"
                    or use.get("filter") != "url(#filter-color-to-alpha)"
                    or root.find(f".//{SVG}mask/{SVG}g/{SVG}use") is not use):
                raise bad
            allowed.update(("filter", "feColorMatrix", "mask", "rect"))
        clips = set(root.findall(f".//{SVG}clipPath/{SVG}path"))
        for node in root.iter():
            if node not in clips and node.tag not in {SVG+s for s in allowed}:
                raise bad
            if node is not use and "transform" in node.attrib:
                raise bad
        matrix = re.fullmatch(r"matrix\(([^)]+)\)", use.get("transform", "matrix(1,0,0,1,0,0)"))
        if not matrix:
            raise bad
        a,b,c,d,x,y = map(float, matrix[1].split(","))
        if b or c or min(a,d) <= 0 or max(abs(x),abs(y)) > 2:
            raise bad
        for clip in clips:
            coords = list(map(float, re.findall(r"-?[\d.]+(?:e[+-]?\d+)?", clip.attrib["d"])))
            corners = set(zip(coords[::2], coords[1::2]))
            if len(corners) != 4 or not all(any(abs(i-u)<2 and abs(j-v)<2 for i,j in corners)
                                           for u in (0,w) for v in (0,h)):
                raise bad
        raw = base64.b64decode(im.attrib[HREF].split(";base64,",1)[1], validate=True)
        with Image.open(io.BytesIO(raw)) as pic:
            if abs(a*pic.width-w)>2 or abs(d*pic.height-h)>2:
                raise bad
            if pic.size == (1,1) and pic.convert("RGB").getpixel((0,0)) == (255,255,255):
                return "blank"
            if stencil and pic.mode != "L":
                raise bad
            pixels = ImageOps.invert(pic).convert("RGB") if stencil else pic
            digest = hashlib.sha256(repr((pixels.size,pixels.mode)).encode())
            digest.update(pixels.tobytes() if pixels.mode in ("L","RGB") else pixels.convert("RGBA").tobytes())
            return digest.hexdigest()
    except (ValueError, KeyError, IndexError, OSError, ET.ParseError, subprocess.SubprocessError) as exc:
        raise bad from exc


@lru_cache(maxsize=4)
def _fingerprints(path, sha256, count):
    # The caller re-hashes the two inputs before every use, including cache hits.
    rows = tuple(_scan(path, n) for n in range(1,count+1))
    checked_local(path, sha256)
    return rows


def compare_scans(original, online, order, total, *, back_cover=False):
    if (not isinstance(order, list) or any(type(n) is not int for n in order)
            or sorted(order) != list(range(1,total+1))):
        raise PublicationError("共享資源對照表要逐張列齊，每張只可出現一次。")
    results = []
    for record in (original, online):
        checked_local(record["path"], record["sha256"])
        results.append(_fingerprints(record["path"], record["sha256"], total))
    a,b = results
    if not any(row != "blank" for row in a):
        raise PublicationError("兩份檔案都冇可比對書影。")
    if back_cover and order != [1, *range(3,total+1), 2]:
        raise PublicationError("只支援將最後一張封底排喺封面背嘅同圖檔。")
    last = 0
    for i,n in enumerate(order):
        moved_cover = back_cover and i == total - 1
        if a[i] != b[n-1] or (a[i] != "blank" and n <= last and not moved_cover):
            raise PublicationError(f"底本第 {i+1} 張同共享檔第 {n} 張圖像或先後次序唔符。")
        if a[i] != "blank":
            last = n
    return list(a)
