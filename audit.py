import argparse
import uuid
from pathlib import Path
from auditor.paths import RUNS
from auditor.runner import run


def main():
    parser = argparse.ArgumentParser(description="Локальный аудитор отчётности МЭЦ")
    cmd = parser.add_subparsers(dest="command", required=True)
    web = cmd.add_parser("serve")
    web.add_argument("--port", default=8765, type=int)
    check = cmd.add_parser("check")
    check.add_argument("--contract", type=Path, required=True)
    check.add_argument("--documents", nargs="+", type=Path, required=True)
    check.add_argument("--out", type=Path)
    check.add_argument("--no-ocr", action="store_true")
    check.add_argument("--no-ml", action="store_true")
    check.add_argument("--qwen", action="store_true")
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn

        uvicorn.run("auditor.web:app", host="127.0.0.1", port=args.port)
        return
    files = [
        f
        for p in args.documents
        for f in (sorted(p.glob("*.pdf")) if p.is_dir() else [p])
    ]
    if not files:
        parser.error("Нет PDF в комплекте")
    dest = args.out or RUNS / uuid.uuid4().hex[:12]
    if dest.exists() and any(dest.iterdir()):
        parser.error("Укажите пустой или новый каталог результата")
    run(
        args.contract,
        files,
        dest,
        ml=not args.no_ml,
        ocr=not args.no_ocr,
        qwen=args.qwen,
        progress=print,
    )
    print((dest / "report.html").resolve())


if __name__ == "__main__":
    main()
