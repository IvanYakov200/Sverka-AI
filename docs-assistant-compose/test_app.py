import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from app import EXCERPT, app


class AssistantTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    @patch("app.httpx.post")
    def test_ask_sends_context_and_returns_model_answer(self, model_post):
        answer = "В течение пяти рабочих дней."
        model_post.return_value = httpx.Response(
            200,
            request=httpx.Request("POST", "http://llm:8000/v1/chat/completions"),
            json={"choices": [{"message": {"content": answer}}]},
        )
        question = "Когда сдавать авансовый отчёт?"
        response = self.client.post("/ask", json={"question": question})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["answer"], answer)
        prompt = model_post.call_args.kwargs["json"]["messages"][-1]["content"]
        self.assertIn(question, prompt)
        self.assertIn(EXCERPT, prompt)

    @patch("app.httpx.post")
    def test_empty_question_skips_model(self, model_post):
        response = self.client.post("/ask", json={"question": ""})
        self.assertEqual(response.status_code, 422)
        model_post.assert_not_called()

    @patch("app.httpx.get", side_effect=httpx.ConnectError("unavailable"))
    def test_readiness_requires_model(self, model_get):
        self.assertEqual(self.client.get("/ready").status_code, 503)
