"""Read visible PDF text, ruled tables and scanned pages with source coordinates."""

import hashlib
import json
import os
import re
import tempfile
import threading

import pdfplumber
import pypdfium2 as pdfium

from .paths import CACHE, OCR

VERSION = "layout-6"
OCR_VERSION = "tesseract6-rus-eng-v1"
RENDER_LOCK = threading.Lock()


def norm(value):
    return " ".join((value or "").replace("\x02", "-").split())


def doc_hash(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", dir=path.parent, delete=False, encoding="utf-8"
    ) as f:
        json.dump(value, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(f.name, path)


def box(coords, w, h):
    a, b, c, d = coords
    return [round(max(0, min(1, v)), 5) for v in (a / w, b / h, c / w, d / h)]


def visible_page(p):
    def black(o):
        color = o.get("non_stroking_color")
        return o.get("fill") and (
            color == 0 or color in ((0,), (0, 0, 0), (0, 0, 0, 1))
        )

    masks = [
        (o["x0"], o["top"], o["x1"], o["bottom"])
        for o in (*p.rects, *p.curves)
        if black(o) and o["width"] > 4 and o["height"] > 3
    ]
    ink = None
    for annot in p.annots:
        props = annot.get("data") or {}
        kind = getattr(props.get("Subtype"), "name", "")
        color = props.get("C", [0])
        opaque_ink = (
            kind == "Ink"
            and color
            and all(isinstance(v, (int, float)) and v < 0.12 for v in color)
        )
        if not opaque_ink and kind != "Redact":
            continue
        paths = props.get("InkList", [])
        width = (props.get("BS") or {}).get("W")
        if (
            opaque_ink
            and paths
            and isinstance(width, (float, int))
            and p.rotation == 0
            and p.mediabox[:2] == (0, 0)
        ):
            from PIL import Image, ImageDraw

            if ink is None:
                ink = Image.new("L", (int(p.width) + 1, int(p.height) + 1))
            draw = ImageDraw.Draw(ink)
            for coords in paths:
                points = [(x, p.height - y) for x, y in zip(coords[::2], coords[1::2])]
                if not points:
                    continue
                draw.line(
                    points, fill=255, width=max(1, round(width + 1)), joint="curve"
                )
                radius = width / 2 + 0.5
                for x, y in (points[0], points[-1]):
                    draw.ellipse(
                        (x - radius, y - radius, x + radius, y + radius), fill=255
                    )
        else:
            masks.append((annot["x0"], annot["top"], annot["x1"], annot["bottom"]))
    if not masks and ink is None:
        return p

    def allowed(o):
        if o["object_type"] != "char":
            return True
        x, y = (o["x0"] + o["x1"]) / 2, (o["top"] + o["bottom"]) / 2
        if (
            ink is not None
            and 0 <= x < ink.width
            and 0 <= y < ink.height
            and ink.getpixel((int(x), int(y)))
        ):
            return False
        return not any(left <= x <= r and t <= y <= b for left, t, r, b in masks)

    return p.filter(allowed)


def native_page(p):
    view = visible_page(p)
    lines = [
        {
            "text": norm(e["text"]),
            "box": box((e["x0"], e["top"], e["x1"], e["bottom"]), p.width, p.height),
        }
        for e in view.extract_text_lines(return_chars=False)
        if norm(e["text"])
    ]
    text = "\n".join(line["text"] for line in lines)
    tables = []
    if re.search(
        r"руб|кол.?во|количест|сумма|ставк|к оплате|затрат|часов|усл\. ед|стоимость",
        text,
        re.I,
    ):
        for table in view.find_tables():
            if len(table.columns) < 3 or len(table.rows) < 2:
                continue
            rows = []
            for row, values in zip(table.rows, table.extract()):
                rows.append(
                    {
                        "values": [norm(v) for v in values],
                        "cells": [
                            box(c, p.width, p.height) if c else None for c in row.cells
                        ],
                        "box": box(row.bbox, p.width, p.height),
                    }
                )
            tables.append(rows)
    return {"lines": lines, "tables": tables, "method": "PDF"}


def render(path, number, scale=1.5):
    with RENDER_LOCK:
        with pdfium.PdfDocument(path) as d:
            page = d[number - 1]
            bitmap = page.render(scale=scale, draw_annots=True)
            img = bitmap.to_pil().convert("RGB")
            bitmap.close()
            page.close()
            return img


def recognize_image(img):
    import io
    import shutil
    import subprocess

    if not shutil.which("node") or not (OCR / "node_modules/tesseract.js").exists():
        raise FileNotFoundError("Установите локальный OCR по инструкции")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    try:
        proc = subprocess.run(
            ["node", str(OCR / "ocr.cjs")],
            input=buf.getvalue(),
            capture_output=True,
            timeout=100,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("Время OCR страницы истекло") from e
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode(errors="replace")[-240:])
    lines = []
    for line in json.loads(proc.stdout):
        b = line["bbox"]
        lines.append(
            {
                "text": norm(line["text"]),
                "box": box((b["x0"], b["y0"], b["x1"], b["y1"]), *img.size),
                "score": round(line["score"], 3),
            }
        )
    return lines


def ocr_lines(path, number):
    return recognize_image(render(path, number, 2.5))


def read_doc(path, role=None, ocr=True):
    key = doc_hash(path)
    cache = CACHE / VERSION / (key + ".json")
    if cache.exists():
        pages = json.loads(cache.read_text())
    else:
        with pdfplumber.open(path) as d:
            pages = []
            for p in d.pages:
                data = native_page(p)
                data["image"] = any(
                    i["width"] * i["height"] > p.width * p.height * 0.05
                    for i in p.images
                )
                pages.append(data)
                p.close()
        atomic_json(cache, pages)
    for n, p in enumerate(pages, 1):
        useful = [v for v in p["lines"] if v["box"][1] < 0.84]
        if not p["image"] or sum(len(v["text"]) for v in useful) > 180:
            continue
        p["method"] = "Нужен OCR"
        if ocr:
            ocache = CACHE / OCR_VERSION / f"{key}-{n}-ocr.json"
            try:
                if ocache.exists():
                    lines = json.loads(ocache.read_text())
                else:
                    lines = ocr_lines(path, n)
                    atomic_json(ocache, lines)
                if lines:
                    native = p["lines"]
                    p["lines"] = sorted(
                        native
                        + [
                            line
                            for line in lines
                            if not any(
                                n["text"] == line["text"]
                                and abs(n["box"][1] - line["box"][1]) < 0.025
                                for n in native
                            )
                        ],
                        key=lambda line: (line["box"][1], line["box"][0]),
                    )
                    p["method"] = "OCR"
                else:
                    p["method"] = "OCR без текста"
            except (ImportError, FileNotFoundError, RuntimeError, ValueError) as ex:
                p["method"] = "OCR недоступен"
                p["warning"] = str(ex)[:200]
    text = (
        norm(" ".join(line["text"] for line in pages[0]["lines"])).lower()
        if pages
        else ""
    )
    if not role:
        for candidate, pattern in [
            ("finance", r"финансовы[йи] отч[её]т"),
            ("content", r"содержательны[йи] отч[её]т"),
            ("upd", r"передаточный документ|\bупд\b|универсальный.{0,220}передаточный"),
            ("act", r"акт сдачи[ -]приемки|акт сдачи[ -]приёмки"),
            ("bill", r"счет на оплату|счёт на оплату"),
        ]:
            if re.search(pattern, text):
                role = candidate
                break
    return {
        "id": key[:16],
        "name": path.name,
        "role": role or "other",
        "path": str(path.resolve()),
        "pages": pages,
    }


def ref(doc, page, quote, bbox):
    return {"doc": doc["id"], "page": page, "quote": norm(quote)[:550], "box": bbox}


def page_text(page):
    return "\n".join(line["text"] for line in page["lines"])


def line_ref(doc, n, line):
    return ref(doc, n, line["text"], line["box"])


def word_ref(doc, number, line, value):
    """Locate a date among several adjacent photos on the same baseline."""
    if value == line["text"]:
        return line_ref(doc, number, line)
    with pdfplumber.open(doc["path"]) as pdf:
        page = pdf.pages[number - 1]
        for word in visible_page(page).extract_words():
            if word["text"] != value:
                continue
            bounds = box(
                (word["x0"], word["top"], word["x1"], word["bottom"]),
                page.width,
                page.height,
            )
            if abs(bounds[1] - line["box"][1]) < 0.015:
                return ref(doc, number, value, bounds)
    return line_ref(doc, number, line)
