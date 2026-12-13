"""Reproduce the six independent audits and score findings one-to-one."""

import argparse
import csv
import json
from .extract import atomic_json
from .paths import ANNOTATIONS, EVALUATION, EXAMPLES
from .runner import run, samples


def evaluate(rebuild, qwen):
    with (ANNOTATIONS / "gold.tsv").open(encoding="utf-8") as source:
        gold = list(csv.DictReader(source, delimiter="\t"))
    results = []
    for label, contract, files in samples():
        num = contract.parent.name.split()[-1]
        bad = "С ошибками" in label
        key = f"case-{num}-" + ("errors" if bad else "accepted")
        out = EXAMPLES / key
        if rebuild or not (out / "report.json").is_file():
            rep = run(
                contract,
                files,
                out,
                qwen=qwen,
                progress=lambda s: print(key, s, flush=True),
            )
        else:
            rep = json.loads((out / "report.json").read_text())
        expected = [dict(v) for v in gold if v["contract"] == num and bad]
        hits = []
        extra = []
        for f in rep["findings"]:
            pos = {
                (rep["documents"][r["doc"]]["role"], r["page"]) for r in f["evidence"]
            }
            match = next(
                (
                    v
                    for v in expected
                    if v["code"] == f["code"] and (v["role"], int(v["page"])) in pos
                ),
                None,
            )
            if match:
                hits.append(match)
                expected.remove(match)
            else:
                extra.append(
                    {"code": f["code"], "detail": f["detail"], "locations": sorted(pos)}
                )
        results.append(
            {
                "kit": label,
                "folder": key,
                "tp": len(hits),
                "unmatched": len(extra),
                "fn": len(expected),
                "hits": hits,
                "extra": extra,
                "misses": expected,
            }
        )
        print(
            key, "TP", len(hits), "лишние", len(extra), "FN", len(expected), flush=True
        )
    atomic_json(EVALUATION / "results.json", results)
    tp = sum(r["tp"] for r in results)
    fp = sum(r["unmatched"] for r in results)
    fn = sum(r["fn"] for r in results)

    def metric(a, b):
        return f"{100 * a / b:.1f}%" if b else "нет примеров"

    lines = [
        "# Проверка на шести комплектах",
        "",
        f"В разметке {len(gold)} замечаний. Найдено {tp}, пропущено {fn}. Лишних сигналов относительно разметки — {fp}.",
        f"Точность {metric(tp, tp + fp)}, полнота {metric(tp, tp + fn)}, F1 {metric(2 * tp, 2 * tp + fp + fn)}.",
        "",
        "| Комплект | Найдено | Лишние сигналы | Пропущено |",
        "|---|---:|---:|---:|",
    ]
    for r in results:
        lines.append(
            f"| [{r['kit']}](../examples/{r['folder']}/report.html) | {r['tp']} | {r['unmatched']} | {r['fn']} |"
        )
    lines += [
        "",
        "## Методика",
        "",
        "Основа разметки — комментарии МЭЦ. Ошибки разных полей разделены. Для групповых нарушений единица оценки — один тип ошибки для указанной части документа. Уточнены физические страницы PDF. Для ошибок полноты указан раздел, где ожидалось подтверждение. Значения TP засчитываются по одному совпадению типа ошибки, роли документа и страницы в доказательствах. Повторный сигнал учитывается как лишний.",
        "",
        "Каждый запуск получает один договор и одну версию сдачи. Парная версия и эталон используются только оценщиком. Все шесть комплектов знакомы разработчику. Числа описывают проверку на демонстрационных данных. Принятые комплекты служат отрицательными примерами по имеющимся комментариям. Новые сигналы вне этой разметки консервативно включены в знаменатель точности, окончательное решение остаётся у эксперта.",
        "",
        "Модельные варианты сопоставления показаны отдельно от замечаний. В метрики входят карточки замечаний, включая гипотезы о противоречии. Для каждой строки ниже перечислены все пропуски и лишние сигналы.",
        "",
    ]
    for r in results:
        if r["misses"] or r["extra"]:
            lines += ["## " + r["kit"], ""]
            lines += [
                "- Пропуск, с. " + v["page"] + " — " + v["description"]
                for v in r["misses"]
            ]
            lines += ["- Лишний сигнал — " + v["detail"] for v in r["extra"]]
            lines += [""]
    (EVALUATION / "RESULTS.md").write_text("\n".join(lines) + "\n")
    return results


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--rebuild", action="store_true")
    p.add_argument("--qwen", action="store_true")
    args = p.parse_args()
    evaluate(args.rebuild, args.qwen)
