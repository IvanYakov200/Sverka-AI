import json
import os
import re
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from .paths import EXAMPLES, RUNS, UPLOADS
from .report import comparison_html, esc, layout, render_sheet
from .runner import run, samples

SITE_STYLES = """
.site-nav { display: flex; flex-wrap: wrap; gap: .4rem; margin-bottom: 1.5rem; }
.site-nav a { padding: .4rem .75rem; border-radius: 6px; font-weight: 600; text-decoration: none; }
.site-nav a:hover { text-decoration: underline; }
.site-nav a[aria-current] { color: #173e3b; background: #e0e9df; }
.report-list {
  list-style: none;
  margin: .75rem 0 1.5rem;
  padding: 0;
  border: 1px solid #d5dad3;
  border-radius: 8px;
  background: #fff;
}
.report-list li + li { border-top: 1px solid #dce1db; }
.report-list a {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: baseline;
  gap: .15rem 1rem;
  padding: .75rem 1rem;
  text-decoration: none;
  overflow-wrap: anywhere;
}
.report-list a:hover span { text-decoration: underline; }
"""

JOB_STYLES = """
.job-loader {
  width: min(100%, 16rem);
  height: .75rem;
  margin: 1.5rem 0 .75rem;
  overflow: hidden;
  border: 1px solid #89a645;
  border-radius: 999px;
  background: #203638;
}
.job-loader::before {
  content: "";
  display: block;
  width: 33.333%;
  height: 100%;
  border-radius: inherit;
  background: #acd34c;
  box-shadow: 0 0 .9rem #acd34caa;
  animation: job-sweep 1.15s ease-in-out infinite alternate;
}
#job-status { overflow-wrap: anywhere; }
@keyframes job-sweep {
  to { transform: translateX(200%); }
}
@media (prefers-reduced-motion: reduce) {
  .job-loader::before { animation: none; }
}
"""

JOB_POLL = """<script>
  const statusLabel = document.getElementById("job-status");
  const loader = document.querySelector(".job-loader");

  async function refreshJob() {
    try {
      const response = await fetch(location.pathname + "/status", {cache: "no-store"});
      if (!response.ok) throw new Error("Could not fetch job status");
      const job = await response.json();
      if (job.state === "done") {
        location.reload();
        return;
      }
      if (statusLabel.textContent !== job.label) statusLabel.textContent = job.label;
      if (job.state !== "working") {
        loader.hidden = true;
        return;
      }
    } catch {
      // Continue polling if the connection is interrupted.
    }
    setTimeout(refreshJob, 1800);
  }

  setTimeout(refreshJob, 1800);
</script>"""

app = FastAPI(title="Аудитор МЭЦ", docs_url=None, redoc_url=None)
pool = ThreadPoolExecutor(max_workers=1)
jobs = {}
lock = threading.Lock()
REPORT_ID = re.compile(r"[a-zA-Z0-9_-]+")


def navigation(current):
    links = [("/", "Новая проверка"), ("/reports", "Отчёты")]
    items = []
    for href, label in links:
        active = ' aria-current="location"' if current == href else ""
        items.append(f'<a href="{href}"{active}>{label}</a>')
    return (
        '<nav class="site-nav" aria-label="Основная навигация">'
        + "".join(items)
        + "</nav>"
    )


def web_page(title, body, current, *, styles=""):
    return layout(title, navigation(current) + body, styles=SITE_STYLES + styles)


def form_page():
    kits = samples()
    default = next((i for i, k in enumerate(kits) if "С ошибками" in k[0]), 0)
    opts = "".join(
        f'<option value="{i}" {("selected" if i == default else "")}>{esc(k[0])}</option>'
        for i, k in enumerate(kits)
    )
    mlq = (
        '<label><input type="checkbox" name="qwen" value="1" '
        + ("checked " if os.environ.get("AUDIT_QWEN") == "1" else "")
        + "> Извлекать поля через локальную Qwen</label>"
    )
    demo = (
        '<p><a href="/reports/case-1-errors">Открыть готовый пример отчёта</a></p>'
        if (EXAMPLES / "case-1-errors" / "report.html").is_file()
        else ""
    )
    sample_form = (
        '<form method="post" action="/sample" class="panel"><h2>Примеры МЭЦ</h2><label>Комплект <select name="sample">'
        + opts
        + "</select></label>"
        + mlq
        + "<button>Проверить комплект</button>"
        + demo
        + "</form>"
    )
    return web_page(
        "Аудитор МЭЦ",
        """<header><small>МЭЦ / Отчётность подрядчиков</small><h1>Проверка комплекта</h1><p>Сверьте работы, затраты и подтверждающие документы за один отчётный период.</p></header>"""
        + (sample_form if kits else "")
        + '<form method="post" enctype="multipart/form-data" action="/upload" class="panel"><h2>Свои документы</h2><label>Договор с приложениями <input type="file" accept=".pdf" name="contract" required></label>'
        + '<label>Отчёты и первичные документы <input type="file" name="documents" accept=".pdf" multiple required></label>'
        + mlq
        + "<button>Загрузить и проверить</button></form>",
        "/",
    )


@app.get("/", response_class=HTMLResponse)
def home():
    return form_page()


def report_links(paths):
    rows = []
    for path in paths:
        ident = path.parent.name
        case = re.fullmatch(r"case-(\d+)-(errors|accepted)", ident)
        detail = ""
        if case:
            version = "С ошибками" if case[2] == "errors" else "Принятый комплект"
            title = f"Договор {case[1]} · {version}"
        else:
            title = f"Проверка {ident}"
            try:
                report = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
                for document in report.get("documents", {}).values():
                    name = document.get("name")
                    if (
                        document.get("role") == "contract"
                        and isinstance(name, str)
                        and name
                    ):
                        title = name
                        detail = f"<small>{ident}</small>"
                        break
            except (OSError, ValueError, AttributeError):
                pass
        rows.append(
            f'<li><a href="/reports/{ident}"><span>{esc(title)}</span>{detail}</a></li>'
        )
    return '<ul class="report-list">' + "".join(rows) + "</ul>" if rows else ""


def saved_reports(folder):
    return (
        path for path in folder.glob("*/report.html")
        if REPORT_ID.fullmatch(path.parent.name) and path.is_file()
    )


@app.get("/reports", response_class=HTMLResponse)
def reports():
    with lock:
        incomplete = {ident for ident, (state, _) in jobs.items() if state != "done"}
    runs = sorted(
        (path for path in saved_reports(RUNS) if path.parent.name not in incomplete),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    examples = sorted(saved_reports(EXAMPLES))
    body = "<h1>Отчёты</h1>" + (report_links(runs) or "<p>Сохранённых проверок пока нет.</p>")
    if examples:
        body += "<h2>Примеры МЭЦ</h2>" + report_links(examples)
    return web_page("Отчёты", body, "/reports")


def submit(ident, contract, files, qwen):
    out = RUNS / ident

    def update(status):
        with lock:
            jobs[ident] = ("working", status)

    def task():
        try:
            run(contract, files, out, qwen=qwen, progress=update)
            with lock:
                jobs[ident] = ("done", "Готово")
        except Exception as e:
            with lock:
                jobs[ident] = ("failed", str(e))

    update("В очереди")
    pool.submit(task)
    return RedirectResponse("/reports/" + ident, status_code=303)


@app.post("/sample")
def from_sample(sample: int = Form(...), qwen: bool = Form(False)):
    choices = samples()
    if not 0 <= sample < len(choices):
        raise HTTPException(400, "Неизвестный комплект")
    label, c, files = choices[sample]
    return submit(uuid.uuid4().hex[:12], c, files, qwen)


@app.post("/upload")
def upload(
    contract: UploadFile = File(...),
    documents: list[UploadFile] = File(...),
    qwen: bool = Form(False),
):
    ident = uuid.uuid4().hex[:12]
    folder = UPLOADS / ident
    folder.mkdir(parents=True, exist_ok=False)
    paths = []
    try:
        for i, u in enumerate([contract, *documents]):
            name = Path(u.filename or "").name
            if not name.lower().endswith(".pdf") or b"%PDF-" not in u.file.read(1024):
                raise HTTPException(400, "Нужны файлы PDF")
            u.file.seek(0)
            group = folder / "documents" / str(i) if i else folder / "contract"
            p = group / name
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("wb") as target:
                shutil.copyfileobj(u.file, target)
            paths.append(p)
    except Exception:
        if folder.exists():
            shutil.rmtree(folder)
        raise
    return submit(ident, paths[0], paths[1:], qwen)


def get_job_status(ident):
    with lock:
        return jobs.get(ident, ("unknown", "Запуск не найден"))


def find_report_file(ident, asset):
    if REPORT_ID.fullmatch(ident):
        for root in (EXAMPLES, RUNS):
            path = root / ident / asset
            if path.is_file():
                return path
    return None


def load_report(ident):
    path = find_report_file(ident, "report.json")
    if not path:
        raise HTTPException(404)
    return path.parent, json.loads(path.read_text(encoding="utf-8"))


@app.get("/reports/{ident}/status")
def job_status(ident: str):
    state, label = get_job_status(ident)
    if state == "unknown" and find_report_file(ident, "report.html"):
        state, label = "done", "Готово"
    return JSONResponse(
        {"state": state, "label": label},
        headers={"Cache-Control": "no-store"},
    )


@app.get("/reports/{ident}/view", response_class=HTMLResponse)
def finding_view(ident: str, finding: int = 0, focus: int = 0):
    folder, report = load_report(ident)
    if not 0 <= finding < len(report.get("findings", [])):
        raise HTTPException(404)
    document = comparison_html(ident, report, finding, focus)
    document = document.replace(
        "<title>", f'<base href="/reports/{ident}/"><title>', 1
    )
    return document.replace(
        "</style><main>", SITE_STYLES + "</style><main>" + navigation("/reports"), 1
    )


@app.get("/reports/{ident}/sheet/{finding}/{doc_id}/{page}.png")
def finding_sheet(ident: str, finding: int, doc_id: str, page: int):
    folder, report = load_report(ident)
    docs = report.get("documents", {})
    if (
        not 0 <= finding < len(report.get("findings", []))
        or doc_id not in docs
        or not 1 <= page <= docs[doc_id]["pages"]
        or not re.fullmatch(r"[0-9a-f]{16}", doc_id)
    ):
        raise HTTPException(404)
    return Response(
        render_sheet(folder, report, finding, doc_id, page),
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@app.get("/reports/{ident}/", include_in_schema=False)
def report_page_slash(ident: str):
    return RedirectResponse(f"/reports/{ident}")


@app.get("/reports/{ident}", response_class=HTMLResponse)
def report_page(ident: str):
    state, label = get_job_status(ident)
    if state not in ("working", "failed"):
        path = find_report_file(ident, "report.html")
        if path:
            document = path.read_text(encoding="utf-8")
            # Resolve the stored report's relative assets at its extensionless route.
            document = document.replace(
                "<title>", f'<base href="/reports/{ident}/"><title>', 1
            )
            return document.replace(
                "</style><main>", SITE_STYLES + "</style><main>" + navigation("/reports"), 1
            )
        return HTMLResponse(
            web_page("Отчёт не найден", "<h1>Отчёт не найден</h1>", "/reports"),
            status_code=404,
        )
    body = "<h1>Проверка документов</h1>"
    if state == "working":
        body += '<div class="job-loader" aria-hidden="true"></div>'
    body += f'<p id="job-status" role="status">{esc(label)}</p>'
    if state == "working":
        return HTMLResponse(
            web_page("Проверка документов", body + JOB_POLL, "/reports", styles=JOB_STYLES),
            headers={"Cache-Control": "no-store"},
        )
    return web_page("Проверка документов", body, "/reports")


@app.get("/jobs/{ident}", include_in_schema=False)
def legacy_job(ident: str):
    if not REPORT_ID.fullmatch(ident):
        raise HTTPException(404)
    return RedirectResponse(f"/reports/{ident}")


@app.get("/reports/{ident}/{asset:path}")
def report(ident: str, asset: str):
    if not REPORT_ID.fullmatch(ident):
        raise HTTPException(404)
    if asset == "report.html":
        return RedirectResponse(f"/reports/{ident}")
    if not re.fullmatch(r"report\.json|sources/[0-9a-f]{16}\.pdf", asset):
        raise HTTPException(404)
    path = find_report_file(ident, asset)
    if not path:
        raise HTTPException(404)
    return FileResponse(path)
