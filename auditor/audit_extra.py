"""Checks for period, completeness, and form issues described by the customer."""

import calendar
import re
from datetime import date, timedelta

from .audit_values import MONTH, MONTHS, month
from .extract import line_ref, norm, page_text

MONTH_OCR = (
    r"(?:январ[ьяе]|феврал[ьяе]|март[ае]?|апрел[ьяе]|ма[йяе]|июн[ьяе]|июл[ьяе]|"
    r"август[ае]?|сентябр[ьяе]|ок[т]?ябр[ьяе]|ноябр[ьяе]|декабр[ьяе])"
)
MAILING = re.compile(
    r"в\s+(" + MONTH_OCR + r")\s+осуществлено\s+(\d+)\s+рассыл",
    re.I,
)
PURPOSE_MONTH = re.compile(r"за\s+(" + MONTH_OCR + r"(?:\s*[-–—]\s*" + MONTH_OCR + r")?)", re.I)
DAY = re.compile(r"(?<!\d)(\d{2})\.(\d{2})\.(20\d\d)(?!\d)")
START = re.compile(
    r"(?:срок оказания услуг(?: по договору)?|договора)\s+с\s+"
    r"[«\"]?(\d{1,2})[»\"]?\s*(?:[.\s]+)\s*"
    r"(?:(\d{1,2})|(" + MONTH + r"))\s*(?:[.\s]+)\s*(20\d\d)",
    re.I,
)
RATE_SHEET = re.compile(
    r"официальн\w+\s+курс\w*\s+валют|курс\w*\s+иностранн\w+\s+валют",
    re.I,
)
FX_ORDER = re.compile(
    r"поручение на перевод иностранной валюты|сумма в валюте платежа",
    re.I,
)


def named_month(token):
    text = token.lower().replace("ё", "е")
    if text.startswith("ок") and "ябр" in text:
        return 10
    return next(i for i, stem in enumerate(MONTHS, 1) if text.startswith(stem))


def add_months(day, count):
    month0 = day.month - 1 + count
    year = day.year + month0 // 12
    month_n = month0 % 12 + 1
    return date(year, month_n, min(day.day, calendar.monthrange(year, month_n)[1]))


def month_bounds(year, month_n):
    return date(year, month_n, 1), date(year, month_n, calendar.monthrange(year, month_n)[1])


def overlaps(lo, hi, start, end):
    return lo <= end and start <= hi


def docs_of(audit, role):
    return [d for d in audit.docs if d["role"] == role]


def first_line(doc, n, pred):
    for line in doc["pages"][n - 1]["lines"]:
        if pred(line["text"]):
            return line
    return doc["pages"][n - 1]["lines"][0] if doc["pages"][n - 1]["lines"] else None


def regulation(audit, needle):
    for refs in audit.regs.values():
        for ref in refs:
            if needle in ref["quote"].lower():
                return ref
    for doc in docs_of(audit, "contract"):
        for n, page in enumerate(doc["pages"], 1):
            for i, line in enumerate(page["lines"]):
                window = " ".join(item["text"] for item in page["lines"][i : i + 2]).lower()
                if needle in window:
                    return line_ref(doc, n, line)
    return None


def service_start(audit):
    for doc in audit.docs:
        for n, page in enumerate(doc["pages"], 1):
            for line in page["lines"]:
                found = START.search(line["text"])
                if not found:
                    continue
                day = int(found[1])
                month_n = int(found[2]) if found[2] else month(found[3])
                year = int(found[4])
                try:
                    return date(year, month_n, day), line_ref(doc, n, line)
                except ValueError:
                    continue
    return None


def timesheet_anchor(audit):
    for doc in docs_of(audit, "finance"):
        for n, page in enumerate(doc["pages"], 1):
            text = page_text(page)
            if not re.search(r"(?im)^табель\b", text) or "рабочего времени" not in text.lower():
                continue
            for line in page["lines"]:
                dates = re.findall(r"\b\d{2}\.(\d{2})\.(20\d\d)\b", line["text"])
                if len(dates) >= 2 and len(set(dates)) == 1:
                    month_n, year = map(int, dates[0])
                    return (month_n, year), line_ref(doc, n, line)
    return None


def payment_date(page):
    for line in page["lines"]:
        found = DAY.search(line["text"])
        if found:
            try:
                return date(int(found[3]), int(found[2]), int(found[1])), line
            except ValueError:
                continue
    return None, None


def check_mailings(audit):
    if not audit.period:
        return
    report_month, report_year, anchor = audit.period
    for doc in docs_of(audit, "content"):
        statement = None
        for n, page in enumerate(doc["pages"], 1):
            for line in page["lines"]:
                found = MAILING.search(line["text"])
                if found:
                    statement = (n, line, named_month(found[1]), int(found[2]))
                    break
            if statement:
                break
        if not statement:
            continue
        n, line, stated_month, stated_count = statement
        if stated_month != report_month:
            audit.finding(
                "mailing_month",
                "Месяц запуска рассылок расходится с отчётным",
                f"В отчёте указано, что рассылки осуществлены в {stated_month:02}, отчётный месяц {report_month:02}.{report_year}.",
                [line_ref(doc, n, line), anchor],
            )
        seen = set()
        evidence = [line_ref(doc, n, line)]
        for page_n, page in enumerate(doc["pages"][n - 1 :], n):
            stop = False
            for item in page["lines"]:
                text = item["text"]
                if page_n > n and re.match(r"^3\.(?:7\.3\.2|8)\b", text):
                    stop = True
                    break
                found = re.match(r"^\s*(\d{1,2})[\.\)]\s*(?!\d)\S", text)
                if found and 1 <= int(found[1]) <= 20:
                    seen.add(int(found[1]))
                    if len(evidence) < 5:
                        evidence.append(line_ref(doc, page_n, item))
            if stop:
                break
        if len(seen) >= 2 and len(seen) != stated_count:
            audit.finding(
                "mailing_count",
                "Количество рассылок расходится с подтверждением в отчёте",
                f"Указано {stated_count} рассылок, дальше в отчёте перечислены {len(seen)}.",
                evidence,
            )


def check_extra_work(audit):
    if not audit.period:
        return
    start = service_start(audit)
    if not start:
        return
    origin, origin_ref = start
    windows = [
        (origin, origin + timedelta(days=15)),
        (add_months(origin, 6), add_months(origin, 6) + timedelta(days=15)),
    ]
    report_lo, report_hi = month_bounds(audit.period[1], audit.period[0])
    if any(overlaps(lo, hi, report_lo, report_hi) for lo, hi in windows):
        return
    schedule = None
    heading = None
    for doc in docs_of(audit, "contract"):
        for n, page in enumerate(doc["pages"], 1):
            for line in page["lines"]:
                text = line["text"]
                if re.match(r"^3\.1\.\s*анализ продуктов", text, re.I):
                    heading = line_ref(doc, n, line)
                if "в течение 10 дней с даты заключения" in text.lower() and "6 месяц" in text.lower():
                    schedule = line_ref(doc, n, line)
    if not schedule:
        return
    for fact in audit.facts:
        if fact["kind"] != "Финансовая строка":
            continue
        if "анализ продуктов" not in fact["name"].lower():
            continue
        if fact.get("actual") in (None, "None"):
            continue
        audit.finding(
            "extra_work",
            "Услуга не предусмотрена техническим заданием в этом периоде",
            "Анализ продуктов Заказчика по ТЗ выполняется в течение 10 дней с даты начала услуг и повторно через 6 месяцев. Отчётный месяц не пересекается с этими сроками.",
            [fact["evidence"], schedule, heading or origin_ref, audit.period[2]],
        )


def check_profit(audit):
    basis = None
    for doc in docs_of(audit, "contract"):
        for n, page in enumerate(doc["pages"], 1):
            for line in page["lines"]:
                if line["text"].startswith("2.4.") and "включает в себя все затраты" in line["text"].lower():
                    basis = line_ref(doc, n, line)
                    break
    for doc in docs_of(audit, "finance"):
        for n, page in enumerate(doc["pages"], 1):
            for line in page["lines"]:
                if re.search(r"\bприбыль\b", line["text"], re.I):
                    refs = [line_ref(doc, n, line)]
                    if basis:
                        refs.append(basis)
                    audit.finding(
                        "profit",
                        "В расчёт стоимости включена прибыль",
                        "Цена договора включает затраты исполнителя. Строка прибыли в расчёте не опирается на условия договора.",
                        refs,
                    )
                    return


def check_staff_payments(audit):
    if not audit.period:
        return
    sheet = timesheet_anchor(audit)
    if not sheet or sheet[0] == audit.period[:2]:
        return
    (sheet_month, sheet_year), sheet_ref = sheet
    report_month, report_year, anchor = audit.period
    for doc in docs_of(audit, "finance"):
        for n, page in enumerate(doc["pages"], 1):
            text = page_text(page).lower()
            if "платежн" not in text and "платёжн" not in text:
                continue
            salary = re.search(
                r"заработн\w*\s+плат|аванс согласно реестру|выплата согласно реестру",
                text,
            )
            tax = "единый налоговый платеж" in text or "единый налоговый платёж" in text
            if not salary and not tax:
                continue
            line = first_line(
                doc,
                n,
                lambda s: re.search(
                    r"заработн|аванс согласно|выплата согласно|единый налоговый",
                    s,
                    re.I,
                ),
            )
            code = "salary_period" if salary else "tax_period"
            title = (
                "Зарплатный платёж относится к другому периоду"
                if salary
                else "Налоговый платёж относится к другому периоду"
            )
            audit.finding(
                code,
                title,
                f"Табель в комплекте относится к {sheet_month:02}.{sheet_year}, отчётный месяц {report_month:02}.{report_year}. Приложенный платёж подтверждает расходы другого периода.",
                [line_ref(doc, n, line), sheet_ref, anchor],
            )


def check_subscription(audit):
    if not audit.period:
        return
    report_month, report_year, anchor = audit.period
    for doc in docs_of(audit, "finance"):
        for n, page in enumerate(doc["pages"], 1):
            text = page_text(page)
            if "подписк" not in text.lower():
                continue
            blob = " ".join(line["text"] for line in page["lines"])
            found = PURPOSE_MONTH.search(blob)
            if not found or "подписк" not in blob.lower():
                continue
            purpose = first_line(doc, n, lambda s: "подписк" in s.lower() or PURPOSE_MONTH.search(s))
            months = [named_month(token) for token in re.findall(MONTH_OCR, found[1], re.I)]
            if not months or report_month in months:
                continue
            paid, date_line = payment_date(page)
            if paid and paid.month == report_month and paid.year == report_year:
                continue
            audit.finding(
                "sub_period",
                "Оплата подписки относится к другому периоду",
                "В назначении платежа указаны месяцы "
                + ", ".join(f"{m:02}" for m in months)
                + f", отчётный месяц {report_month:02}.{report_year}.",
                [line_ref(doc, n, purpose), line_ref(doc, n, date_line or purpose), anchor],
            )


def check_act_name(audit):
    contract_plural = None
    for doc in docs_of(audit, "contract"):
        for n, page in enumerate(doc["pages"][:2], 1):
            for line in page["lines"]:
                if re.search(r"оказать услуги\b|оказание услуг\b", line["text"], re.I):
                    contract_plural = line_ref(doc, n, line)
                    break
            if contract_plural:
                break
    if not contract_plural:
        return
    for doc in docs_of(audit, "act"):
        for n, page in enumerate(doc["pages"][:1], 1):
            for line in page["lines"]:
                if re.search(r"оказание услуги\b", line["text"], re.I):
                    audit.finding(
                        "act_name",
                        "Наименование услуги в акте расходится с предметом договора",
                        "В договоре предмет указан как оказание услуг, в акте — оказание услуги.",
                        [line_ref(doc, n, line), contract_plural],
                    )
                    return


def tz_headings(audit):
    headings = []
    started = False
    for doc in docs_of(audit, "contract"):
        for n, page in enumerate(doc["pages"], 1):
            for line in page["lines"]:
                text = line["text"]
                if re.search(r"состав услуг", text, re.I):
                    started = True
                    continue
                if not started:
                    continue
                found = re.match(r"^(\d+\.\d+)\.?\s*(.+)", text)
                if found and not re.match(r"^\d+\.\d+\.\d+", text):
                    current = tuple(map(int, found[1].split(".")))
                    if headings and current <= tuple(map(int, headings[-1][0].split("."))):
                        return headings
                    headings.append((found[1], found[2], line_ref(doc, n, line)))
                elif headings and re.match(r"^\d+\.\s+\S", text) and not re.match(r"^\d+\.\d+", text):
                    return headings
    return headings


def title_present(title, blob):
    words = [
        w
        for w in re.findall(r"[а-яё]{5,}", title.lower())
        if w not in ("исполнитель", "системы", "услуги", "оказание")
    ]
    if not words:
        return norm(title).lower()[:18] in blob
    return sum(word[:5] in blob for word in words[:3]) >= min(2, len(words[:3]))


def check_toc(audit):
    basis = regulation(audit, "последовательности пунктов")
    headings = tz_headings(audit)
    if not basis or len(headings) < 2:
        return
    for doc in docs_of(audit, "content"):
        toc_page = None
        for n, page in enumerate(doc["pages"][:3], 1):
            if any(re.search(r"содержание|оглавление", line["text"], re.I) for line in page["lines"]):
                toc_page = n
                break
        if not toc_page:
            continue
        toc = doc["pages"][toc_page - 1]
        blob = page_text(toc).lower()
        hits = [item for item in headings if item[0] in blob or title_present(item[1], blob)]
        if len(hits) * 2 >= len(headings):
            continue
        # OCR of a contents page is too noisy to treat as a numbering error by itself.
        if toc.get("method") == "OCR" and any(item[0] in blob for item in headings):
            continue
        line = first_line(doc, toc_page, lambda s: True)
        audit.finding(
            "toc_order",
            "Содержание не повторяет нумерацию и порядок пунктов ТЗ",
            "Регламент требует, чтобы содержание повторяло нумерацию и последовательность пунктов технического задания.",
            [line_ref(doc, toc_page, line), basis, headings[0][2]],
        )


def check_process(audit):
    basis = regulation(audit, "процесс исполнения")
    if not basis:
        return
    contents = docs_of(audit, "content")
    if len(contents) != 1:
        return
    doc = contents[0]
    body = doc["pages"][1:]
    if not body:
        return
    if any(page.get("figures") or page.get("image") for page in body):
        return
    body_page = next(
        (
            n
            for n, page in enumerate(doc["pages"][1:], 2)
            if page["lines"] and "содержание" not in page["lines"][0]["text"].lower()
        ),
        None,
    )
    if not body_page:
        return
    line = doc["pages"][body_page - 1]["lines"][0]
    audit.finding(
        "content_process",
        "Нет материалов о процессе оказания услуг",
        "Регламент требует данные и фотоматериалы о процессе исполнения услуг. В основной части отчёта изображения не обнаружены.",
        [basis, line_ref(doc, body_page, line)],
    )


def check_exchange(audit):
    foreign = [
        fact
        for fact in audit.facts
        if fact["kind"] == "Финансовая строка"
        and fact.get("currency")
        and fact["currency"] != "RUB"
        and fact.get("actual") not in (None, "None")
    ]
    if not foreign:
        return
    rate = None
    order = None
    for doc in docs_of(audit, "finance"):
        for n, page in enumerate(doc["pages"], 1):
            text = page_text(page)
            if RATE_SHEET.search(text):
                rate = line_ref(doc, n, first_line(doc, n, lambda s: RATE_SHEET.search(s)))
            if re.search(r"сумма в валюте платежа|swift", text, re.I):
                order = line_ref(
                    doc,
                    n,
                    first_line(
                        doc,
                        n,
                        lambda s: re.search(r"сумма в валюте платежа|swift|поручение", s, re.I),
                    ),
                )
            elif order is None and n > 2 and FX_ORDER.search(text):
                order = line_ref(
                    doc,
                    n,
                    first_line(doc, n, lambda s: FX_ORDER.search(s)),
                )
    if rate:
        return
    fact = foreign[0]
    refs = [fact["evidence"]]
    if order:
        refs.append(order)
    audit.finding(
        "exchange_rate",
        "Нет курса пересчёта валютных затрат",
        f"В финансовой таблице фактические затраты указаны в {fact['currency']}. В отчёте нет страницы с курсом пересчёта в рубли.",
        refs,
        "Высокая",
    )


def check_submission(audit):
    check_mailings(audit)
    check_extra_work(audit)
    check_profit(audit)
    check_staff_payments(audit)
    check_subscription(audit)
    check_act_name(audit)
    check_toc(audit)
    check_process(audit)
    check_exchange(audit)
