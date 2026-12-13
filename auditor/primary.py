"""Registry of document headings and cross-references in one submitted kit."""

import re
from collections import defaultdict
from datetime import date

from .checks import MONTH, month
from .extract import line_ref, page_text

TYPES = {
    "offer": r"сч[её]т[ -]оферт[а-я]*|с[-/]о",
    "invoice": r"сч[её]т[ -]фактур[а-я]*|с[\\/]ф",
    "bill": r"сч[её]т(?:а|у)?(?: на оплату)?",
    "payment": r"плат[её]жно[а-я]* поручени[а-я]*|п[\\/]п|пп",
    "act": r"акт(?: сдачи[ -]при[её]мки| выполненных работ)?",
}
NAMES = {
    "offer": "счёт-оферта",
    "invoice": "счёт-фактура",
    "bill": "счёт",
    "payment": "платёжное поручение",
    "act": "акт",
}
NUMBER = r"\s*№?\s*([\w]+(?:[-/][\w]+)*)"
PATTERNS = {
    k: re.compile(r"(?<!\w)(?:" + v + ")" + NUMBER, re.I) for k, v in TYPES.items()
}
PURPOSE = re.compile(
    r"(?:оплат[а-я]*|перечисление).*?\bпо\s+сч(?:[её]ту?|\.)\s*№\s*([\w/-]+)", re.I
)


def identifiers(text):
    for kind, pattern in PATTERNS.items():
        for m in pattern.finditer(text):
            num = re.sub(r"(?<=\d)от$", "", m[1].casefold())
            if any(c.isdigit() for c in num):
                yield kind, num, m


def doc_date(text):
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})\b", text)
    if m:
        day, mo, yr = map(int, m.groups())
        if yr < 100:
            yr += 2000
    else:
        m = re.search(r"(\d{1,2})\s+(" + MONTH + r")\s+(20\d\d)", text, re.I)
        if not m:
            return None
        day, mo, yr = int(m[1]), month(m[2]), int(m[3])
    try:
        return date(yr, mo, day)
    except ValueError:
        return None


def cited_documents(text):
    # A single type label often introduces several numbered payment orders.
    payment = r"(?:п[\\/]п|пп|плат[её]жно[а-я]* поручени[а-я]*)"
    number_date = r"№?\s*\d+\s+от\s+\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})"

    def expand(m):
        return ", ".join(
            "п/п " + entry.group()
            for entry in re.finditer(number_date, m.group(), re.I)
        )

    normalized = re.sub(
        payment + r"\s*,?\s*" + number_date + r"(?:\s*,\s*" + number_date + r")*",
        expand,
        text,
        flags=re.I,
    )
    for kind, num, m in identifiers(normalized):
        tail = re.match(r"\s+от\s+([^,;]{4,24})", normalized[m.end() :], re.I)
        yield kind, num, doc_date(tail[1]) if tail else None


def collect(docs):
    registry = defaultdict(list)
    purposes = []
    for d in docs:
        if d["role"] in ("contract", "content"):
            continue
        for n, p in enumerate(d["pages"], 1):
            reference_areas = [
                (t[0]["box"][1], t[-1]["box"][3])
                for t in p["tables"]
                if "реквизиты"
                in " ".join(v for row in t[:3] for v in row["values"]).lower()
            ]
            order = None
            for i, line in enumerate(p["lines"]):
                if any(
                    top <= (line["box"][1] + line["box"][3]) / 2 <= bottom
                    for top, bottom in reference_areas
                ):
                    continue
                text = line["text"]
                for kind, num, m in identifiers(text):
                    # Only a heading can prove presence. Inline mentions are references.
                    if not re.fullmatch(r"\s*(?:\d+[.)]\s*)?", text[: m.start()]):
                        continue
                    if re.match(r"\s*[,;]", text[m.end() :]):
                        continue
                    stamp = doc_date(text[m.end() :])
                    if kind == "payment" and stamp is None and i:
                        stamp = doc_date(p["lines"][i - 1]["text"])
                    r = line_ref(d, n, line)
                    registry[kind, num].append((stamp, r))
                    if kind == "payment":
                        order = num
                m = PURPOSE.search(text)
                if m and order:
                    purposes.append(
                        (
                            order,
                            m[1].casefold(),
                            doc_date(text[m.end() :]),
                            line_ref(d, n, line),
                        )
                    )
    return registry, purposes


def page_ranges(value):
    parts = re.split(r"[,;]", value.strip())
    ranges = []
    for part in parts:
        m = re.fullmatch(r"\s*(\d+)(?:\s*[-–—]\s*(\d+))?\s*", part)
        if not m:
            return []
        ranges.append((int(m[1]), int(m[2] or m[1])))
    return ranges


def verify_primary(audit):
    registry, purposes = collect(audit.docs)
    reported = set()

    def notice(code, marker, title, detail, refs):
        if (code, marker) not in reported:
            audit.finding(code, title, detail, refs)
            reported.add((code, marker))

    for order, bill, stamp, r in purposes:
        if ("bill", bill) not in registry:
            notice(
                "unknown_bill",
                bill,
                "Не найден счёт из назначения платежа",
                f"В платёжном поручении № {order} указан счёт № {bill}. В прочитанных заголовках комплекта такого счёта нет.",
                [r],
            )
        elif stamp and all(d and d != stamp for d, _ in registry["bill", bill]):
            notice(
                "bill_ref_date",
                (bill, stamp),
                "Дата счёта в платеже отличается",
                f"В назначении платежа указан счёт № {bill} от {stamp:%d.%m.%Y}.",
                [r, registry["bill", bill][0][1]],
            )
    page_errors = defaultdict(list)
    for row in audit.facts:
        if row["kind"] != "Финансовая строка" or not row["documents"]:
            continue
        src = row["fields"]["documents"]
        doc = audit.docs_by_id(src["doc"])
        refs = list(cited_documents(row["documents"]))
        located = []
        for kind, num, wanted in refs:
            matches = registry.get((kind, num), [])
            exact = [
                r for dt, r in matches if dt is None or wanted is None or dt == wanted
            ]
            if exact:
                located.extend(exact)
                audit.matches.append(
                    dict(
                        work=row["name"],
                        target=NAMES[kind] + " № " + num,
                        method="Вид и номер документа",
                        evidence=[src, exact[0]],
                    )
                )
            elif matches:
                notice(
                    "primary_date",
                    (kind, num, wanted),
                    "Дата первичного документа расходится со ссылкой",
                    f"В строке указан документ «{NAMES[kind]}» № {num} от {wanted:%d.%m.%Y}.",
                    [src, matches[0][1]],
                )
            else:
                other = [
                    r
                    for (k, _), items in registry.items()
                    if k == kind
                    for _, r in items
                ]
                notice(
                    {
                        "offer": "offer_id",
                        "payment": "missing_payment",
                        "bill": "unknown_bill",
                    }.get(kind, "missing_primary"),
                    (kind, num),
                    "Не найдены указанные реквизиты первичного документа",
                    f"В строке указан документ «{NAMES[kind]}» № {num}. Такой заголовок не распознан в комплекте.",
                    [src] + (other[:1] if len(other) == 1 else []),
                )
        # Where the expense cites a bill together with payment orders, follow their purpose lines.
        bills = {num for kind, num, _ in refs if kind == "bill"}
        orders = {num for kind, num, _ in refs if kind == "payment"}
        linked = [(b, r) for order, b, _, r in purposes if order in orders]
        for bill in bills:
            if (
                linked
                and not any(b == bill for b, _ in linked)
                and ("bill", bill) in registry
                and not any(b == bill for _, b, _, _ in purposes)
            ):
                notice(
                    "missing_payment",
                    ("bill", bill),
                    "Не найдено поручение с оплатой указанного счёта",
                    f"В строке указан счёт № {bill}. В назначениях приложенных поручений найдены другие номера счетов.",
                    [src, registry["bill", bill][0][1], linked[0][1]],
                )
        ranges = page_ranges(row.get("pages", ""))
        if not ranges:
            continue
        ref_page = row["fields"]["pages"]
        wrong = any(
            lo < 1 or hi > len(doc["pages"]) or hi < lo or lo <= src["page"] <= hi
            for lo, hi in ranges
        )
        if wrong:
            page_errors["fin_pages", doc["id"]].append((row["name"], ref_page))
            continue

        def cited(n):
            return any(lo <= n <= hi for lo, hi in ranges)

        if any(r["doc"] == doc["id"] and cited(r["page"]) for r in located):
            continue
        page_nums = [n for n in range(1, len(doc["pages"]) + 1) if cited(n)]
        texts = [page_text(doc["pages"][n - 1]).lower() for n in page_nums]
        if any(
            marker in row["documents"].lower() and any(marker in t for t in texts)
            for marker in ("табель", "справка", "справк")
        ):
            continue
        if located and all(
            doc["pages"][n - 1]["method"] in ("PDF", "OCR") for n in page_nums
        ):
            page_errors["primary_pages", doc["id"]].append((row["name"], ref_page))
    for (code, _), errors in page_errors.items():
        audit.finding(
            code,
            "Проверить ссылки на страницы первичных документов",
            (
                "Диапазон включает саму таблицу или выходит за границы документа. "
                if code == "fin_pages"
                else "На указанных страницах не подтверждены реквизиты строки. "
            )
            + "; ".join(f"{name} — стр. {r['quote']}" for name, r in errors),
            [r for _, r in errors],
        )
