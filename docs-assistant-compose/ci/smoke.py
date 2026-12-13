"""Контрольный запрос к развёрнутому ассистенту с учебным регламентом."""

import json
import re
from urllib.request import Request, urlopen


question = "Сколько рабочих дней даётся на сдачу авансового отчёта после возвращения?"
request = Request(
    "http://127.0.0.1:8001/ask",
    data=json.dumps({"question": question}).encode(),
    headers={"Content-Type": "application/json"},
)
with urlopen(request, timeout=70) as response:
    answer = json.load(response)["answer"]

if not re.search(r"\b(?:5|пять|пяти)\s+рабочих\s+дней\b", answer, re.IGNORECASE):
    raise SystemExit("В ответе на контрольный вопрос не найден срок «пять рабочих дней».")
print("Контрольный запрос /ask прошёл проверку.")
