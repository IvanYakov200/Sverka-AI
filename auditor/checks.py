"""Contract checks. All amounts are Decimal and every claim points to source fragments."""

import calendar
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .extract import line_ref, norm, page_text, ref, word_ref

MONTHS = [
    "январ",
    "феврал",
    "март",
    "апрел",
    "ма",
    "июн",
    "июл",
    "август",
    "сентябр",
    "октябр",
    "ноябр",
    "декабр",
]
MONTH = r"(?:январ[ьяе]|феврал[ьяе]|март[ае]?|апрел[ьяе]|ма[йяе]|июн[ьяе]|июл[ьяе]|август[ае]?|сентябр[ьяе]|октябр[ьяе]|ноябр[ьяе]|декабр[ьяе])"
NUMBER = r"\d[\d \u00a0]*(?:[.,]\d{1,2})?"
INVOICE = r"(?:с[\\/]ф|сч[её]т[ -]фактур[а-я]*)\s*№\s*([\w/-]+)"
CENT = Decimal(".01")


def decimal(value):
    s = re.sub(r"\s|₽|руб\.?", "", value, flags=re.I).replace(",", ".")
    if re.fullmatch(r"\d+-\d{2}", s):
        s = s.replace("-", ".")
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def rub(v):
    return f"{v:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def month(s):
    return next(i for i, v in enumerate(MONTHS, 1) if s.lower().startswith(v))


def cre(doc, n, row, i):
    return ref(doc, n, row["values"][i], row["cells"][i] or row["box"])


def rowref(doc, n, row):
    return ref(doc, n, " · ".join(v for v in row["values"] if v), row["box"])


class Audit:
    def __init__(self, docs):
        self.docs = docs
        self.facts = []
        self.findings = []
        self.matches = []
        self.sections = []
        self.invoices = defaultdict(list)
        self.notes = []
        self.seen_costs = {}
        self.period = None
        self.bill = {}
        self.payable = []
        self.regs = {}
        self.event = None

    def finding(self, code, title, detail, refs, severity="Средняя"):
        self.findings.append(
            dict(
                code=code, title=title, detail=detail, evidence=refs, severity=severity
            )
        )

    def fact(self, kind, name, evidence, **fields):
        item = {"kind": kind, "name": name, "evidence": evidence}
        item.update(
            {k: str(v) if isinstance(v, Decimal) else v for k, v in fields.items()}
        )
        self.facts.append(item)
        return item

    def run(self):
        for d in self.docs:
            for n, p in enumerate(d["pages"], 1):
                if d["role"] == "contract":
                    self.contract_lines(d, n, p)
                if d["role"] == "finance" and n == 1:
                    self.report_period(d, n, p)
                if d["role"] == "act" and n == 1:
                    self.act_header(d, n, p)
                if d["role"] == "bill" and n == 1:
                    self.bill_lines(d, n, p)
                for table in p["tables"]:
                    self.table(d, n, table)
            if d["role"] == "finance":
                self.primary(d)
        self.cross()
        return self

    def contract_lines(self, d, n, p):
        for i, line in enumerate(p["lines"]):
            s = line["text"]
            clause = re.match(r"^(\d+\.\d+(?:\.\d+)?)\.\s*(.+)", s)
            if clause:
                self.regs.setdefault(clause[1], []).append(line_ref(d, n, line))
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
                self.event = (lo, hi, line_ref(d, n, line))
                self.fact(
                    "Срок",
                    "Дни работы выставки",
                    line_ref(d, n, line),
                    start=lo.isoformat(),
                    end=hi.isoformat(),
                )

    def report_period(self, d, n, p):
        for line in p["lines"]:
            s = line["text"].lower()
            m = re.search(r"за\s+(" + MONTH + r")\s+(20\d\d)", s)
            if m:
                self.period = (month(m[1]), int(m[2]), line_ref(d, n, line))
                break
            m = re.search(r"период.*?\d\d\.(\d\d)\.(20\d\d)", s)
            if m and 1 <= int(m[1]) <= 12:
                self.period = (int(m[1]), int(m[2]), line_ref(d, n, line))
                break
        if self.period:
            mo, yr, r = self.period
            self.fact(
                "Период",
                "Отчётный период",
                r,
                start=f"{yr}-{mo:02}-01",
                end=f"{yr}-{mo:02}-{calendar.monthrange(yr, mo)[1]}",
            )

    def act_header(self, d, n, p):
        for line in p["lines"][:5]:
            if re.match(r"Приложение\s*№\s*\d+", line["text"], re.I):
                self.finding(
                    "act_form",
                    "В шапке акта осталось обозначение приложения",
                    "Проверить, перенесена ли в подписываемый акт шапка образца.",
                    [line_ref(d, n, line)],
                    "Низкая",
                )
                break

    def bill_lines(self, d, n, p):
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
        self.bill[d["id"]] = out

    def table(self, d, n, rows):
        role = d["role"]
        header = " ".join(" ".join(r["values"]) for r in rows[:3]).lower()
        flat = re.sub(r"\s", "", header)
        if role == "finance" and "реквизитыпервичных" in flat:
            self.finance_table(d, n, rows)
        elif role == "finance" and "час" in flat and "ставк" in flat:
            for row in rows:
                vals = row["values"]
                if len(vals) < 6 or not vals[0].isdigit():
                    continue
                rate, hours, total = map(decimal, vals[3:6])
                if None in (rate, hours, total):
                    continue
                self.fact(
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
                self.product(rate, hours, total, rowref(d, n, row))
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
                    self.finding(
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
                self.fact(
                    "Калькуляция",
                    vals[1],
                    rowref(d, n, row),
                    item=vals[0].rstrip("."),
                    unit=vals[2],
                    qty=q,
                    rate=price,
                    amount=total,
                )
                self.product(price, q, total, rowref(d, n, row))
        elif role == "act":
            for row in rows:
                v = row["values"]
                if (
                    any(re.fullmatch(r"ИТОГО\s*:?", s, re.I) for s in v)
                    and decimal(v[-1]) is not None
                ):
                    self.payable.append((decimal(v[-1]), cre(d, n, row, -1)))
                if len(v) == 9 and re.fullmatch(r"\d+(?:\.\d+)*\.?", v[0]):
                    q, price, total = map(decimal, v[-3:])
                    if None not in (q, price, total) or (
                        v[2] and all(x in ("-", "—", "–") for x in v[-3:])
                    ):
                        self.fact(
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
                            self.product(price, q, total, rowref(d, n, row))
        elif role == "upd":
            for row in rows:
                v = row["values"]
                if len(v) >= 12 and any("акциз" in x.lower() for x in v) and len(v) > 6:
                    j = next(i for i, x in enumerate(v) if "акциз" in x.lower())
                    if j >= 7 and j + 3 < len(v) and decimal(v[j + 3]) is not None:
                        self.fact(
                            "УПД",
                            v[j - 7],
                            rowref(d, n, row),
                            unit=v[j - 4],
                            qty=decimal(v[j - 3]),
                            amount=decimal(v[j + 3]),
                        )

    def product(self, price, qty, total, r):
        expected = (price * qty).quantize(CENT, rounding=ROUND_HALF_UP)
        if abs(expected - total) > CENT:
            self.finding(
                "product",
                "Не сходится произведение",
                f"{qty} × {rub(price)} = {rub(expected)}, в строке {rub(total)}.",
                [r],
                "Высокая",
            )

    def finance_table(self, d, n, rows):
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
        seen = self.seen_costs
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
            item = self.fact(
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
                self.finding(
                    "duplicate",
                    "В таблице повторяется строка затрат",
                    "Совпали работа, объём, реквизиты и сумма. Проверить повторное включение.",
                    [seen[key], item["evidence"]],
                )
            seen[key] = item["evidence"]

    def primary(self, d):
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
                    self.invoices[current[0]].append(
                        (decimal(v[i]), cre(d, n, row, i), current[1])
                    )
                    self.fact(
                        "Счёт-фактура",
                        "№ " + current[0],
                        cre(d, n, row, i),
                        amount=decimal(v[i]),
                    )
                    current = None

    def cross(self):
        groups = defaultdict(list)
        for f in self.facts:
            if (
                f["kind"] == "Финансовая строка"
                and f.get("actual") is not None
                and len(f["invoice"]) == 1
                and f["currency"] == "RUB"
            ):
                groups[f["invoice"][0]].append(f)
        for num, items in groups.items():
            hits = self.invoices.get(num, [])
            if len(hits) != 1 or len(items) != 1:
                continue
            f = items[0]
            val = Decimal(f["actual"])
            total, r, head = hits[0]
            self.matches.append(
                {
                    "work": f["name"],
                    "method": "Номер счёта-фактуры",
                    "evidence": [f["evidence"], head, r],
                }
            )
            if val != total:
                self.finding(
                    "invoice_actual",
                    "Фактические затраты расходятся со счётом-фактурой",
                    f"В строке «{f['name']}» {rub(val)}, в счёте-фактуре № {num} {rub(total)}. Разница {rub(abs(val - total))}. Проверить полное отнесение счёта на строку.",
                    [f["evidence"], r, head],
                    "Высокая",
                )
        for bill in self.bill.values():
            if self.period:
                mo, yr, anchor = self.period
                if "period" in bill and bill["period"][0] != mo:
                    self.finding(
                        "bill_period",
                        "В счёте указан другой месяц",
                        "Месяц в описании услуги расходится с периодом финансового отчёта.",
                        [anchor, bill["period"][1]],
                    )
                if "date" in bill and bill["date"][0] < date(
                    yr, mo, calendar.monthrange(yr, mo)[1]
                ):
                    self.finding(
                        "bill_early",
                        "Счёт датирован до окончания периода",
                        "Проверить основание для выставления счёта до завершения услуг.",
                        [anchor, bill["date"][1]],
                    )
            if "total" in bill and len(self.payable) == 1 and len(self.bill) == 1:
                a, r = self.payable[0]
                b, s = bill["total"]
                if a != b:
                    self.finding(
                        "bill_amount",
                        "Сумма счёта расходится с итогом акта",
                        f"По акту {rub(a)}, в счёте {rub(b)}.",
                        [r, s],
                        "Высокая",
                    )
        if self.event:
            lo, hi, anchor = self.event
            for d in self.docs:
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
                                self.finding(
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

    def completeness(self):
        # Apply the title template of this contract, keeping other uses of the same clause number out.
        for d in self.docs:
            if d["role"] not in ("finance", "content"):
                continue
            p = d["pages"][0]
            text = page_text(p).lower()
            clause = "4.2" if d["role"] == "content" else "5.2"
            basis = [
                r for r in self.regs.get(clause, []) if "титульн" in r["quote"].lower()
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
                self.finding(
                    "title_" + d["role"],
                    "Проверить поля согласования на титульном листе",
                    "На титуле не распознаны обозначения согласования и утверждения. Сверить оформленный лист с применимой формой.",
                    [line_ref(d, 1, top), basis[0]],
                )
        # Look for the report section of a charged, named TZ obligation across the whole narrative.
        contents = [d for d in self.docs if d["role"] == "content"]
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
        for f in self.facts:
            if f["kind"] != "Финансовая строка":
                continue
            for number, refs in self.regs.items():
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
                    self.finding(
                        "missing_section",
                        "Не найдено явное подтверждение пункта " + number,
                        f"Работа «{f['name']}» включена в затраты. На страницах 2–{len(d['pages'])} содержательного отчёта поиск по номеру и словам заголовка не нашёл подтверждения. Проверить иные формулировки и иллюстрации.",
                        [heading, f["evidence"], line_ref(d, 2, excerpt[0])],
                    )
                break

    def documentary(self):
        for d in self.docs:
            for n, p in enumerate(d["pages"], 1):
                lines = p["lines"]
                text = page_text(p)
                if d["role"] == "content":
                    for line in lines:
                        bad = re.search(
                            r"(?<![\d.])([01]?\d|2[0-3]):(\d{2,3})(?!\d)", line["text"]
                        )
                        if bad and (len(bad[2]) != 2 or int(bad[2]) >= 60):
                            self.finding(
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
                        self.finding(
                            "request_id",
                            "В справке указаны разные номера заявки",
                            "Номера в заголовке и тексте: " + ", ".join(refs) + ".",
                            list(refs.values()),
                        )
                if (
                    self.period
                    and re.search(r"(?im)^табель\b", text)
                    and "рабочего времени" in text.lower()
                ):
                    for line in lines:
                        dates = re.findall(
                            r"\b\d{2}\.(\d{2})\.(20\d\d)\b", line["text"]
                        )
                        if len(dates) >= 2 and len(set(dates)) == 1:
                            m, y = map(int, dates[0])
                            if (m, y) != self.period[:2]:
                                self.finding(
                                    "timesheet_period",
                                    "Период табеля расходится с отчётным",
                                    f"Даты табеля относятся к {m:02}.{y}.",
                                    [self.period[2], line_ref(d, n, line)],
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
                    for num, hits in self.invoices.items():
                        if len(hits) != 1:
                            continue
                        total, r, head = hits[0]
                        # Require a matching service name in the invoice description and explanatory note.
                        invpage = self.docs_by_id(r["doc"])["pages"][r["page"] - 1]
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
                            self.finding(
                                "note_amount",
                                "Сумма в пояснении расходится с первичкой",
                                f"В пояснении {rub(val)}, по счёту-фактуре № {num} {rub(total)}.",
                                [line_ref(d, n, line), r],
                                "Высокая",
                            )

        for d in self.docs:
            if d["role"] == "finance":
                self.staff_refs(d)

    def staff_refs(self, d):
        rows = [
            f
            for f in self.facts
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
                    self.finding(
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
                                self.finding(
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
                        self.finding(
                            "timesheet_id",
                            "Номер табеля расходится со ссылкой в таблице",
                            f"В строке указан {m[1]}, в приложении распознано {t[1]}. Проверить чтение номера.",
                            [f["fields"]["documents"], line_ref(d, n, line)],
                        )
                        return

    def docs_by_id(self, ident):
        return next(d for d in self.docs if d["id"] == ident)
