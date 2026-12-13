"""Учебный поиск по вымышленным регламентам. По умолчанию база живёт в памяти."""

import argparse
import sys
from datetime import date
from pathlib import Path

import torch
from qdrant_client import QdrantClient, models
from transformers import AutoModel, AutoTokenizer


COLLECTION = "regulations_demo"
CHUNKS = [
    {
        "id": 101,
        "source": "Командировки, v2, п. 4.2",
        "text": "Авансовый отчёт сдаётся в течение пяти рабочих дней после возвращения.",
        "groups": ["staff"],
        "valid_from": "2026-01-01",
        "valid_until": "2026-12-01",
    },
    {
        "id": 102,
        "source": "Командировки, v3, п. 4.2",
        "text": "Авансовый отчёт сдаётся в течение трёх рабочих дней после возвращения.",
        "groups": ["staff"],
        "valid_from": "2026-12-01",
        "valid_until": None,
    },
    {
        "id": 103,
        "source": "Заявки в ИТ, v1, п. 2",
        "text": "Заявку на замену ноутбука подают через портал технической поддержки.",
        "groups": ["staff"],
        "valid_from": "2026-01-01",
        "valid_until": None,
    },
    {
        "id": 104,
        "source": "Инструкция HR, v1, п. 6",
        "text": "Кадровый резерв пересматривает комиссия отдела кадров в марте.",
        "groups": ["hr"],
        "valid_from": "2026-01-01",
        "valid_until": None,
    },
]


class E5Encoder:
    def __init__(self):
        local = Path(__file__).resolve().parents[1] / "models" / "e5"
        model = local if local.is_dir() else "intfloat/multilingual-e5-small"
        self.tokenizer = AutoTokenizer.from_pretrained(model)
        self.model = AutoModel.from_pretrained(model).eval()
        if sys.platform == "darwin":
            # На старых Mac для матричных операций нужны выровненные в памяти веса.
            for weight in self.model.parameters():
                if weight.data_ptr() % 64:
                    weight.data = weight.detach().clone()

    @torch.inference_mode()
    def encode(self, texts):
        inputs = self.tokenizer(
            texts, padding=True, truncation=True, max_length=512, return_tensors="pt"
        )
        states = self.model(**inputs).last_hidden_state
        mask = inputs.attention_mask.unsqueeze(-1)
        pooled = (states * mask).sum(1) / mask.sum(1)
        return torch.nn.functional.normalize(pooled, dim=1)


def index_chunks(client, encoder):
    vectors = encoder.encode(["passage: " + chunk["text"] for chunk in CHUNKS])
    if not client.collection_exists(COLLECTION):
        client.create_collection(
            collection_name=COLLECTION,
            vectors_config=models.VectorParams(
                size=vectors.shape[1], distance=models.Distance.COSINE
            ),
        )

    points = []
    for chunk, vector in zip(CHUNKS, vectors, strict=True):
        # Границы интервала в днях. Дата окончания в интервал не входит.
        start = date.fromisoformat(chunk["valid_from"])
        end = date.fromisoformat(chunk["valid_until"]) if chunk["valid_until"] else date.max
        points.append(
            models.PointStruct(
                id=chunk["id"],
                vector=vector.tolist(),
                payload={
                    "text": chunk["text"],
                    "source": chunk["source"],
                    "groups": chunk["groups"],
                    "start_day": start.toordinal(),
                    "end_day": end.toordinal(),
                },
            )
        )
    client.upsert(collection_name=COLLECTION, points=points, wait=True)


def search(client, encoder, question, groups, as_of):
    vector = encoder.encode(["query: " + question])[0]
    day = as_of.toordinal()
    filters = models.Filter(
        must=[
            models.FieldCondition(key="groups", match=models.MatchAny(any=groups)),
            models.FieldCondition(key="start_day", range=models.Range(lte=day)),
            models.FieldCondition(key="end_day", range=models.Range(gt=day)),
        ]
    )
    return client.query_points(
        collection_name=COLLECTION,
        query=vector.tolist(),
        query_filter=filters,
        with_payload=True,
        limit=3,
    ).points


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--local-server",
        action="store_true",
        help="Записать учебные точки 101–104 в regulations_demo на 127.0.0.1:6333",
    )
    args = parser.parse_args()
    if args.local_server:
        client = QdrantClient(url="http://127.0.0.1:6333")
    else:
        client = QdrantClient(":memory:")
    encoder = E5Encoder()
    index_chunks(client, encoder)

    # В приложении группы берутся из проверенной учётной записи сотрудника.
    travel = "В какой срок отчитаться после поездки?"
    hr = "Кто пересматривает кадровый резерв?"
    cases = [
        (travel, ["staff"], date(2026, 11, 28)),
        (travel, ["staff"], date(2026, 12, 1)),
        (hr, ["staff"], date(2026, 12, 1)),
        (hr, ["staff", "hr"], date(2026, 12, 1)),
    ]
    for question, groups, as_of in cases:
        print(f"\n{as_of} | {', '.join(groups)} | {question}")
        for hit in search(client, encoder, question, groups, as_of):
            print(f"  {hit.score:.3f}  {hit.payload['source']} — {hit.payload['text']}")
    client.close()


if __name__ == "__main__":
    main()
