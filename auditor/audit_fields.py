"""Extract contract and submission facts and check source table calculations."""

import calendar
import re
from datetime import date
from decimal import ROUND_HALF_UP

from .audit_values import CENT, INVOICE, MONTH, NUMBER, cre, decimal, month, rowref, rub
from .extract import line_ref, norm


def read_contract_lines(audit, d, n, p):
    for i, line in enumerate(p["lines"]):
        s = line["text"]
        clause = re.match(r"^(\d+\.\d+(?:\.\d+)?)\.\s*(.+)", s)
        if clause:
            audit.regs.setdefault(clause[1], []).append(line_ref(d, n, line))
        dates = re.search(
            r"Выставка\s*:\s*(\d{1,2})\s*[-–—]\s*\d{1,2}\s+("
            + MONTH
            + r")\s+(\d{4}).*?,\s*(\d{1,2})\s+("
            + MONTH
            + r")\s+(\d{4})",
            s,
            re.I,
        )
        if dates:
            try:
                lo = date(int(dates[3]), month(dates[2]), int(dates[1]))
                hi = date(int(dates[6]), month(dates[5]), int(dates[4]))
            except ValueError:
                continue
            audit.event = (lo, hi, line_ref(d, n, line))
            audit.fact(
                "Срок",
                "Дни работы выставки",
                line_ref(d, n, line),
                start=lo.isoformat(),
                end=hi.isoformat(),
            )


def read_report_period(audit, d, n, p):
    for line in p["lines"]:
        s = line["text"].lower()
        m = re.search(r"за\s+(" + MONTH + r")\s+(20\d\d)", s)
        if m:
            audit.period = (month(m[1]), int(m[2]), line_ref(d, n, line))
            break
        m = re.search(r"период.*?\d\d\.(\d\d)\.(20\d\d)", s)
        if m and 1 <= int(m[1]) <= 12:
            audit.period = (int(m[1]), int(m[2]), line_ref(d, n, line))
            break
    if audit.period:
        mo, yr, r = audit.period
        audit.fact(
            "Период",
            "Отчётный период",
            r,
            start=f"{yr}-{mo:02}-01",
            end=f"{yr}-{mo:02}-{calendar.monthrange(yr, mo)[1]}",
        )


def check_act_header(audit, d, n, p):
    for line in p["lines"][:5]:
        if re.match(r"Приложение\s*№\s*\d+", line["text"], re.I):
            audit.finding(
                "act_form",
                "В шапке акта осталось обозначение приложения",
                "Проверить, перенесена ли в подписываемый акт шапка образца.",
                [line_ref(d, n, line)],
                "Низкая",
            )
            break


def read_bill_lines(audit, d, n, p):
    out = {}
    for line in p["lines"]:
        s = line["text"]
        m = re.search(r"\(за\s+(" + MONTH + r")\)", s, re.I)
        if m:
            out["period"] = (month(m[1]), line_ref(d, n, line))
        m = re.search(
            r"сч[её]т на оплату.*?от\s+(\d+)\s+(" + MONTH + r")\s+(20\d\d)", s, re.I
        )
        if m:
            try:
                out["date"] = (
                    date(int(m[3]), month(m[2]), int(m[1])),
                    line_ref(d, n, line),
                )
            except ValueError:
                pass
        m = re.search(r"Всего к оплате\s*:\s*(" + NUMBER + r")", s, re.I)
        if m and decimal(m[1]) is not None:
            out["total"] = (decimal(m[1]), line_ref(d, n, line))
    audit.bill[d["id"]] = out


def read_table(audit, d, n, rows):
    role = d["role"]
    header = " ".join(" ".join(r["values"]) for r in rows[:3]).lower()
    flat = re.sub(r"\s", "", header)
    if role == "finance" and "реквизитыпервичных" in flat:
        read_finance_table(audit, d, n, rows)
    elif role == "finance" and "час" in flat and "ставк" in flat:
        for row in rows:
            vals = row["values"]
            if len(vals) < 6 or not vals[0].isdigit():
                continue
            rate, hours, total = map(decimal, vals[3:6])
            if None in (rate, hours, total):
                continue
            audit.fact(
                "Трудозатраты",
                vals[2],
                rowref(d, n, row),
                hours=hours,
                rate=rate,
                amount=total,
                fields={
                    "hours": cre(d, n, row, 4),
                    "rate": cre(d, n, row, 3),
                    "amount": cre(d, n, row, 5),
                },
            )
            check_product(audit, rate, hours, total, rowref(d, n, row))
    elif role == "finance" and any(
        "всего к оплате" in " ".join(r["values"]).lower() for r in rows
    ):
        for row in rows:
            v = row["values"]
            tax = next(
                (
                    i
                    for i, x in enumerate(v)
                    if re.fullmatch(r"\d{1,2}(?:[.,]\d+)?\s*%", x)
                ),
                None,
            )
            if tax is None or tax < 2 or tax + 2 >= len(v):
                continue
            base, vat, gross = map(decimal, (v[tax - 2], v[tax + 1], v[tax + 2]))
            rate = decimal(v[tax].strip().rstrip("%"))
            if None in (base, vat, gross, rate):
                continue
            expected = (base * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
            if abs(expected - vat) > CENT or abs(base + vat - gross) > CENT:
                audit.finding(
                    "vat",
                    "Не сходится НДС в строке первичного документа",
                    f"База {rub(base)}, ставка {rate}%, НДС {rub(vat)}, итог {rub(gross)}.",
                    [rowref(d, n, row)],
                    "Высокая",
                )
    elif role == "contract":
        for row in rows:
            vals = [v for v in row["values"] if v]
            if (
                len(vals) != 6
                or not re.fullmatch(r"\d+(?:\.\d+)*\.?", vals[0])
                or len(vals[1]) < 4
            ):
                continue
            q, price, total = map(decimal, vals[-3:])
            if None in (q, price, total):
                continue
            audit.fact(
                "Калькуляция",
                vals[1],
                rowref(d, n, row),
                item=vals[0].rstrip("."),
                unit=vals[2],
                qty=q,
                rate=price,
                amount=total,
            )
            check_product(audit, price, q, total, rowref(d, n, row))
    elif role == "act":
        for row in rows:
            v = row["values"]
            if (
                any(re.fullmatch(r"ИТОГО\s*:?", s, re.I) for s in v)
                and decimal(v[-1]) is not None
            ):
                audit.payable.append((decimal(v[-1]), cre(d, n, row, -1)))
            if len(v) == 9 and re.fullmatch(r"\d+(?:\.\d+)*\.?", v[0]):
                q, price, total = map(decimal, v[-3:])
                if None not in (q, price, total) or (
                    v[2] and all(x in ("-", "—", "–") for x in v[-3:])
                ):
                    audit.fact(
                        "Акт",
                        v[1],
                        rowref(d, n, row),
                        item=v[0].rstrip("."),
                        qty=q,
                        unit=v[2],
                        rate=price,
                        amount=total,
                    )
                    if None not in (price, q, total):
                        check_product(audit, price, q, total, rowref(d, n, row))
    elif role == "upd":
        for row in rows:
            v = row["values"]
            if len(v) >= 12 and any("акциз" in x.lower() for x in v) and len(v) > 6:
                j = next(i for i, x in enumerate(v) if "акциз" in x.lower())
                if j >= 7 and j + 3 < len(v) and decimal(v[j + 3]) is not None:
                    audit.fact(
                        "УПД",
                        v[j - 7],
                        rowref(d, n, row),
                        unit=v[j - 4],
                        qty=decimal(v[j - 3]),
                        amount=decimal(v[j + 3]),
                    )


def check_product(audit, price, qty, total, r):
    expected = (price * qty).quantize(CENT, rounding=ROUND_HALF_UP)
    if abs(expected - total) > CENT:
        audit.finding(
            "product",
            "Не сходится произведение",
            f"{qty} × {rub(price)} = {rub(expected)}, в строке {rub(total)}.",
            [r],
            "Высокая",
        )


def read_finance_table(audit, d, n, rows):
    headers = [
        " ".join(r["values"][i] for r in rows[:3]).lower().replace(" ", "")
        for i in range(len(rows[0]["values"]))
    ]

    def col(key):
        return next((i for i, h in enumerate(headers) if key in h), None)

    name, unit, links = col("наименование"), col("измерен"), col("реквизиты")
    if None in (name, unit, links):
        return
    page_col = next(
        (i for i, h in enumerate(headers) if re.search(r"стр(?:аниц|\.)", h)), None
    )
    actual = next(
        (i for i in range(links + 1, len(headers)) if "стоимост" in headers[i]),
        None,
    )
    if actual is None:
        return
    seen = audit.seen_costs
    for row in rows:
        v = row["values"]
        if (
            not v[name]
            or not v[unit]
            or not re.search("[А-Яа-я]", v[name])
            or decimal(v[unit + 1]) is None
        ):
            continue
        val = re.sub(r"\s*(CNY|RUB|₽|руб\.?)\s*$", "", v[actual], flags=re.I)
        if decimal(val) is None and decimal(v[links - 1]) is None:
            continue
        curr = "CNY" if "CNY" in v[actual].upper() else "RUB"
        iref = re.findall(INVOICE, v[links], re.I)
        item = audit.fact(
            "Финансовая строка",
            v[name],
            rowref(d, n, row),
            qty=decimal(v[unit + 1]),
            unit=v[unit],
            planned=decimal(v[links - 1]),
            actual=decimal(val),
            currency=curr,
            invoice=iref,
            documents=v[links],
            pages=v[page_col] if page_col is not None else "",
            fields={
                "actual": cre(d, n, row, actual),
                "documents": cre(d, n, row, links),
                **(
                    {"pages": cre(d, n, row, page_col)}
                    if page_col is not None
                    else {}
                ),
                "name": cre(d, n, row, name),
            },
        )
        key = (norm(v[name]).lower(), v[links], v[actual], v[unit + 1])
        if key in seen:
            audit.finding(
                "duplicate",
                "В таблице повторяется строка затрат",
                "Совпали работа, объём, реквизиты и сумма. Проверить повторное включение.",
                [seen[key], item["evidence"]],
            )
        seen[key] = item["evidence"]


def collect_invoice_totals(audit, d):
    current = None
    for n, p in enumerate(d["pages"], 1):
        for line in p["lines"]:
            m = re.search(
                r"^Сч[её]т[ -]фактура\s*№\s*([\w/-]+)\s+от", line["text"], re.I
            )
            if m:
                current = (m[1], line_ref(d, n, line), n)
        for rows in p["tables"]:
            for row in rows:
                v = row["values"]
                if (
                    not current
                    or n - current[2] > 2
                    or not any("всего к оплате" in s.lower() for s in v)
                ):
                    continue
                nums = [i for i, s in enumerate(v) if decimal(s) is not None]
                if not nums:
                    continue
                i = nums[-1]
                audit.invoices[current[0]].append(
                    (decimal(v[i]), cre(d, n, row, i), current[1])
                )
                audit.fact(
                    "Счёт-фактура",
                    "№ " + current[0],
                    cre(d, n, row, i),
                    amount=decimal(v[i]),
                )
                current = None
