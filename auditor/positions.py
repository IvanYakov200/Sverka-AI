"""Reconcile contractual quantities and rates with rows for the current period."""

import re
from collections import defaultdict
from decimal import Decimal
from .checks import decimal, rub
from .extract import line_ref


def key(text):
    return re.sub(r"[\W_]+", "", text.casefold().replace("ё", "е"))


def unit(text):
    value = key(text)
    return {
        "квм": "м2",
        "м²": "м2",
        "штук": "шт",
        "месяца": "месяц",
        "мес": "месяц",
    }.get(value, value)


def continuation_rows(audit, estimates):
    # A borderless first row on a continuation page can fall outside the table grid.
    by_id = defaultdict(list)
    for row in estimates:
        by_id[row["item"]].append(row)
    money = r"(?:\d{1,3}(?: \d{3})+|\d+)[,.]\d{2}"
    pattern = re.compile(
        r"^(\d+(?:\.\d+)*)\s+(\S+)\s+\d+\s+"
        + money
        + " "
        + money
        + r" (\d+) ("
        + money
        + ") ("
        + money
        + ")$"
    )
    for doc in audit.docs:
        if doc["role"] != "act":
            continue
        for n, page in enumerate(doc["pages"][1:], 2):
            rows = [r for t in page["tables"] for r in t if len(r["values"]) == 9]
            if not rows:
                continue
            for line in page["lines"]:
                if line["box"][3] > rows[0]["box"][1]:
                    continue
                m = pattern.fullmatch(line["text"])
                if (
                    m
                    and len(by_id[m[1]]) == 1
                    and unit(m[2]) == unit(by_id[m[1]][0]["unit"])
                ):
                    audit.fact(
                        "Акт",
                        by_id[m[1]][0]["name"],
                        line_ref(doc, n, line),
                        item=m[1],
                        qty=decimal(m[3]),
                        unit=m[2],
                        rate=decimal(m[4]),
                        amount=decimal(m[5]),
                    )


def reconcile(audit):
    estimates = [r for r in audit.facts if r["kind"] == "Калькуляция"]
    continuation_rows(audit, estimates)
    financial = [r for r in audit.facts if r["kind"] == "Финансовая строка"]
    # Each source document is compared independently. Different periods may share names.
    docs = defaultdict(list)
    for r in audit.facts:
        if r["kind"] in ("Акт", "УПД", "Финансовая строка"):
            docs[r["kind"], r["evidence"]["doc"]].append(r)
    for (kind, _), rows in docs.items():
        prefix = {"Акт": "act", "Финансовая строка": "fin", "УПД": "upd"}[kind]
        if len(estimates) > 1 and len(rows) == 1 and prefix in ("fin", "upd"):
            row = rows[0]
            total = decimal(row.get("planned") or row.get("amount") or "")
            if total == sum(Decimal(c["amount"]) for c in estimates) and all(
                key(c["name"]) != key(row["name"]) for c in estimates
            ):
                anchor = row["evidence"]
                rules = [
                    r
                    for r in audit.regs.get("5.3.2", [])
                    if "последовательност" in r["quote"].lower()
                ]
                audit.finding(
                    "group_" + prefix,
                    "Позиции калькуляции объединены в одну строку",
                    f"Одна строка на {rub(total)} покрывает итог {len(estimates)} позиций.",
                    [anchor, estimates[0]["evidence"]]
                    + (rules[:1] if prefix == "fin" else []),
                )
                for field, suffix, title in [
                    ("unit", "units", "Единицы измерения"),
                    ("qty", "qty", "Количество"),
                    ("amount", "price", "Стоимость"),
                ]:
                    actual = (
                        row.get("planned")
                        if prefix == "fin" and field == "amount"
                        else row.get(field)
                    )
                    if actual is None:
                        continue
                    if field == "unit" and all(
                        unit(c["unit"]) == unit(actual) for c in estimates
                    ):
                        continue
                    values = "\n".join(
                        f"{c['name']} — {c[field]} {c['unit'] if field == 'qty' else ''}".strip()
                        for c in estimates
                    )
                    audit.finding(
                        prefix + "_" + suffix,
                        title + " по отдельным работам требуют сверки",
                        "В общей строке указано "
                        + str(actual)
                        + ".\nПо калькуляции:\n"
                        + values
                        + "\nРаспределение в документе не показано.",
                        [anchor] + [c["evidence"] for c in estimates],
                    )
                continue
        mismatches = defaultdict(list)
        for row in rows:
            same = [c for c in estimates if key(c["name"]) == key(row["name"])]
            if len(same) != 1:
                if estimates:
                    audit.matches.append(
                        {
                            "work": row["name"],
                            "target": kind + " → калькуляция",
                            "method": "Сверка строк",
                            "status": "Однозначная договорная позиция по названию не найдена.",
                            "evidence": [row["evidence"]],
                        }
                    )
                continue
            c = same[0]
            audit.matches.append(
                {
                    "work": row["name"],
                    "target": kind + " → калькуляция",
                    "method": "Наименование работы",
                    "status": "Договорная позиция и строка представленного документа.",
                    "evidence": [c["evidence"], row["evidence"]],
                }
            )
            if unit(row["unit"]) != unit(c["unit"]):
                mismatches["units"].append(
                    (row, c, f"единица «{row['unit']}», по калькуляции «{c['unit']}»")
                )
                continue
            qty = decimal(row.get("qty") or "")
            if qty is None:
                continue
            if qty > Decimal(c["qty"]):
                mismatches["qty"].append(
                    (row, c, f"объём {qty} превышает договорный объём {c['qty']}")
                )
            amount = decimal(row.get("planned") or row.get("amount") or "")
            expected = Decimal(c["rate"]) * qty
            if amount is not None and abs(amount - expected) > Decimal(".01"):
                mismatches["price"].append(
                    (
                        row,
                        c,
                        f"стоимость {rub(amount)}, по договорной ставке за этот объём {rub(expected)}",
                    )
                )
        if kind == "Акт" and len({r["evidence"]["doc"] for r in financial}) == 1:
            for f in financial:
                # The incurred cost can differ from the contractual price of services.
                candidates = [r for r in rows if key(r["name"]) == key(f["name"])]
                active = [r for r in candidates if r.get("qty") is not None]
                candidates = active or candidates
                if len(candidates) != 1 or unit(candidates[0]["unit"]) != unit(
                    f["unit"]
                ):
                    continue
                r = candidates[0]
                audit.matches.append(
                    {
                        "work": f["name"],
                        "target": "Финансовая строка → акт",
                        "method": "Название и единица работы",
                        "evidence": [f["evidence"], r["evidence"]],
                    }
                )
                for a, b, field in [
                    ("qty", "qty", "qty"),
                    ("amount", "planned", "cost"),
                ]:
                    if f.get(b) is None:
                        continue
                    if Decimal(r.get(a) or "0") != Decimal(f[b]):
                        mismatches[field].append(
                            (
                                r,
                                f,
                                f"акт — {r.get(a) or 'прочерк'}, финансовая строка — {f[b]}",
                            )
                        )
        for field, diffs in mismatches.items():
            label = {
                "units": "Единицы измерения",
                "qty": "Количество",
                "price": "Стоимость",
                "cost": "Стоимость",
            }[field]
            evidence = [v["evidence"] for a, b, _ in diffs for v in (a, b)]
            audit.finding(
                prefix + "_" + field,
                label + " работ расходится с сопоставленными строками",
                "; ".join(f"{a['name']}: {detail}" for a, b, detail in diffs),
                evidence,
            )
