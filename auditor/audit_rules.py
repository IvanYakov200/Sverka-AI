"""Check consistency, completeness, and submission documents against their sources."""

import calendar
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal

from .audit_values import NUMBER, decimal, rowref, rub
from .extract import line_ref, norm, page_text, word_ref


def check_consistency(audit):
    groups = defaultdict(list)
    for f in audit.facts:
        if (
            f["kind"] == "Финансовая строка"
            and f.get("actual") is not None
            and len(f["invoice"]) == 1
            and f["currency"] == "RUB"
        ):
            groups[f["invoice"][0]].append(f)
    for num, items in groups.items():
        hits = audit.invoices.get(num, [])
        if len(hits) != 1 or len(items) != 1:
            continue
        f = items[0]
        val = Decimal(f["actual"])
        total, r, head = hits[0]
        audit.matches.append(
            {
                "work": f["name"],
                "method": "Номер счёта-фактуры",
                "evidence": [f["evidence"], head, r],
            }
        )
        if val != total:
            audit.finding(
                "invoice_actual",
                "Фактические затраты расходятся со счётом-фактурой",
                f"В строке «{f['name']}» {rub(val)}, в счёте-фактуре № {num} {rub(total)}. Разница {rub(abs(val - total))}. Проверить полное отнесение счёта на строку.",
                [f["evidence"], r, head],
                "Высокая",
            )
    for bill in audit.bill.values():
        if audit.period:
            mo, yr, anchor = audit.period
            if "period" in bill and bill["period"][0] != mo:
                audit.finding(
                    "bill_period",
                    "В счёте указан другой месяц",
                    "Месяц в описании услуги расходится с периодом финансового отчёта.",
                    [anchor, bill["period"][1]],
                )
            if "date" in bill and bill["date"][0] < date(
                yr, mo, calendar.monthrange(yr, mo)[1]
            ):
                audit.finding(
                    "bill_early",
                    "Счёт датирован до окончания периода",
                    "Проверить основание для выставления счёта до завершения услуг.",
                    [anchor, bill["date"][1]],
                )
        if "total" in bill and len(audit.payable) == 1 and len(audit.bill) == 1:
            a, r = audit.payable[0]
            b, s = bill["total"]
            if a != b:
                audit.finding(
                    "bill_amount",
                    "Сумма счёта расходится с итогом акта",
                    f"По акту {rub(a)}, в счёте {rub(b)}.",
                    [r, s],
                    "Высокая",
                )
    if audit.event:
        lo, hi, anchor = audit.event
        for d in audit.docs:
            if d["role"] != "content":
                continue
            for n, p in enumerate(d["pages"], 1):
                caps = [
                    line
                    for line in p["lines"]
                    if re.search(
                        r"рисунок.*во время (?:работы|проведения) выставки",
                        line["text"],
                        re.I,
                    )
                ]
                for line in p["lines"]:
                    nearby = [
                        c
                        for c in caps
                        if -0.015 <= c["box"][1] - line["box"][3] <= 0.11
                    ]
                    if not nearby:
                        continue
                    for m in re.finditer(
                        r"(?<!\d)(\d\d)\.(\d\d)\.(20\d\d)(?!\d)", line["text"]
                    ):
                        try:
                            dt = date(int(m[3]), int(m[2]), int(m[1]))
                        except ValueError:
                            continue
                        if not lo <= dt <= hi:
                            audit.finding(
                                "photo_date",
                                "Дата на иллюстрации вне дней выставки",
                                f"На изображении {m[0]}, период по ТЗ {lo:%d.%m.%Y} – {hi:%d.%m.%Y}.",
                                [
                                    word_ref(d, n, line, m[0]),
                                    anchor,
                                    line_ref(
                                        d,
                                        n,
                                        min(
                                            nearby,
                                            key=lambda c: abs(
                                                c["box"][1] - line["box"][3]
                                            ),
                                        ),
                                    ),
                                ],
                            )


def check_completeness(audit):
    # Apply the title template of this contract, keeping other uses of the same clause number out.
    for d in audit.docs:
        if d["role"] not in ("finance", "content"):
            continue
        p = d["pages"][0]
        text = page_text(p).lower()
        clause = "4.2" if d["role"] == "content" else "5.2"
        basis = [
            r for r in audit.regs.get(clause, []) if "титульн" in r["quote"].lower()
        ]
        if (
            basis
            and "утверждаю" not in text
            and "согласовано" not in text
            and p["lines"]
            and p["method"] in ("PDF", "OCR")
        ):
            top = next(
                (line for line in p["lines"] if "отчет" in line["text"].lower()),
                p["lines"][0],
            )
            audit.finding(
                "title_" + d["role"],
                "Проверить поля согласования на титульном листе",
                "На титуле не распознаны обозначения согласования и утверждения. Сверить оформленный лист с применимой формой.",
                [line_ref(d, 1, top), basis[0]],
            )
    # Look for the report section of a charged, named TZ obligation across the whole narrative.
    contents = [d for d in audit.docs if d["role"] == "content"]
    if len(contents) != 1:
        return
    d = contents[0]
    if len(d["pages"]) < 2 or any(
        p["method"] not in ("PDF", "OCR") for p in d["pages"]
    ):
        return
    body = " ".join(page_text(p).lower() for p in d["pages"][1:])
    excerpt = d["pages"][1]["lines"]
    if not excerpt:
        return
    for f in audit.facts:
        if f["kind"] != "Финансовая строка":
            continue
        for number, refs in audit.regs.items():
            heading = next(
                (
                    r
                    for r in refs
                    if norm(re.sub(r"^[\d.\s]+", "", r["quote"]))
                    .lower()
                    .rstrip(".")
                    == f["name"].lower().rstrip(".")
                ),
                None,
            )
            if not heading:
                continue
            # A section number or two distinctive stems is sufficient to suppress this weak signal.
            words = re.findall(r"[а-яё]{4,}", f["name"].lower())
            stems = [
                w[: max(4, len(w) - 3)]
                for w in words
                if w not in ("разработка", "оказание", "услуги", "подготовка")
            ]
            if (
                stems
                and not re.search(
                    r"(?<![\d.])" + re.escape(number) + r"(?!\d)", body
                )
                and not any(
                    all(s in line for s in stems) for line in body.splitlines()
                )
            ):
                audit.finding(
                    "missing_section",
                    "Не найдено явное подтверждение пункта " + number,
                    f"Работа «{f['name']}» включена в затраты. На страницах 2–{len(d['pages'])} содержательного отчёта поиск по номеру и словам заголовка не нашёл подтверждения. Проверить иные формулировки и иллюстрации.",
                    [heading, f["evidence"], line_ref(d, 2, excerpt[0])],
                )
            break


def check_documents(audit):
    for d in audit.docs:
        for n, p in enumerate(d["pages"], 1):
            lines = p["lines"]
            text = page_text(p)
            if d["role"] == "content":
                for line in lines:
                    bad = re.search(
                        r"(?<![\d.])([01]?\d|2[0-3]):(\d{2,3})(?!\d)", line["text"]
                    )
                    if bad and (len(bad[2]) != 2 or int(bad[2]) >= 60):
                        audit.finding(
                            "invalid_time",
                            "Невозможное время на иллюстрации",
                            "В распознанном фрагменте указано "
                            + bad[0]
                            + ". Проверьте изображение.",
                            [line_ref(d, n, line)],
                            "Низкая",
                        )
            if d["role"] != "finance":
                continue
            if "бухгалтерская справка" in text.lower():
                refs = {}
                for line in lines:
                    m = re.search(r"заявк[еаи]\s*№\s*(\d+)", line["text"], re.I)
                    if m:
                        refs[m[1]] = line_ref(d, n, line)
                if len(refs) > 1:
                    audit.finding(
                        "request_id",
                        "В справке указаны разные номера заявки",
                        "Номера в заголовке и тексте: " + ", ".join(refs) + ".",
                        list(refs.values()),
                    )
            if (
                audit.period
                and re.search(r"(?im)^табель\b", text)
                and "рабочего времени" in text.lower()
            ):
                for line in lines:
                    dates = re.findall(
                        r"\b\d{2}\.(\d{2})\.(20\d\d)\b", line["text"]
                    )
                    if len(dates) >= 2 and len(set(dates)) == 1:
                        m, y = map(int, dates[0])
                        if (m, y) != audit.period[:2]:
                            audit.finding(
                                "timesheet_period",
                                "Период табеля расходится с отчётным",
                                f"Даты табеля относятся к {m:02}.{y}.",
                                [audit.period[2], line_ref(d, n, line)],
                            )
                        break
            for line in lines:
                m = re.search(
                    r"фактически затрачено на площадке\s+(" + NUMBER + r")",
                    line["text"],
                    re.I,
                )
                if not m:
                    continue
                val = decimal(m[1])
                if val is None:
                    continue
                for num, hits in audit.invoices.items():
                    if len(hits) != 1:
                        continue
                    total, r, head = hits[0]
                    # Require a matching service name in the invoice description and explanatory note.
                    invpage = audit.docs_by_id(r["doc"])["pages"][r["page"] - 1]
                    service = re.search(
                        r"подписка на сервис\s+(\w+)",
                        norm(page_text(invpage)),
                        re.I,
                    )
                    if not service:
                        for tab in invpage["tables"]:
                            for row in tab:
                                service = re.search(
                                    r"подписка на сервис\s+(\w+)",
                                    " ".join(row["values"]),
                                    re.I,
                                )
                                if service:
                                    break
                            if service:
                                break
                    if (
                        service
                        and service[1].lower() in text.lower()
                        and total != val
                    ):
                        audit.finding(
                            "note_amount",
                            "Сумма в пояснении расходится с первичкой",
                            f"В пояснении {rub(val)}, по счёту-фактуре № {num} {rub(total)}.",
                            [line_ref(d, n, line), r],
                            "Высокая",
                        )

    for d in audit.docs:
        if d["role"] == "finance":
            check_staff_references(audit, d)


def check_staff_references(audit, d):
    rows = [
        f
        for f in audit.facts
        if f["kind"] == "Финансовая строка" and f["evidence"]["doc"] == d["id"]
    ]
    dated = []
    for row in rows:
        m = re.search(
            r"бух(?:галтерская|\.)\s*справка\s+от\s+(\d{2}\.\d{2}\.\d{4})",
            row["documents"],
            re.I,
        )
        if m and row.get("actual") is not None:
            dated.append((m[1], row))
    if not dated:
        return
    pages = [
        (n, p)
        for n, p in enumerate(d["pages"], 1)
        if any(
            re.fullmatch("Бухгалтерская справка", line["text"], re.I)
            for line in p["lines"]
        )
    ]
    if len(pages) == 1 and len({key for key, row in dated}) == 1:
        n, p = pages[0]
        key, first = dated[0]
        for line in p["lines"]:
            m = re.match(r"Дата\s*:\s*(\d{2}\.\d{2}\.\d{4})", line["text"], re.I)
            if m and m[1] != key:
                audit.finding(
                    "cert_date",
                    "Разные даты бухгалтерской справки",
                    f"Финансовая таблица ссылается на справку от {key}, в приложении стоит {m[1]}.",
                    [first["fields"]["documents"], line_ref(d, n, line)],
                )
                break
        if len(dated) > 1:
            for page in range(n, min(len(d["pages"]), n + 1) + 1):
                for table in d["pages"][page - 1]["tables"]:
                    for row in table:
                        if not any(
                            "итого стоимость (с ндс)" in v.lower()
                            for v in row["values"]
                        ):
                            continue
                        gross = decimal(row["values"][-1])
                        total = sum(Decimal(f["actual"]) for _, f in dated)
                        if gross is not None and total != gross:
                            audit.finding(
                                "staff_total",
                                "Затраты по справке расходятся с таблицей",
                                f"Сумма {len(dated)} строк, ссылающихся на одну справку, составляет {rub(total)}. Итог справки с НДС {rub(gross)}.",
                                [f["fields"]["actual"] for _, f in dated]
                                + [rowref(d, page, row)],
                                "Высокая",
                            )

    def ident(s):
        return (
            re.sub(r"\s", "", s)
            .upper()
            .translate(str.maketrans({"З": "3", "К": "K", "О": "0", "O": "0"}))
        )

    for _, f in dated:
        m = re.search(
            r"табель учета рабочего времени\s*(?:№\s*)?([0-9ОЗA-ZА-Я]+-\s*\d+)\s*от",
            f["documents"],
            re.I,
        )
        if not m:
            continue
        for n, p in enumerate(d["pages"], 1):
            for line in p["lines"]:
                t = re.match(
                    r"ТАБЕЛЬ\s+([0-9ОЗA-ZА-Я]+-\s*\d+)", line["text"], re.I
                )
                if t and ident(t[1]) != ident(m[1]):
                    audit.finding(
                        "timesheet_id",
                        "Номер табеля расходится со ссылкой в таблице",
                        f"В строке указан {m[1]}, в приложении распознано {t[1]}. Проверить чтение номера.",
                        [f["fields"]["documents"], line_ref(d, n, line)],
                    )
                    return
