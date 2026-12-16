"""Read embedded figures and split full-page scans into visible regions."""

import re
from itertools import groupby

import pdfplumber
from PIL import ImageOps

from .extract import atomic_json, box, recognize_image, render
from .paths import CACHE


def crop_box(image, bounds):
    w, h = image.size
    return image.crop(tuple(round(v * s) for v, s in zip(bounds, (w, h, w, h))))


def page_box(bounds, inner):
    x, y, right, bottom = bounds
    return [
        round(x + (right - x) * inner[0], 5),
        round(y + (bottom - y) * inner[1], 5),
        round(x + (right - x) * inner[2], 5),
        round(y + (bottom - y) * inner[3], 5),
    ]


def scan_regions(image, bounds):
    """Split at broad white gutters. Coordinates remain relative to the PDF page."""
    gray = ImageOps.grayscale(crop_box(image, bounds))
    gray.thumbnail((850, 1200))
    w, h = gray.size
    # Sum dark pixels on each scanline, ignoring the outer margins.
    ink = gray.crop((int(w * 0.04), 0, int(w * 0.96), h)).point(
        lambda v: 255 if v < 170 else 0
    )
    ink_w = ink.width
    pixels = ink.tobytes()
    blanks = [
        pixels[i * ink_w : (i + 1) * ink_w].count(255) < max(3, ink_w * 0.004)
        for i in range(h)
    ]
    cuts = [0]
    for blank, group in groupby(enumerate(blanks), key=lambda x: x[1]):
        indices = [i for i, _ in group]
        if blank and len(indices) >= max(12, h * 0.016):
            cuts.append((indices[0] + indices[-1]) // 2)
    cuts.append(h)
    for a, b in zip(cuts, cuts[1:]):
        if b - a < h * 0.045:
            continue
        band = ink.crop((0, a, ink_w, b)).getbbox()
        if band and band[3] - band[1] >= h * 0.028:
            pad = max(3, w * 0.009)
            yield page_box(
                bounds,
                (
                    max(0, (band[0] + int(w * 0.04) - pad) / w),
                    max(0, (a + band[1] - pad) / h),
                    min(1, (band[2] + int(w * 0.04) + pad) / w),
                    min(1, (a + band[3] + pad) / h),
                ),
            )


def read_illustrations(doc, ocr):
    if doc["role"] != "content":
        return
    cache = (
        CACHE / "figures-v1" / (doc["id"] + ("-ocr.json" if ocr else "-layout.json"))
    )
    if cache.exists():
        import json

        figures = json.loads(cache.read_text())
    else:
        figures = []
        with pdfplumber.open(doc["path"]) as pdf:
            for n, page in enumerate(pdf.pages, 1):
                bounds = []
                for item in page.images:
                    if item["width"] < 72 or item["height"] < 24:
                        continue
                    rect = box(
                        (item["x0"], item["top"], item["x1"], item["bottom"]),
                        page.width,
                        page.height,
                    )
                    if rect[2] > rect[0] and rect[3] > rect[1] and rect not in bounds:
                        bounds.append(rect)
                page.close()
                page_figures = []
                img = render(doc["path"], n, 3.8) if bounds else None
                for rect in bounds:
                    scan = (rect[2] - rect[0]) * (rect[3] - rect[1]) > 0.88
                    for region in scan_regions(img, rect) if scan else [rect]:
                        crop = crop_box(img, region)
                        gray = ImageOps.grayscale(crop)
                        gray.thumbnail((220, 220))
                        hist = gray.histogram()
                        background = sum(hist[230:]) / (gray.width * gray.height)
                        if scan:
                            # Prose bands on a flattened page are already read by page OCR.
                            lines = [
                                line
                                for line in doc["pages"][n - 1]["lines"]
                                if region[1] <= line["box"][1] < region[3]
                            ]
                            if lines and not any(
                                line["box"][3] - line["box"][1] < 0.012
                                for line in lines
                            ):
                                continue
                        entry = {"box": region, "lines": [], "method": "изображение"}
                        if ocr and 0.35 < background < 0.995:
                            try:
                                for line in recognize_image(crop):
                                    entry["lines"].append(
                                        dict(line, box=page_box(region, line["box"]))
                                    )
                                entry["method"] = "OCR области"
                            except (OSError, RuntimeError, ValueError) as exc:
                                entry["method"] = "OCR недоступен"
                                entry["warning"] = str(exc)[:180]
                        page_figures.append(entry)
                figures.append(page_figures)
        if not any("warning" in f for page in figures for f in page):
            atomic_json(cache, figures)
    for p, items in zip(doc["pages"], figures):
        p["figures"] = items


def visual_period(doc, n, figure):
    """Ask the local vision model only for the two date controls in a screenshot."""
    from hashlib import sha256
    import base64
    import io
    import json
    from .qwen import base_url, model_id, qwen_message

    img = crop_box(render(doc["path"], n, 4), figure["box"])
    # Zoom the toolbar of a positively identified dashboard; rows of data are excluded.
    img = img.crop((0, 0, img.width, max(1, round(img.height * 0.40))))
    img.thumbnail((1280, 720))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    digest = sha256(f"{base_url()}\n{model_id()}\n".encode())
    digest.update(buf.getvalue())
    cache = CACHE / "qwen-filter-v2" / (digest.hexdigest() + ".json")
    if cache.exists():
        return json.loads(cache.read_text())
    url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    schema = {
        "type": "object",
        "properties": {"start": {"type": "string"}, "end": {"type": "string"}},
        "additionalProperties": False,
    }
    response = qwen_message(
        [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": 'Прочитай только два поля начальной и конечной даты в фильтре Период на панели приложения. Верни JSON {"start":"ДД.ММ.ГГГГ","end":"ДД.ММ.ГГГГ"}. Если хотя бы одна дата неразборчива или пары полей нет, верни {}. Игнорируй даты записей и прочие надписи.',
                    },
                    {"type": "image_url", "image_url": {"url": url}},
                ],
            }
        ],
        schema,
    )
    if not isinstance(response, dict):
        return {}
    atomic_json(cache, response)
    return response


def toolbar_dates(doc, n, figure):
    """Read narrow controls at higher magnification. Dates must share a toolbar."""
    import json
    from hashlib import sha256
    from .extract import ref

    lines = figure["lines"]
    key = sha256(repr((doc["id"], n, figure["box"])).encode()).hexdigest()
    cache = CACHE / "toolbar-v1" / (key + ".json")
    if cache.exists():
        return json.loads(cache.read_text())
    result = {}
    image = render(doc["path"], n, 5)
    for line in lines[:5]:
        text = line["text"].lower()
        if re.search(r"процент дост|процент откры|отправлено.{0,8}проц", text):
            break
        x, y, X, Y = line["box"]
        if X - x < 0.15:
            continue
        bounds = [
            max(0, x - 0.001),
            max(0, y - 0.003),
            min(1, X + 0.001),
            min(1, Y + 0.003),
        ]
        image_line = ImageOps.autocontrast(ImageOps.grayscale(crop_box(image, bounds)))
        zoom = min(2, 4600 / image_line.width)
        zoomed = image_line.resize(
            (
                max(1, round(image_line.width * zoom)),
                max(1, round(image_line.height * zoom)),
            )
        )
        recognized = recognize_image(zoomed)
        for part in recognized:
            text = part["text"]
            if not re.search(
                r"динамика|заказы|показател|фильтр|период|дата и время|рассыл",
                text,
                re.I,
            ):
                continue
            dates = re.findall(r"(?<!\d)([0-3]\d)\.?([01]\d)\.?(20\d\d)(?!\d)", text)
            if len(dates) == 2 and re.search(r"\d{2}\.\d{2}\.20\d{2}", text):
                result = {
                    "dates": [".".join(parts) for parts in dates],
                    "where": ref(doc, n, text, page_box(bounds, part["box"])),
                }
                break
        if result:
            break
    atomic_json(cache, result)
    return result


def check_illustrations(audit, vision):
    from datetime import date
    from .extract import line_ref, ref

    date_re = re.compile(r"(?<!\d)([0-3]\d)\.([01]\d)\.(20\d\d)(?!\d)")

    def parse(s):
        m = date_re.fullmatch(s) if isinstance(s, str) else None
        if m:
            try:
                return date(int(m[3]), int(m[2]), int(m[1]))
            except ValueError:
                pass

    for doc in audit.docs:
        if doc["role"] != "content":
            continue
        pages = doc["pages"]
        requirements = [
            r
            for refs in audit.regs.values()
            for r in refs
            if re.search(
                r"отч[её]т должен.{0,70}иллюстрировать оказанные услуги",
                r["quote"],
                re.I,
            )
        ]
        if (
            requirements
            and len(pages) > 1
            and not any(p.get("figures") or p.get("image") for p in pages[1:])
        ):
            body = next(
                (
                    (n, p["lines"][0])
                    for n, p in enumerate(pages[1:], 2)
                    if p["lines"] and "содержание" not in p["lines"][0]["text"].lower()
                ),
                None,
            )
            if body:
                audit.finding(
                    "content_illustrations",
                    "Проверить иллюстрации оказанных услуг",
                    "Договор требует иллюстрировать услуги. В основной части отчёта не обнаружены растровые изображения. Проверьте также таблицы и векторные схемы.",
                    [requirements[0], line_ref(doc, *body)],
                )
        if not audit.period:
            continue
        mo, yr, anchor = audit.period
        for n, p in enumerate(pages, 1):
            # In a mailing plan, check actual dated rows rather than incidental dates in prose.
            table_lines = [
                line
                for line in p["lines"]
                if re.search(r"массов[а-я]{2,}|рассылк", line["text"], re.I)
                and date_re.search(line["text"])
            ]
            for fig in p.get("figures", []):
                fig_lines = fig["lines"]
                table_context = " ".join(line["text"] for line in fig_lines)
                if re.search(r"задача.{0,60}статус", table_context, re.I) and re.search(
                    r"массовая|рассылк", table_context, re.I
                ):
                    table_lines.extend(
                        line
                        for line in fig_lines
                        if date_re.search(line["text"])
                        and line["box"][1]
                        < fig["box"][1] + 0.65 * (fig["box"][3] - fig["box"][1])
                    )
            outside = [
                line
                for line in table_lines
                if any(
                    (dt.month, dt.year) != (mo, yr)
                    for s in date_re.finditer(line["text"])
                    if (dt := parse(s[0]))
                )
            ]
            if (
                len(
                    {
                        m[0]
                        for line in outside
                        for m in date_re.finditer(line["text"])
                        if (dt := parse(m[0])) and dt.year == yr
                    }
                )
                >= 2
            ):
                audit.finding(
                    "screen_dates",
                    "Даты строк рассылок вне отчётного месяца",
                    f"На странице найдены строки рассылок с датами за пределами {mo:02}.{yr}. Проверьте период таблицы.",
                    [anchor] + [line_ref(doc, n, line) for line in outside[:4]],
                )
            for fig in p.get("figures", []):
                lines = fig["lines"]
                head = " ".join(line["text"] for line in lines[:7]).lower()
                dashboard = (
                    sum(
                        word in head
                        for word in (
                            "процент",
                            "достав",
                            "открыти",
                            "конверс",
                            "статус рассыл",
                            "сводные показатели",
                            "фильтр",
                        )
                    )
                    >= 2
                )
                if not dashboard or "история редактирования" in head:
                    continue
                pair = None
                where = None
                for line in lines[:7]:
                    dates = [parse(m[0]) for m in date_re.finditer(line["text"])]
                    if (
                        len(dates) == 2
                        and all(dates)
                        and re.search(
                            r"фильтр|период|заказы|от .*до |динамика|показатели",
                            line["text"],
                            re.I,
                        )
                    ):
                        pair = dates
                        where = line_ref(doc, n, line)
                        break
                method = "OCR"
                if pair is None:
                    try:
                        fine = toolbar_dates(doc, n, fig)
                    except (OSError, ValueError, RuntimeError) as exc:
                        audit.notes.append(
                            f"Повторный OCR панели, с. {n}: {str(exc)[:100]}"
                        )
                        fine = {}
                    candidate = [parse(s) for s in fine.get("dates", [])]
                    if len(candidate) == 2 and all(candidate):
                        pair, where = candidate, fine["where"]
                if pair is None and vision:
                    try:
                        result = visual_period(doc, n, fig)
                    except (OSError, ValueError, KeyError, TimeoutError) as e:
                        audit.notes.append(
                            f"Визуальная модель недоступна на с. {n}: {str(e)[:110]}"
                        )
                        vision = False
                        continue
                    pair = [parse(result.get(k)) for k in ("start", "end")]
                    if not all(pair):
                        continue
                    method = "Qwen, требуется сверка"
                    where = ref(
                        doc,
                        n,
                        "Панель фильтра на скриншоте",
                        page_box(fig["box"], (0, 0, 1, 0.4)),
                    )
                if not pair or pair[0] > pair[1]:
                    continue
                audit.fact(
                    "Фильтр скриншота",
                    method,
                    where,
                    start=pair[0].isoformat(),
                    end=pair[1].isoformat(),
                )
                # A partially overlapping range can be intentional (e.g. cumulative report).
                from calendar import monthrange

                if pair[1] < date(yr, mo, 1) or pair[0] > date(
                    yr, mo, monthrange(yr, mo)[1]
                ):
                    audit.finding(
                        "filter_period",
                        "Период фильтра скриншота расходится с отчётным",
                        f"Фильтр {pair[0]:%d.%m.%Y} – {pair[1]:%d.%m.%Y}, отчётный месяц {mo:02}.{yr}. Источник чтения: {method}.",
                        [where, anchor],
                    )
