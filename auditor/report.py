import base64
import html
import io
import os
import shutil
from collections import Counter

from PIL import ImageDraw
from .extract import render, atomic_json

CSS = """
*{box-sizing:border-box}body{margin:0;background:#f4f4ee;color:#192f31;font:16px/1.5 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif}main{max-width:1120px;margin:0 auto;padding:40px 30px 64px}header{border-bottom:1px solid #aeb8af;padding-bottom:22px;margin-bottom:25px}h1{font-family:Georgia,serif;font-weight:500;line-height:1.08;font-size:clamp(34px,5vw,58px);margin:14px 0}h2{font-size:23px;margin:30px 0 12px}h3{margin:4px 0 6px;font-size:18px}p{margin:7px 0}a{color:#145e60;text-underline-offset:3px}article,fieldset,.panel{background:#fff;border:1px solid #d5dad3;border-radius:8px;padding:18px 22px;margin:12px 0}small,.muted{color:#536462}.metrics,.sources{display:flex;flex-wrap:wrap;gap:12px}.metrics div{padding:9px 16px 9px 0;min-width:120px}.metrics b{display:block;font:32px Georgia,serif}.source{border-left:3px solid #6f9890;padding:7px 12px;background:#f1f5f0;flex:1;min-width:210px;overflow-wrap:anywhere}.source img{display:block;width:100%;max-height:180px;object-fit:contain;object-position:left;margin:6px 0}.level{font-size:12px;color:#7a4125;font-weight:700}.sources{margin-top:12px}details{margin:12px 0}summary{cursor:pointer;font-weight:600}table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:8px;border-bottom:1px solid #dce1db;vertical-align:top}button,.button{border:0;border-radius:6px;background:#195854;color:white;padding:11px 17px;font:inherit;cursor:pointer;text-decoration:none;display:inline-block}fieldset{min-width:0}input,select{font:inherit;max-width:100%}label{display:block;margin:10px 0}.inline{display:inline-block;margin-right:18px}.scroll{overflow:auto}.err{color:#932f26}@media(max-width:600px){main{padding:20px 14px}article,.panel{padding:14px}.source{min-width:100%}}"""
esc = html.escape


def layout(title, body, *, styles=""):
    return (
        '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'
        + esc(title)
        + "</title><style>"
        + CSS
        + styles
        + "</style><main>"
        + body
        + "</main></html>"
    )


def save_report(a, out, mode, qwen_status):
    out.mkdir(parents=True, exist_ok=True)
    (out / "sources").mkdir(exist_ok=True)
    docs = {}
    counts = Counter()
    for d in a.docs:
        target = out / "sources" / (d["id"] + ".pdf")
        if not target.exists() or os.path.samefile(d["path"], target):
            stage = target.with_suffix(".part")
            shutil.copyfile(d["path"], stage)
            stage.replace(target)
        methods = Counter(p["method"] for p in d["pages"])
        counts.update(methods)
        docs[d["id"]] = {
            "name": d["name"],
            "file": "sources/" + target.name,
            "role": d["role"],
            "pages": len(d["pages"]),
            "methods": dict(methods),
            "unread": [
                i
                for i, p in enumerate(d["pages"], 1)
                if p["method"] not in ("PDF", "OCR")
            ],
            "figure_regions": sum(len(p.get("figures", [])) for p in d["pages"]),
            "figure_ocr": sum(
                bool(f["lines"]) for p in d["pages"] for f in p.get("figures", [])
            ),
            "figure_errors": sum(
                "warning" in f for p in d["pages"] for f in p.get("figures", [])
            ),
            "mixed": [
                i
                for i, p in enumerate(d["pages"], 1)
                if p["method"] == "PDF" and p["image"]
            ],
        }
    report = {
        "schema": 1,
        "documents": docs,
        "models": {"matching": mode, "qwen": qwen_status},
        "findings": a.findings,
        "facts": a.facts,
        "matches": a.matches,
        "notes": a.notes,
        "pages": dict(counts),
    }
    atomic_json(out / "report.json", report)

    def link(r):
        d = docs[r["doc"]]
        return f'<a href="{d["file"]}#page={r["page"]}" target="_blank">{esc(d["name"])} · с. {r["page"]}</a>'

    def source(r):
        d = docs[r["doc"]]
        img = render(out / d["file"], r["page"], 1.45)
        w, h = img.size
        x, y, X, Y = [int(n * k) for n, k in zip(r["box"], (w, h, w, h))]
        x, X = max(0, min(w - 1, x)), max(1, min(w, X))
        y, Y = max(0, min(h - 1, y)), max(1, min(h, Y))
        if x >= X or y >= Y:
            return '<div class="source">' + link(r) + "</div>"
        draw = ImageDraw.Draw(img)
        draw.rectangle((x, y, X, Y), outline="#cc651a", width=2)
        crop = img.crop(
            (max(0, x - 22), max(0, y - 18), min(w, X + 22), min(h, Y + 18))
        )
        crop.thumbnail((850, 330))
        buf = io.BytesIO()
        crop.save(buf, "PNG")
        data = base64.b64encode(buf.getvalue()).decode()
        return (
            '<div class="source">'
            + link(r)
            + f'<img alt="Выделенный фрагмент" src="data:image/png;base64,{data}"><small>{esc(r["quote"])}</small></div>'
        )

    cards = []
    for f in a.findings:
        cards.append(
            '<article><span class="level">'
            + esc(f["severity"])
            + " критичность</span><h3>"
            + esc(f["title"])
            + "</h3><p>"
            + esc(f["detail"])
            + '</p><div class="sources">'
            + "".join(source(r) for r in f["evidence"])
            + "</div></article>"
        )
    rows = []
    for f in a.facts:
        values = ", ".join(
            f"{label} {f[k]}"
            for k, label in [
                ("qty", "количество"),
                ("unit", "ед."),
                ("hours", "часы"),
                ("rate", "ставка"),
                ("planned", "по договору"),
                ("actual", "факт"),
                ("amount", "сумма"),
                ("currency", "валюта"),
                ("start", "с"),
                ("end", "по"),
                ("value", "значение"),
            ]
            if f.get(k) is not None
        )
        rows.append(
            "<tr><td>"
            + esc(f["kind"])
            + "</td><td>"
            + esc(f["name"])
            + "</td><td>"
            + esc(values)
            + "</td><td>"
            + link(f["evidence"])
            + "</td></tr>"
        )
    matches = []
    for m in a.matches:
        evidence = (
            "<p>"
            + link(m["evidence"][0])
            + "<br><small>"
            + esc(m["evidence"][0]["quote"])
            + "</small></p>"
        )
        for candidate in m.get(
            "candidates", [{"evidence": r} for r in m["evidence"][1:]]
        ):
            r = candidate["evidence"]
            scores = candidate.get("nli", {})
            label = " · ".join(
                f"{name} {scores[k]:.0%}"
                for k, name in [
                    ("entailment", "поддержка"),
                    ("neutral", "нейтрально"),
                    ("contradiction", "противоречие"),
                ]
                if k in scores
            )
            evidence += (
                "<p>"
                + esc(candidate.get("type", ""))
                + " "
                + link(r)
                + "<br><small>"
                + esc(r["quote"])
                + "</small><br>"
                + esc(label)
                + "</p>"
            )
        matches.append(
            "<details><summary>"
            + esc(m["work"] + " · " + m.get("target", m["method"]))
            + "</summary><small>"
            + esc(m["method"] + " · " + m.get("status", "Связано по реквизитам"))
            + "</small>"
            + evidence
            + "</details>"
        )
    models = esc(mode + " · Qwen: " + qwen_status)
    cover = []
    for d in docs.values():
        text = ", ".join(f"{m} — {v}" for m, v in d["methods"].items())
        caveat = (
            (" · требуют чтения: " + ", ".join(map(str, d["unread"])))
            if d["unread"]
            else ""
        )
        mixed = (
            (
                " · смешанные страницы (прочитан текстовый слой): "
                + ", ".join(map(str, d["mixed"]))
            )
            if d["mixed"]
            else ""
        )
        cover.append(
            "<p>"
            + esc(d["name"])
            + "<br><small>"
            + esc(
                text
                + caveat
                + mixed
                + (
                    f" · Областей иллюстраций: {d['figure_regions']}, с распознанным текстом: {d['figure_ocr']}, с ошибкой OCR: {d['figure_errors']}"
                    if d["figure_regions"]
                    else ""
                )
            )
            + "</small></p>"
        )
    body = '<header><small>МЭЦ / Первичная проверка</small><h1>Отчёт по комплекту</h1><a href="report.json" download>Скачать JSON</a></header>'
    body += (
        '<div class="metrics">'
        + "".join(
            f"<div><b>{v}</b>{k}</div>"
            for k, v in [
                ("документов", len(docs)),
                ("страниц", sum(counts.values())),
                ("замечаний", len(a.findings)),
                ("извлечённых записей", len(a.facts)),
            ]
        )
        + "</div>"
    )
    if a.notes:
        body += (
            '<section class="panel"><h3>Ограничения этой проверки</h3>'
            + "".join("<p>" + esc(note) + "</p>" for note in a.notes)
            + "</section>"
        )
    body += "<h2>Замечания для проверки</h2>" + (
        "".join(cards) or "<p>По выполненным проверкам замечаний нет.</p>"
    )
    body += (
        f'<details class="panel"><summary>Извлечённые данные · {len(rows)}</summary><div class="scroll"><table><tr><th>Источник</th><th>Позиция</th><th>Значения</th><th>Фрагмент</th></tr>'
        + "".join(rows)
        + "</table></div></details>"
    )
    body += (
        f'<details class="panel"><summary>Сопоставления · {len(matches)}</summary>'
        + "".join(matches)
        + "</details>"
    )
    body += (
        '<details class="panel"><summary>Покрытие и модели</summary><p>'
        + models
        + "</p>"
        + "".join(cover)
        + "".join("<p>" + esc(v) + "</p>" for v in a.notes)
        + "</details>"
    )
    stage = out / "report.html.part"
    stage.write_text(
        layout("Отчёт по комплекту", body), encoding="utf-8"
    )
    stage.replace(out / "report.html")
    return report
