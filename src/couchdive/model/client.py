"""Client du serveur d'inférence local (llama-server ou vLLM, API compatible OpenAI)."""

from __future__ import annotations

import time

from openai import OpenAI


class ModelClient:
    def __init__(self, base_url: str, name: str, temperature: float = 0.0, max_tokens: int = 256,
                 timeout_s: float = 60.0):
        # Pas de nouvelles tentatives automatiques : un serveur bloqué ne doit pas
        # retenir l'agent plusieurs minutes.
        self.client = OpenAI(base_url=base_url, api_key="local",  # clé ignorée en local
                             timeout=timeout_s, max_retries=0)
        self.name = name
        self.temperature = temperature
        self.max_tokens = max_tokens

    def complete(self, messages: list[dict]) -> tuple[str, float]:
        """Renvoie (texte, latence en secondes)."""
        t0 = time.perf_counter()
        resp = self.client.chat.completions.create(
            model=self.name,
            messages=messages,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )
        return resp.choices[0].message.content or "", time.perf_counter() - t0

    def healthcheck(self) -> bool:
        try:
            self.client.models.list()
            return True
        except Exception:
            return False
