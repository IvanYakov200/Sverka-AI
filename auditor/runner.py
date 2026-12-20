from pathlib import Path
from .checks import Audit
from .extract import read_doc
from .paths import CONTRACTS
from .positions import reconcile
from .primary import verify_primary
from .audit_extra import check_submission
from .relevance import check_contract_file, check_kit_link, check_weak_link
from .illustrations import read_illustrations, check_illustrations
from .ml import semantic, qwen_extract
from .report import save_report


def samples():
    found = []
    for folder in sorted(CONTRACTS.glob("Договор *")):
        contracts = sorted(folder.glob("*.pdf"))
        if len(contracts) != 1:
            continue
        for batch in sorted(p for p in folder.iterdir() if p.is_dir()):
            files = sorted(batch.glob("*.pdf"))
            if files:
                found.append((folder.name + " / " + batch.name, contracts[0], files))
    return found


def run(
    contract, files, out, *, ocr=True, ml=True, qwen=False, progress=lambda s: None
):
    docs = []
    duplicates = []
    for i, path in enumerate([contract, *files]):
        progress(f"Чтение {i + 1}/{len(files) + 1} · {path.name}")
        doc = read_doc(path, "contract" if i == 0 else None, ocr)
        if any(d["id"] == doc["id"] for d in docs):
            duplicates.append((doc["id"], path.name))
            continue
        read_illustrations(doc, ocr)
        docs.append(doc)
    progress("Сверка строк, периодов и первичных документов")
    audit = Audit(docs).run()
    for ident, name in duplicates:
        d = next(d for d in docs if d["id"] == ident)
        evidence = {
            "doc": ident,
            "page": 1,
            "quote": "Первая страница",
            "box": [0, 0, 1, 0.2],
        }
        audit.finding(
            "duplicate_file",
            "В комплекте повторяется файл",
            f"PDF «{name}» идентичен «{d['name']}». При расчёте учтён один экземпляр.",
            [evidence],
            "Низкая",
        )
    for role, name in (
        ("content", "содержательный отчёт"),
        ("finance", "финансовый отчёт"),
    ):
        if not any(d["role"] == role for d in docs):
            audit.notes.append(f"Не распознан {name}. Зависимые проверки недоступны.")
    check_contract_file(audit)
    check_kit_link(audit)
    reconcile(audit)
    verify_primary(audit)
    check_illustrations(audit, qwen and ocr)
    audit.completeness()
    audit.documentary()
    check_submission(audit)
    progress("Смысловое сопоставление фрагментов")
    mode = semantic(audit, ml)
    status = "выключена"
    if qwen:
        progress("Извлечение полей локальной Qwen")
        try:
            n = qwen_extract(audit)
            status = f"проверено по цитатам полей: {n}"
        except (ValueError, OSError, TimeoutError, KeyError) as e:
            status = "недоступна"
            audit.notes.append("Qwen: " + str(e)[:200])
    check_weak_link(audit)
    progress("Подготовка отчёта и выделение фрагментов")
    return save_report(audit, Path(out), mode, status)
