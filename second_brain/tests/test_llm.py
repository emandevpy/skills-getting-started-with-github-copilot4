"""Testy warstwy modeli na atrapie serwera zgodnego z OpenAI (jak LM Studio)."""

from __future__ import annotations

import json

import httpx
import pytest

from backend.config import PROVIDER_PRESETS, Config
from backend.llm import LLMClient, LLMError

CHAT_MODEL = "qwen2.5-7b-instruct"
EMBED_MODEL = "text-embedding-nomic-embed-text-v1.5"
EMBED_DIM = 768


def make_client(cfg: Config, handler) -> LLMClient:
    transport = httpx.MockTransport(handler)
    http = httpx.Client(transport=transport, base_url=cfg.base_url.rstrip("/"))
    return LLMClient(cfg, client=http)


def lm_studio_handler(*, models=(CHAT_MODEL, EMBED_MODEL), reject_json_mode=False, seen=None):
    """Atrapa LM Studio: /models, /chat/completions, /embeddings."""

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)

        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": m} for m in models]})

        if request.url.path.endswith("/chat/completions"):
            payload = json.loads(request.content)
            if reject_json_mode and "response_format" in payload:
                return httpx.Response(400, text="'response_format.type' must be 'json_schema'")
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": f"odpowiedź z {payload['model']}"}}]
            })

        if request.url.path.endswith("/embeddings"):
            payload = json.loads(request.content)
            count = len(payload["input"])
            return httpx.Response(200, json={
                "data": [{"index": i, "embedding": [0.1] * EMBED_DIM} for i in range(count)]
            })

        return httpx.Response(404, text="not found")

    return handler


@pytest.fixture()
def cfg(tmp_path) -> Config:
    preset = PROVIDER_PRESETS["lmstudio"]
    return Config(provider="lmstudio", home=tmp_path, base_url=preset["base_url"],
                  chat_model=CHAT_MODEL, embed_model=EMBED_MODEL, embed_dim=EMBED_DIM)


def test_lmstudio_preset_points_at_port_1234():
    assert PROVIDER_PRESETS["lmstudio"]["base_url"] == "http://127.0.0.1:1234/v1"


def test_status_lists_loaded_models(cfg):
    client = make_client(cfg, lm_studio_handler())
    status = client.status()

    assert status["ok"] is True
    assert status["models"] == [CHAT_MODEL, EMBED_MODEL]


def test_status_explains_refused_connection(cfg):
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused")

    status = make_client(cfg, refuse).status()

    assert status["ok"] is False
    assert "LM Studio" in status["detail"] and "1234" in status["detail"]


def test_empty_chat_model_falls_back_to_first_loaded(cfg):
    client = make_client(cfg.__class__(**{**cfg.__dict__, "chat_model": ""}), lm_studio_handler())

    # model embeddingów nie może zostać wybrany do czatu
    assert client.resolve_chat_model() == CHAT_MODEL


def test_chat_retries_without_response_format(cfg):
    seen: list[httpx.Request] = []
    client = make_client(cfg, lm_studio_handler(reject_json_mode=True, seen=seen))

    reply = client.chat([{"role": "user", "content": "cześć"}], json_mode=True)

    assert CHAT_MODEL in reply
    chat_calls = [r for r in seen if r.url.path.endswith("/chat/completions")]
    assert len(chat_calls) == 2                                     # próba z JSON-em, potem bez
    assert "response_format" not in json.loads(chat_calls[1].content)


def test_probe_embed_dim_reports_real_dimension(cfg):
    wrong_dim = cfg.__class__(**{**cfg.__dict__, "embed_dim": 256})
    client = make_client(wrong_dim, lm_studio_handler())

    assert client.probe_embed_dim() == EMBED_DIM


def test_embed_dimension_mismatch_points_to_the_fix(cfg):
    wrong_dim = cfg.__class__(**{**cfg.__dict__, "embed_dim": 256})
    client = make_client(wrong_dim, lm_studio_handler())

    with pytest.raises(LLMError, match="Wykryj wymiar"):
        client.embed(["cokolwiek"])


def test_missing_embedding_model_is_reported(cfg):
    def no_embed_model(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(404, text="model not found")
        return lm_studio_handler()(request)

    client = make_client(cfg, no_embed_model)

    with pytest.raises(LLMError, match="załadowany"):
        client.embed(["cokolwiek"])
