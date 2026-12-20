import base64
import html
import io
import json
import os
import shutil
import threading
from collections import Counter
from pathlib import Path

from PIL import ImageDraw
from .extract import render, atomic_json

CSS = """
*{box-sizing:border-box}body{margin:0;background:#f4f4ee;color:#192f31;font:16px/1.5 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif}main{max-width:1120px;margin:0 auto;padding:40px 30px 64px}header{border-bottom:1px solid #aeb8af;padding-bottom:22px;margin-bottom:25px}h1{font-family:Georgia,serif;font-weight:500;line-height:1.08;font-size:clamp(34px,5vw,58px);margin:14px 0}h2{font-size:23px;margin:30px 0 12px}h3{margin:4px 0 6px;font-size:18px}p{margin:7px 0}a{color:#145e60;text-underline-offset:3px}article,fieldset,.panel{background:#fff;border:1px solid #d5dad3;border-radius:8px;padding:18px 22px;margin:12px 0}small,.muted{color:#536462}.metrics,.sources{display:flex;flex-wrap:wrap;gap:12px}.metrics div{padding:9px 16px 9px 0;min-width:120px}.metrics b{display:block;font:32px Georgia,serif}.source{border-left:3px solid #6f9890;padding:7px 12px;background:#f1f5f0;flex:1;min-width:210px;overflow-wrap:anywhere}.source img{display:block;width:100%;max-height:180px;object-fit:contain;object-position:left;margin:6px 0;cursor:zoom-in}.detail{white-space:pre-line}.shot{display:block;width:100%;padding:0;border:0;background:transparent;cursor:zoom-in}.lightbox{position:fixed;inset:0;background:#102022d9;display:none;align-items:center;justify-content:center;padding:24px;z-index:20}.lightbox.open{display:flex}.lightbox img{width:min(96vw,1400px);max-height:92vh;object-fit:contain;background:#fff;border:3px solid #cc651a}.compare{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:16px;align-items:start}.viewer{background:#fff;border:1px solid #d5dad3;border-radius:8px;overflow:hidden}.viewer.focus{outline:3px solid #195854;outline-offset:2px}.viewer-bar{display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:10px 12px;border-bottom:1px solid #d5dad3;background:#f7f8f4}.viewer-bar strong{flex:1;min-width:140px}.viewer-bar span{color:#536462}.viewer-bar button{padding:6px 10px}.pages{height:min(78vh,980px);overflow:auto;background:#e7ebe4;padding:10px}.page{margin:0 0 12px;background:#fff;border:1px solid #d5dad3}.page figcaption{padding:6px 10px;color:#536462;font-size:13px}.page img{display:block;width:100%;height:auto;min-height:420px;background:#fff;cursor:zoom-in}.level{font-size:12px;color:#7a4125;font-weight:700}.sources{margin-top:12px}details{margin:12px 0}summary{cursor:pointer;font-weight:600}table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:8px;border-bottom:1px solid #dce1db;vertical-align:top}button,.button{border:0;border-radius:6px;background:#195854;color:white;padding:11px 17px;font:inherit;cursor:pointer;text-decoration:none;display:inline-block}.shot{display:block;width:100%;padding:0;border:0;border-radius:0;background:transparent;color:inherit}fieldset{min-width:0}input,select{font:inherit;max-width:100%}label{display:block;margin:10px 0}.inline{display:inline-block;margin-right:18px}.scroll{overflow:auto}.err{color:#932f26}@media(max-width:600px){main{padding:20px 14px}article,.panel{padding:14px}.source{min-width:100%}}"""
esc = html.escape

LIGHTBOX = """
<div class="lightbox" id="lightbox" hidden><img alt="Крупный фрагмент"></div>
<script>
(() => {
  const box = document.getElementById("lightbox");
  const picture = box.querySelector("img");
  function openShot(src, alt) {
    picture.src = src;
    picture.alt = alt || "Крупный фрагмент";
    box.hidden = false;
    box.classList.add("open");
  }
  function closeShot() {
    box.classList.remove("open");
    box.hidden = true;
    picture.removeAttribute("src");
  }
  document.addEventListener("click", (event) => {
    const img = event.target.closest(".source img, .page img");
    if (img) {
      event.preventDefault();
      openShot(img.src, img.alt);
      return;
    }
    if (event.target === box) closeShot();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeShot();
  });
  if (location.protocol.startsWith("http")) {
    document.querySelectorAll("a[data-view]").forEach((link) => {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        location.href = link.dataset.view;
      });
    });
  }
})();
</script>
"""


def format_detail(detail):
    text = (detail or "").replace("\r\n", "\n")
    marker = " По калькуляции: "
    ending = ". Распределение в документе не показано."
    if "\n" not in text and marker in text and text.endswith(ending):
        head, rest = text.split(marker, 1)
        body = rest[: -len(ending)]
        items = [item.strip() for item in body.split(";") if item.strip()]
        text = (
            head.rstrip(".")
            + ".\nПо калькуляции:\n"
            + "\n".join(items)
            + "\nРаспределение в документе не показано."
        )
    return esc(text)


def draw_boxes(img, boxes):
    w, h = img.size
    draw = ImageDraw.Draw(img)
    for box in boxes:
        x, y, X, Y = [int(n * k) for n, k in zip(box, (w, h, w, h))]
        x, X = max(0, min(w - 1, x)), max(1, min(w, X))
        y, Y = max(0, min(h - 1, y)), max(1, min(h, Y))
        if x < X and y < Y:
            draw.rectangle((x, y, X, Y), outline="#cc651a", width=3)
    return img


SHEET_CACHE = {}
SHEET_LOCK = threading.Lock()


def render_sheet(folder, report, finding_index, doc_id, page):
    key = (str(folder), finding_index, doc_id, page)
    with SHEET_LOCK:
        cached = SHEET_CACHE.get(key)
        if cached:
            return cached
    finding = report["findings"][finding_index]
    doc = report["documents"][doc_id]
    boxes = [
        item["box"]
        for item in finding["evidence"]
        if item["doc"] == doc_id and item["page"] == page
    ]
    img = render(Path(folder) / doc["file"], page, 1.7)
    draw_boxes(img, boxes)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    data = buf.getvalue()
    with SHEET_LOCK:
        SHEET_CACHE[key] = data
    return data


def comparison_docs(finding, focus):
    evidence = finding["evidence"]
    if not evidence:
        return []
    focus = max(0, min(focus, len(evidence) - 1))
    order = [focus] + [i for i in range(len(evidence)) if i != focus]
    docs = []
    seen = set()
    for index in order:
        item = evidence[index]
        if item["doc"] in seen:
            continue
        seen.add(item["doc"])
        docs.append((item["doc"], item["page"], index == focus))
    return docs


VIEWER = """
<script>
(() => {
  function currentPage(pages) {
    const mark = pages.scrollTop + pages.clientHeight / 3;
    let current = 1;
    pages.querySelectorAll(".page").forEach((page, index) => {
      if (page.offsetTop - pages.offsetTop <= mark) current = index + 1;
    });
    return current;
  }
  function showPage(viewer, number) {
    const pages = viewer.querySelector(".pages");
    const total = pages.querySelectorAll(".page").length;
    const next = Math.max(1, Math.min(total, number));
    const target = pages.querySelectorAll(".page")[next - 1];
    if (target) pages.scrollTop = target.offsetTop - pages.offsetTop;
    viewer.querySelector("[data-page]").textContent = "с. " + next + " из " + total;
  }
  document.querySelectorAll(".viewer").forEach((viewer) => {
    const pages = viewer.querySelector(".pages");
    const start = Number(viewer.dataset.start || "1");
    let holdStart = true;
    const fitPages = () => {
      const sample = [...pages.querySelectorAll("img")].find(
        (img) => img.naturalWidth && img.naturalHeight
      );
      if (!sample) return;
      const ratio = sample.naturalHeight / sample.naturalWidth;
      pages.querySelectorAll("img").forEach((img) => {
        img.style.minHeight = Math.round(img.clientWidth * ratio) + "px";
      });
    };
    const jump = () => {
      fitPages();
      if (holdStart) showPage(viewer, start);
    };
    const release = () => {
      holdStart = false;
    };
    const loadVisible = () => {
      const top = pages.scrollTop - pages.clientHeight;
      const bottom = pages.scrollTop + pages.clientHeight * 2;
      pages.querySelectorAll(".page").forEach((page) => {
        const img = page.querySelector("img");
        if (!img.dataset.src || img.getAttribute("src")) return;
        const pageTop = page.offsetTop - pages.offsetTop;
        const pageBottom = pageTop + page.offsetHeight;
        if (pageBottom >= top && pageTop <= bottom) {
          img.addEventListener("load", jump, { once: true });
          img.src = img.dataset.src;
        }
      });
    };
    jump();
    loadVisible();
    pages.addEventListener("scroll", loadVisible);
    pages.addEventListener("wheel", release, { once: true, passive: true });
    pages.addEventListener("pointerdown", release, { once: true });
    pages.addEventListener("scroll", () => {
      const total = pages.querySelectorAll(".page").length;
      viewer.querySelector("[data-page]").textContent =
        "с. " + currentPage(pages) + " из " + total;
    });
    viewer.querySelector("[data-step='-1']").addEventListener("click", () => {
      release();
      showPage(viewer, currentPage(pages) - 1);
    });
    viewer.querySelector("[data-step='1']").addEventListener("click", () => {
      release();
      showPage(viewer, currentPage(pages) + 1);
    });
  });
})();
</script>
"""


def comparison_html(ident, report, finding_index, focus):
    finding = report["findings"][finding_index]
    docs = report["documents"]
    viewers = []
    for doc_id, page, is_focus in comparison_docs(finding, focus):
        doc = docs[doc_id]
        total = doc["pages"]
        pages = []
        for number in range(1, total + 1):
            pages.append(
                f'<figure class="page" id="p-{doc_id}-{number}">'
                + f"<figcaption>с. {number}</figcaption>"
                + f'<img alt="{esc(doc["name"])} · с. {number}" '
                + f'data-src="sheet/{finding_index}/{doc_id}/{number}.png">'
                + "</figure>"
            )
        viewers.append(
            '<section class="viewer'
            + (" focus" if is_focus else "")
            + f'" data-start="{page}">'
            + '<div class="viewer-bar"><strong>'
            + esc(doc["name"])
            + "</strong><span data-page>с. "
            + str(page)
            + " из "
            + str(total)
            + '</span><button type="button" data-step="-1">Назад</button>'
            + '<button type="button" data-step="1">Вперёд</button></div>'
            + '<div class="pages">'
            + "".join(pages)
            + "</div></section>"
        )
    body = (
        "<header><small>Сравнение фрагментов</small><h1>"
        + esc(finding["title"])
        + f'</h1><p><a href="/reports/{esc(ident)}">К отчёту</a></p></header>'
        + '<p class="detail">'
        + format_detail(finding["detail"])
        + "</p><div class=\"compare\">"
        + "".join(viewers)
        + "</div>"
        + LIGHTBOX
        + VIEWER
    )
    return layout(
        "Сравнение · " + finding["title"],
        body,
        styles="main{max-width:1600px}",
    )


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
    write_html(report, out)
    return report


def write_html(report, out):
    out = Path(out)
    docs = report["documents"]

    def link(r, finding=None, focus=None):
        d = docs[r["doc"]]
        pdf = f'{d["file"]}#page={r["page"]}'
        label = f'{esc(d["name"])} · с. {r["page"]}'
        if finding is None:
            return f'<a href="{pdf}" target="_blank">{label}</a>'
        view = f"view?finding={finding}&focus={focus}"
        return f'<a href="{pdf}" data-view="{view}" target="_blank">{label}</a>'

    def source(r, finding, focus):
        d = docs[r["doc"]]
        img = render(out / d["file"], r["page"], 1.45)
        w, h = img.size
        x, y, X, Y = [int(n * k) for n, k in zip(r["box"], (w, h, w, h))]
        x, X = max(0, min(w - 1, x)), max(1, min(w, X))
        y, Y = max(0, min(h - 1, y)), max(1, min(h, Y))
        if x >= X or y >= Y:
            return '<div class="source">' + link(r, finding, focus) + "</div>"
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
            + link(r, finding, focus)
            + f'<button type="button" class="shot"><img alt="Выделенный фрагмент" src="data:image/png;base64,{data}"></button>'
            + f'<small>{esc(r["quote"])}</small></div>'
        )

    cards = []
    for finding_index, f in enumerate(report["findings"]):
        cards.append(
            '<article><span class="level">'
            + esc(f["severity"])
            + " критичность</span><h3>"
            + esc(f["title"])
            + '</h3><p class="detail">'
            + format_detail(f["detail"])
            + '</p><div class="sources">'
            + "".join(
                source(r, finding_index, focus)
                for focus, r in enumerate(f["evidence"])
            )
            + "</div></article>"
        )
    rows = []
    for f in report["facts"]:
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
    for m in report["matches"]:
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
    models = esc(report["models"]["matching"] + " · Qwen: " + report["models"]["qwen"])
    cover = []
    counts = report["pages"]
    for d in docs.values():
        text = ", ".join(f"{m} — {v}" for m, v in d["methods"].items())
        caveat = (
            (" · требуют чтения: " + ", ".join(map(str, d.get("unread", []))))
            if d.get("unread")
            else ""
        )
        mixed = (
            (
                " · смешанные страницы (прочитан текстовый слой): "
                + ", ".join(map(str, d.get("mixed", [])))
            )
            if d.get("mixed")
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
                    f" · Областей иллюстраций: {d.get('figure_regions', 0)}, с распознанным текстом: {d.get('figure_ocr', 0)}, с ошибкой OCR: {d.get('figure_errors', 0)}"
                    if d.get("figure_regions")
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
                ("замечаний", len(report["findings"])),
                ("извлечённых записей", len(report["facts"])),
            ]
        )
        + "</div>"
    )
    if report["notes"]:
        body += (
            '<section class="panel"><h3>Ограничения этой проверки</h3>'
            + "".join("<p>" + esc(note) + "</p>" for note in report["notes"])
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
        + "".join("<p>" + esc(v) + "</p>" for v in report["notes"])
        + "</details>"
        + LIGHTBOX
    )
    stage = out / "report.html.part"
    stage.write_text(
        layout("Отчёт по комплекту", body), encoding="utf-8"
    )
    stage.replace(out / "report.html")


def rewrite_html(folder):
    folder = Path(folder)
    report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    write_html(report, folder)
    return report
