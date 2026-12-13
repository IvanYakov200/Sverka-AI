"""Local project data, generated reports and optional runtime dependencies."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "data/contracts"
UPLOADS = ROOT / "data/uploads"
ANNOTATIONS = ROOT / "data/annotations"
EXAMPLES = ROOT / "reports/examples"
RUNS = ROOT / "reports/runs"
EVALUATION = ROOT / "reports/evaluation"
MODELS = Path(os.environ.get("AUDIT_MODELS", ROOT / "models"))
CACHE = ROOT / ".audit-cache"
OCR = ROOT / "tools/ocr"
