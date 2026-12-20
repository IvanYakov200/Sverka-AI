"""Check that the uploaded contract is a contract and belongs with the kit."""

import re

from .extract import line_ref, page_text

INN = re.compile(r"инн(?:\s*/\s*кпп)?\s*[:№]?\s*(\d{10}|\d{12})", re.I)
CONTRACT_NUMBER = re.compile(r"договор[а-я]*\s*№\s*([a-zа-я0-9/_-]+)", re.I)
MARKERS = (
    "договор",
    "заказчик",
    "исполнитель",
    "подрядчик",
    "предмет договора",
    "техническое задание",
    "калькуляция",
    "реквизиты",
)
PARTY_ROLES = {"act", "bill", "upd"}


def document_text(doc):
    parts = []
    for page in doc.get("pages", []):
        parts.append(page_text(page))
        for table in page.get("tables", []):
            for row in table:
                parts.append(" ".join(row.get("values", [])))
    return "\n".join(parts)


def first_ref(doc, quote):
    page = doc["pages"][0] if doc.get("pages") else None
    if page and page.get("lines"):
        return line_ref(doc, 1, page["lines"][0])
    return {"doc": doc["id"], "page": 1, "quote": quote, "box": [0, 0, 1, 0.25]}


def check_contract_file(audit):
    """Flag a file that was submitted as the contract but does not look like one."""
    contract = next((d for d in audit.docs if d.get("role") == "contract"), None)
    if contract is None and audit.docs:
        contract = audit.docs[0]
    if contract is None:
        return True
    text = document_text(contract).lower()
    found = sum(marker in text for marker in MARKERS)
    has_estimate = any(f["kind"] == "Калькуляция" for f in audit.facts)
    if found >= 3 or has_estimate:
        return True
    audit.finding(
        "invalid_contract_file",
        "Загруженный файл не похож на договор",
        f"Документ «{contract['name']}» не содержит признаков контракта, ТЗ или сметы "
        f"(найдено маркеров: {found} из {len(MARKERS)}). Проверьте, не выбран ли посторонний файл.",
        [first_ref(contract, "Первая страница договора")],
        "Высокая",
    )
    return False


def check_kit_link(audit):
    """Compare party identifiers without treating bank INNs in the finance report as the customer."""
    contract = next((d for d in audit.docs if d.get("role") == "contract"), None)
    if contract is None:
        return
    contract_text = document_text(contract)
    contract_inns = set(INN.findall(contract_text))
    parties = [d for d in audit.docs if d.get("role") in PARTY_ROLES]
    party_hits = []
    for doc in parties:
        found = set(INN.findall(document_text(doc)))
        if found:
            party_hits.append((doc, found))
    if contract_inns and party_hits and not any(
        contract_inns & found for _, found in party_hits
    ):
        doc, found = party_hits[0]
        audit.finding(
            "contract_kit_mismatch",
            "Закрывающие документы не относятся к выбранному договору",
            "ИНН сторон в договоре ("
            + ", ".join(sorted(contract_inns))
            + ") не совпадают с ИНН в акте, счёте или УПД ("
            + ", ".join(sorted(found))
            + ").",
            [
                first_ref(contract, "Первая страница договора"),
                first_ref(doc, "Реквизиты документа"),
            ],
            "Высокая",
        )

    number = CONTRACT_NUMBER.search(contract_text[:3500])
    if not number:
        return
    value = number.group(1).strip()
    others = [d for d in audit.docs if d["id"] != contract["id"]]
    if len(value) >= 2 and others and not any(
        value.lower() in document_text(doc).lower() for doc in others
    ):
        audit.finding(
            "contract_number_not_found",
            "Номер договора не найден в закрывающих документах",
            f"В закрывающих документах комплекта отсутствует ссылка на Договор № {value}. "
            "Убедитесь, что документы относятся к этому контракту.",
            [first_ref(contract, "Первая страница договора")],
            "Высокая",
        )


def check_weak_link(audit):
    """A late, non-blocking signal after ordinary matching has had a chance to run."""
    contract = next((d for d in audit.docs if d.get("role") == "contract"), None)
    if contract is None and audit.docs:
        contract = audit.docs[0]
    if contract is None:
        return
    text = document_text(contract).lower()
    markers = (
        "договор",
        "соглашение",
        "контракт",
        "заказчик",
        "исполнитель",
        "подрядчик",
        "техническое задание",
        "смета",
        "калькуляция",
    )
    found = sum(marker in text for marker in markers)
    linked = bool(audit.matches) or any(
        f["kind"] in ("Калькуляция", "Финансовая строка", "Акт", "УПД")
        for f in audit.facts
    )
    if found >= 2 or linked:
        return
    audit.finding(
        "weak_contract_relevance",
        "Низкая связность договора и комплекта сдачи",
        f"В файле «{contract['name']}» не обнаружено стандартных разделов договора или ТЗ "
        "и не найдено прямых сопоставлений с закрывающими документами. "
        "Проверьте корректность выбранного файла.",
        [first_ref(contract, "Первая страница документа")],
    )
