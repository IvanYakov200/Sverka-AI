"""Audit state and orchestration for one contract and submission."""

from collections import defaultdict
from decimal import Decimal

from . import audit_fields, audit_rules
from .audit_values import (
    CENT,
    INVOICE,
    MONTH,
    MONTHS,
    NUMBER,
    cre,
    decimal,
    month,
    rowref,
    rub,
)

__all__ = [
    "Audit",
    "CENT",
    "INVOICE",
    "MONTH",
    "MONTHS",
    "NUMBER",
    "cre",
    "decimal",
    "month",
    "rowref",
    "rub",
]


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
                    audit_fields.read_contract_lines(self, d, n, p)
                if d["role"] == "finance" and n == 1:
                    audit_fields.read_report_period(self, d, n, p)
                if d["role"] == "act" and n == 1:
                    audit_fields.check_act_header(self, d, n, p)
                if d["role"] == "bill" and n == 1:
                    audit_fields.read_bill_lines(self, d, n, p)
                for table in p["tables"]:
                    audit_fields.read_table(self, d, n, table)
            if d["role"] == "finance":
                audit_fields.collect_invoice_totals(self, d)
        self.cross()
        return self

    cross = audit_rules.check_consistency
    completeness = audit_rules.check_completeness
    documentary = audit_rules.check_documents

    def docs_by_id(self, ident):
        return next(d for d in self.docs if d["id"] == ident)
