from pathlib import Path
from .checks import Audit
from .extract import read_doc
from .paths import CONTRACTS
from .positions import reconcile
from .primary import verify_primary
from .illustrations import read_illustrations, check_illustrations
from .ml import semantic, qwen_extract
from .report import save_report
import re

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

def _doc_full_text(doc: dict) -> str:
    """Рекурсивно извлекает весь текст из любой структуры словаря doc (pages, lines, tables, ocr)."""
    parts = []
    skip_keys = {"id", "path", "role", "box", "bbox", "hash", "ext"}

    def walk(obj):
        if isinstance(obj, str):
            if len(obj.strip()) > 1:
                parts.append(obj.strip())
        elif isinstance(obj, list):
            for item in obj:
                walk(item)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                if k not in skip_keys:
                    walk(v)

    walk(doc.get("pages", doc))
    return "\n".join(parts)


def _validate_contract_relevance(audit, docs: list[dict]) -> bool:
    """
    Проверяет связность комплекта:
    1) Первый файл действительно является договором/ТЗ/сметой (а не лекцией).
    2) ИНН и номер договора совпадают с закрывающими документами.
    Возвращает False, если загружен явно посторонний файл вместо договора.
    """
    contract_doc = next((d for d in docs if d.get("role") == "contract"), docs[0])
    c_id = contract_doc["id"]
    c_text = _doc_full_text(contract_doc).lower()
    c_evidence = {
        "doc": c_id,
        "page": 1,
        "quote": "Первая страница договора",
        "box": [0, 0, 1, 0.25],
    }

    # 1. Проверка признаков договора (лексические маркеры + извлечённые позиции)
    markers = [
        "договор",
        "заказчик",
        "исполнитель",
        "подрядчик",
        "предмет договора",
        "техническое задание",
        "калькуляция",
        "реквизиты",
    ]
    found_markers = sum(1 for m in markers if m in c_text)
    has_positions = bool(getattr(audit, "contract_rows", None) or getattr(audit, "positions", None))

    if found_markers < 3 and not has_positions:
        audit.finding(
            "invalid_contract_file",
            "Загруженный файл не похож на договор",
            f"Документ «{contract_doc['name']}» не содержит признаков контракта, ТЗ или сметы "
            f"(найдено маркеров: {found_markers} из 8). Проверьте, не выбран ли посторонний файл.",
            [c_evidence],
            "Критическая",
        )
        return False

    other_docs = [d for d in docs if d["id"] != c_id]
    if not other_docs:
        return True

    other_texts = {d["id"]: _doc_full_text(d).lower() for d in other_docs}

    # 2. Сверка ИНН сторон между договором и закрывающими документами
    contract_inns = set(re.findall(r"инн\s*[:№]?\s*(\d{10,12})", c_text))
    if contract_inns:
        docs_inns = set(re.findall(r"инн\s*[:№]?\s*(\d{10,12})", "\n".join(other_texts.values())))
        if docs_inns and not (contract_inns & docs_inns):
            first_other = other_docs[0]
            other_ev = {
                "doc": first_other["id"],
                "page": 1,
                "quote": "Реквизиты документа",
                "box": [0, 0, 1, 0.25],
            }
            audit.finding(
                "contract_kit_mismatch",
                "Закрывающие документы не относятся к выбранному договору",
                f"ИНН сторон в договоре ({', '.join(sorted(contract_inns))}) не совпадают ни с одним ИНН "
                f"в закрывающих документах ({', '.join(sorted(docs_inns))}).",
                [c_evidence, other_ev],
                "Критическая",
            )
            return False

    # 3. Проверка упоминания номера договора в закрывающих документах
    m_num = re.search(r"договор[а-я]*\s*№\s*([a-zа-я0-9/_-]+)", c_text[:3500])
    if m_num:
        c_num = m_num.group(1).strip()
        if len(c_num) >= 2 and not any(c_num in t for t in other_texts.values()):
            audit.finding(
                "contract_number_not_found",
                "Номер договора не найден в закрывающих документах",
                f"В закрывающих документах комплекта отсутствует ссылка на Договор № {c_num}. "
                f"Убедитесь, что документы относятся к этому контракту.",
                [c_evidence],
                "Высокая",
            )

    return True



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

    # Проверяем, что договор не является посторонним файлом и связан с комплектом
    if not _validate_contract_relevance(audit, docs):
        progress("Подготовка отчёта и выделение фрагментов")
        return save_report(audit, Path(out), "остановлено (некорректный договор)", "выключена")

    
    reconcile(audit)
    verify_primary(audit)
    check_illustrations(audit, qwen and ocr)
    audit.completeness()
    audit.documentary()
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
    # Мягкая пост-проверка связности комплекта (без остановки аудита и жёстких регулярок)
    c_text = _doc_full_text(docs[0]).lower()
    markers = [
        "договор", "соглашение", "контракт", "заказчик", "исполнитель",
        "подрядчик", "техническое задание", "смета", "калькуляция",
    ]
    found_markers = sum(1 for m in markers if m in c_text)

    has_any_links = bool(
        getattr(audit, "contract_rows", None)
        or getattr(audit, "positions", None)
        or getattr(audit, "matches", None)
    )

    if found_markers < 2 and not has_any_links:
        audit.finding(
            "weak_contract_relevance",
            "Низкая связность договора и комплекта сдачи",
            f"В файле «{docs[0]['name']}» не обнаружено стандартных разделов договора/ТЗ и не найдено прямых "
            f"сопоставлений с закрывающими документами. Проверьте корректность выбранного файла.",
            [{"doc": docs[0]["id"], "page": 1, "quote": "Первая страница документа", "box": [0, 0, 1, 0.2]}],
            "Средняя",
        )

    progress("Подготовка отчёта и выделение фрагментов")

    return save_report(audit, Path(out), mode, status)



