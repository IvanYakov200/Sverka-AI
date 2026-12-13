import unittest
from decimal import Decimal
from auditor.checks import Audit, decimal
from auditor.extract import read_doc
from auditor.paths import CONTRACTS


class AuditTests(unittest.TestCase):
    def test_money(self):
        self.assertEqual(decimal("180\u00a0000,00"), Decimal("180000.00"))
        self.assertEqual(decimal("123 546-00"), Decimal("123546.00"))
        self.assertIsNone(decimal("№ 10983"))

    @unittest.skipUnless(
        (CONTRACTS / "Договор 1").is_dir(), "Нужны локальные примеры МЭЦ"
    )
    def test_invoice_uses_actual_not_budget(self):
        folder = CONTRACTS / "Договор 1"
        for version in (x for x in folder.iterdir() if x.is_dir()):
            doc = read_doc(next(version.glob("Финанс*.pdf")), ocr=False)
            result = Audit([doc]).run()
            findings = [f for f in result.findings if f["code"] == "invoice_actual"]
            if version.name == "С ошибками":
                self.assertEqual(len(findings), 1)
                self.assertIn("5 000,00", findings[0]["detail"])
                self.assertEqual(
                    [r["page"] for r in findings[0]["evidence"]][:2], [2, 13]
                )
            else:
                self.assertEqual(findings, [])

    @unittest.skipUnless(
        (CONTRACTS / "Договор 1/С ошибками").is_dir(), "Нужны локальные примеры МЭЦ"
    )
    def test_covered_cell_is_excluded_from_evidence(self):
        import pdfplumber
        from auditor.extract import visible_page

        path = next((CONTRACTS / "Договор 1/С ошибками").glob("Финанс*.pdf"))
        with pdfplumber.open(path) as pdf:
            table = visible_page(pdf.pages[1]).find_tables()[0]
            self.assertEqual(table.extract()[4][-1], "")

    def test_shared_payment_is_not_automatically_recounted(self):
        r = {"doc": "test", "page": 1, "box": [0, 0, 1, 1], "quote": "строка"}
        audit = Audit([])
        audit.invoices["12"] = [(Decimal("100"), r, r)]
        for amount in ("30", "70"):
            audit.fact(
                "Финансовая строка",
                "Работа",
                r,
                actual=amount,
                currency="RUB",
                invoice=["12"],
            )
        audit.cross()
        self.assertFalse(any(f["code"] == "invoice_actual" for f in audit.findings))

    def test_time_is_not_network_port(self):
        def findings(value):
            a = Audit(
                [
                    {
                        "role": "content",
                        "id": "d",
                        "pages": [{"lines": [{"text": value, "box": [0, 0, 1, 1]}]}],
                    }
                ]
            )
            a.documentary()
            return [f["code"] for f in a.findings]

        self.assertEqual(findings("10.15.56.2:516"), [])
        self.assertEqual(findings("10.11.2025 12:200"), ["invalid_time"])


if __name__ == "__main__":
    unittest.main()
