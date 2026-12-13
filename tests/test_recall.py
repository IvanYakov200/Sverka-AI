import unittest
from datetime import date

from auditor.checks import Audit
from auditor.illustrations import check_illustrations, page_box
from auditor.ml import other_work, semantic, topic_words
from auditor.positions import reconcile
from auditor.primary import cited_documents, collect, verify_primary


def evidence(doc, page=1, text="фрагмент"):
    return {"doc": doc, "page": page, "quote": text, "box": [0.05, 0.12, 0.8, 0.19]}


def line(text):
    return {"text": text, "box": [0.05, 0.12, 0.8, 0.19]}


def page(*texts, figures=()):
    return {
        "lines": [line(t) for t in texts],
        "tables": [],
        "figures": list(figures),
        "method": "PDF",
    }


class RecallTests(unittest.TestCase):
    def test_partial_delivery_uses_rate_and_compatible_units(self):
        a = Audit([])
        a.fact(
            "Калькуляция",
            "Аренда",
            evidence("contract"),
            item="2",
            qty="40",
            unit="кв.м.",
            rate="3",
            amount="120",
        )
        row = a.fact("УПД", "Аренда", evidence("upd"), qty="10", unit="м²", amount="30")
        reconcile(a)
        self.assertEqual(a.findings, [])
        row["amount"] = "35"
        reconcile(a)
        self.assertEqual([f["code"] for f in a.findings], ["upd_price"])

    def test_monthly_act_compared_to_financial_price(self):
        a = Audit([])
        a.fact(
            "Акт",
            "Перевод",
            evidence("act"),
            unit="шт",
            qty="3",
            rate="10",
            amount="30",
        )
        a.fact(
            "Финансовая строка",
            "Перевод",
            evidence("finance"),
            unit="шт.",
            qty="3",
            planned="30",
            actual="25",
        )
        reconcile(a)
        self.assertEqual(a.findings, [])

    def test_forms_and_references_are_distinct(self):
        p = page("Счет на оплату № 77 от 01.08.2026")
        p["tables"] = [
            [{"box": [0, 0, 1, 0.5], "values": ["Реквизиты первичных документов"]}]
        ]
        docs = [
            {
                "role": "finance",
                "id": "f",
                "pages": [
                    p,
                    page(
                        "ПЛАТЁЖНОЕ ПОРУЧЕНИЕ 8 03.08.2026",
                        "Оплата по сч.№77 от 01.08.2026",
                    ),
                ],
            }
        ]
        registry, _ = collect(docs)
        self.assertNotIn(("bill", "77"), registry)
        a = Audit(docs)
        verify_primary(a)
        self.assertEqual(a.findings[0]["code"], "unknown_bill")
        docs[0]["pages"].append(page("Счет на оплату № 77 от 01.08.2026"))
        a = Audit(docs)
        verify_primary(a)
        self.assertEqual(a.findings, [])
        self.assertEqual(
            list(cited_documents("п/п 8 от 03.08.26, № 9 от 04.08.2026")),
            [("payment", "8", date(2026, 8, 3)), ("payment", "9", date(2026, 8, 4))],
        )

    def test_ocr_period_requires_a_toolbar_and_respects_overlap(self):
        toolbar = {
            "box": [0, 0, 1, 0.4],
            "lines": [
                line("Динамика рассылок. Заказы с 01.09.2026 до 30.09.2026"),
                line("Процент доставок и конверсия"),
            ],
        }
        doc = {"id": "f", "role": "content", "pages": [page(figures=[toolbar])]}
        a = Audit([doc])
        a.period = (10, 2026, evidence("finance"))
        check_illustrations(a, False)
        self.assertEqual([f["code"] for f in a.findings], ["filter_period"])
        self.assertEqual(a.findings[0]["evidence"][0]["doc"], "f")
        toolbar["lines"][0] = line("Фильтр от 01.09.2026 до 03.10.2026")
        a.findings.clear()
        check_illustrations(a, False)
        self.assertEqual(a.findings, [])
        self.assertEqual(
            page_box([0.2, 0.3, 0.6, 0.7], [0, 0.25, 1, 0.75]), [0.2, 0.4, 0.6, 0.6]
        )

    def test_contradiction_about_sibling_work_is_not_attributed_to_target(self):
        titles = ["Печать 2 каталога", "Печать 3 каталога"]
        names = {topic_words(t) for t in titles}
        self.assertTrue(
            other_work("Печать 2 (два) каталога выполнена.", titles[1], names)
        )
        self.assertFalse(other_work("Печать 3 каталога отменена.", titles[1], names))

    def test_retrieval_returns_several_anchored_sources_without_model(self):
        figure = {
            "box": [0.1, 0.2, 0.9, 0.6],
            "lines": [line("Иллюстрация выполненного перевода документа")],
        }
        d = {
            "id": "report",
            "role": "content",
            "pages": [
                page("Титул"),
                page("Описание перевода технического текста", figures=[figure]),
                page("Результаты проверки выполненного перевода"),
            ],
        }
        a = Audit([d])
        a.fact("Калькуляция", "Перевод технического текста", evidence("contract"))
        semantic(a, False)
        candidates = a.matches[0]["candidates"]
        self.assertEqual(len(candidates), 3)
        self.assertIn("Иллюстрация", {c["type"] for c in candidates})
        self.assertEqual({c["evidence"]["doc"] for c in candidates}, {"report"})
