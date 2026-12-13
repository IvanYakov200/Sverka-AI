import os
import re
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from .paths import EXAMPLES, RUNS, UPLOADS
from .report import esc, layout
from .runner import run, samples

app = FastAPI(title="Аудитор МЭЦ", docs_url=None, redoc_url=None)
pool = ThreadPoolExecutor(max_workers=1)
jobs = {}
lock = threading.Lock()


def form_page():
    kits = samples()
    default = next((i for i, k in enumerate(kits) if "С ошибками" in k[0]), 0)
    opts = "".join(
        f'<option value="{i}" {("selected" if i == default else "")}>{esc(k[0])}</option>'
        for i, k in enumerate(kits)
    )
    prior = []
    saved = [*EXAMPLES.glob("*/report.html"), *RUNS.glob("*/report.html")]
    for p in sorted(saved, key=lambda p: p.stat().st_mtime, reverse=True)[:12]:
        tag = p.parent.name
        case = re.fullmatch(r"case-(\d+)-(errors|accepted)", tag)
        name = "Проверка " + tag
        if case:
            version = "С ошибками" if case[2] == "errors" else "Принятый комплект"
            name = f"Договор {case[1]} · {version}"
        prior.append(
            f'<p><a href="/reports/{esc(tag)}/report.html">{esc(name)}</a></p>'
        )
    mlq = (
        '<label><input type="checkbox" name="qwen" value="1" '
        + ("checked " if os.environ.get("AUDIT_QWEN") == "1" else "")
        + "> Извлекать поля через локальную Qwen</label>"
    )
    demo = (
        '<p><a href="/reports/case-1-errors/report.html">Открыть готовый пример отчёта</a></p>'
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
    return layout(
        "Аудитор МЭЦ",
        """<header><small>МЭЦ / Отчётность подрядчиков</small><h1>Проверка комплекта</h1><p>Сверьте работы, затраты и подтверждающие документы за один отчётный период.</p></header>"""
        + (sample_form if kits else "")
        + '<form method="post" enctype="multipart/form-data" action="/upload" class="panel"><h2>Свои документы</h2><label>Договор с приложениями <input type="file" accept=".pdf" name="contract" required></label>'
        + '<label>Отчёты и первичные документы <input type="file" name="documents" accept=".pdf" multiple required></label>'
        + mlq
        + "<button>Загрузить и проверить</button></form>"
        + ("<h2>Сохранённые отчёты</h2>" + "".join(prior) if prior else ""),
    )


@app.get("/", response_class=HTMLResponse)
def home():
    return form_page()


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
    return RedirectResponse("/jobs/" + ident, status_code=303)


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


@app.get("/jobs/{ident}", response_class=HTMLResponse)
def job(ident: str):
    with lock:
        state, label = jobs.get(ident, ("unknown", "Запуск не найден"))
    if state == "done":
        return RedirectResponse(f"/reports/{ident}/report.html")
    body = (
        '<a href="/">К комплектам</a><h1>Проверка документов</h1><p>'
        + esc(label)
        + "</p>"
    )
    if state == "working":
        body += "<script>setTimeout(()=>location.reload(),1800)</script>"
    return layout("Проверка документов", body)


@app.get("/reports/{ident}/{asset:path}")
def report(ident: str, asset: str):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", ident) or not re.fullmatch(
        r"report\.(html|json)|sources/[0-9a-f]{16}\.pdf", asset
    ):
        raise HTTPException(404)
    folder = EXAMPLES / ident
    if not folder.is_dir():
        folder = RUNS / ident
    p = folder / asset
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p)
