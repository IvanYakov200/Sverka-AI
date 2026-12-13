import os

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(title="Ассистент по документам", version="1.0.0")
MODEL_BASE_URL = os.getenv("MODEL_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
EXCERPT = "Авансовый отчёт сдаётся в течение пяти рабочих дней после возвращения."


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=500)


@app.get("/ready")
def ready():
    try:
        response = httpx.get(f"{MODEL_BASE_URL}/health", timeout=3)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Модель пока недоступна") from exc
    return {"status": "ready", "version": app.version}


@app.post("/ask")
def ask(body: Question):
    messages = [
        {
            "role": "system",
            "content": (
                "Ответь по-русски по приведённому фрагменту. "
                "Если сведений недостаточно, скажи об этом."
            ),
        },
        {"role": "user", "content": f"Фрагмент: {EXCERPT}\nВопрос: {body.question}"},
    ]
    try:
        response = httpx.post(
            f"{MODEL_BASE_URL}/v1/chat/completions",
            json={
                "model": "docs-llm",
                "messages": messages,
                "temperature": 0,
                "max_tokens": 128,
            },
            timeout=httpx.Timeout(60, connect=3),
        )
        response.raise_for_status()
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "Модель не успела ответить") from exc
    except httpx.ConnectError as exc:
        raise HTTPException(503, "Модель пока недоступна") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Ошибка обращения к модели") from exc

    try:
        answer = response.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(502, "Неожиданный формат ответа модели") from exc
    if not isinstance(answer, str) or not answer.strip():
        raise HTTPException(502, "Модель вернула пустой ответ")
    return {"answer": answer, "context_source": "Демо-регламент, v2, пункт 4.2"}
