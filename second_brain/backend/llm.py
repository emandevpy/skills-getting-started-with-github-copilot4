"""Warstwa modeli – jeden interfejs dla modeli lokalnych i chmurowych.

Zarówno Ollama / llama.cpp / LM Studio, jak i llmproxy (LiteLLM, OpenRouter,
własny gateway) wystawiają API zgodne z OpenAI, więc wystarczy jeden klient
różniący się `base_url`, kluczem i nazwą modelu.

Tryb `offline` nie wymaga żadnego modelu: odpowiedzi buduje deterministycznie
z przywołanej pamięci, a embeddingi liczy hashowaniem. Dzięki temu aplikacja
(i testy) działają bez pobierania czegokolwiek.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass

import httpx

from .config import Config


class LLMError(RuntimeError):
    """Błąd komunikacji z modelem – trafia do UI jako czytelny komunikat."""


@dataclass
class Recalled:
    """Fragment pamięci przywołany do odpowiedzi."""
    kind: str
    text: str
    score: float
    ref_id: int
    ref_table: str


def hash_embedding(text: str, dim: int) -> list[float]:
    """Deterministyczny embedding zastępczy (bag-of-words + hashing trick).

    Nie zastąpi prawdziwego modelu, ale daje sensowne dopasowanie po wspólnych
    słowach i pozwala uruchomić całą ścieżkę pamięci bez żadnych zależności.
    """
    vector = [0.0] * dim
    tokens = re.findall(r"\w+", text.lower(), flags=re.UNICODE)
    for token in tokens:
        for variant in (token, token[:5]):  # skrót łagodzi polską odmianę
            digest = hashlib.sha1(variant.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "little") % dim
            sign = 1.0 if digest[4] % 2 else -1.0
            vector[idx] += sign
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0:
        return vector
    return [v / norm for v in vector]


class LLMClient:
    def __init__(self, cfg: Config, client: httpx.Client | None = None):
        self.cfg = cfg
        self._client = client

    # ------------------------------------------------------------------ pomoc
    @property
    def offline(self) -> bool:
        return self.cfg.provider == "offline" or not self.cfg.base_url

    def _http(self) -> httpx.Client:
        if self._client is None:
            headers = {"Content-Type": "application/json"}
            if self.cfg.api_key:
                headers["Authorization"] = f"Bearer {self.cfg.api_key}"
            self._client = httpx.Client(
                base_url=self.cfg.base_url.rstrip("/"),
                headers=headers,
                timeout=self.cfg.timeout,
            )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def status(self) -> dict:
        """Sprawdza, czy skonfigurowany endpoint odpowiada (panel Ustawienia)."""
        if self.offline:
            return {"ok": True, "provider": "offline", "detail": "tryb bez modelu"}
        try:
            response = self._http().get("/models")
            response.raise_for_status()
            return {"ok": True, "provider": self.cfg.provider, "detail": f"HTTP {response.status_code}"}
        except Exception as exc:  # noqa: BLE001 – raportujemy dowolny błąd sieci
            return {"ok": False, "provider": self.cfg.provider, "detail": str(exc)}

    # ------------------------------------------------------------------- chat
    def chat(self, messages: list[dict], temperature: float | None = None, json_mode: bool = False) -> str:
        if self.offline:
            return _offline_reply(messages)

        payload = {
            "model": self.cfg.chat_model,
            "messages": messages,
            "temperature": self.cfg.temperature if temperature is None else temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        try:
            response = self._http().post("/chat/completions", json=payload)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            raise LLMError(f"{self.cfg.provider}: HTTP {exc.response.status_code} – {exc.response.text[:300]}") from exc
        except Exception as exc:  # noqa: BLE001
            raise LLMError(f"{self.cfg.provider}: {exc}") from exc

        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Nieoczekiwana odpowiedź modelu: {json.dumps(data)[:300]}") from exc

    # ------------------------------------------------------------- embeddingi
    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if self.offline or self.cfg.embed_model == "hash":
            return [hash_embedding(t, self.cfg.embed_dim) for t in texts]

        try:
            response = self._http().post("/embeddings", json={"model": self.cfg.embed_model, "input": texts})
            response.raise_for_status()
            data = response.json()
            vectors = [item["embedding"] for item in sorted(data["data"], key=lambda d: d.get("index", 0))]
        except Exception as exc:  # noqa: BLE001
            raise LLMError(f"Embeddingi ({self.cfg.embed_model}): {exc}") from exc

        for vector in vectors:
            if len(vector) != self.cfg.embed_dim:
                raise LLMError(
                    f"Model zwrócił wektor o wymiarze {len(vector)}, a baza oczekuje {self.cfg.embed_dim}. "
                    "Ustaw embed_dim w Ustawieniach i uruchom reindeksację."
                )
        return vectors


def _offline_reply(messages: list[dict]) -> str:
    """Zastępcza odpowiedź w trybie bez modelu.

    Odtwarza to, co robi prawdziwy model z kontekstem: cytuje przywołaną pamięć
    i zadaje pytanie, jeśli w prompcie je przygotowano.
    """
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")

    recalled = re.findall(r"^- \[(episodic|semantic|procedural)\] (.+)$", system, flags=re.MULTILINE)
    question = re.search(r"^PYTANIE DO ZADANIA: (.+)$", system, flags=re.MULTILINE)

    lines = [f"(tryb offline) Zapamiętałem: „{user.strip()}”."]
    if recalled:
        lines.append("Z pamięci przypominam sobie:")
        lines += [f"• {text}" for _kind, text in recalled[:5]]
    else:
        lines.append("Na razie nie mam nic zapisanego na ten temat.")
    if question:
        lines.append(question.group(1))
    return "\n".join(lines)
