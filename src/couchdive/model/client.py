"""Client du serveur d'inférence local (llama-server ou vLLM, API compatible OpenAI)."""

from __future__ import annotations

import time

from openai import OpenAI


class ModelClient:
    def __init__(self, base_url: str, name: str, temperature: float = 0.0, max_tokens: int = 256,
                 timeout_s: float = 60.0, structured_output: bool = True):
        # Pas de nouvelles tentatives automatiques : un serveur bloqué ne doit pas
        # retenir l'agent plusieurs minutes.
        self.client = OpenAI(base_url=base_url, api_key="local",  # clé ignorée en local
                             timeout=timeout_s, max_retries=0)
        self.name = name
        self.temperature = temperature
        self.max_tokens = max_tokens
        # Sortie contrainte par schéma JSON (grammaire côté llama-server). Désactivée
        # d'elle-même si le serveur refuse le paramètre.
        self.structured_output = structured_output
        self.last_truncated = False       # dernière réponse coupée par max_tokens

    def complete(self, messages: list[dict], response_format: dict | None = None
                 ) -> tuple[str, float]:
        """Renvoie (texte, latence en secondes). `response_format` : schéma imposé."""
        t0 = time.perf_counter()
        kwargs = {}
        if response_format is not None and self.structured_output:
            kwargs["response_format"] = response_format
        try:
            resp = self.client.chat.completions.create(
                model=self.name, messages=messages, temperature=self.temperature,
                max_tokens=self.max_tokens, **kwargs)
        except Exception as e:
            if not kwargs or not _is_bad_request(e):
                raise
            print(f"[modèle] schéma JSON refusé par le serveur ({e}) : sortie libre.",
                  flush=True)
            self.structured_output = False
            resp = self.client.chat.completions.create(
                model=self.name, messages=messages, temperature=self.temperature,
                max_tokens=self.max_tokens)
        choice = resp.choices[0]
        self.last_truncated = getattr(choice, "finish_reason", None) == "length"
        if self.last_truncated:
            print(f"[modèle] réponse coupée à max_tokens={self.max_tokens}.", flush=True)
        return choice.message.content or "", time.perf_counter() - t0

    def healthcheck(self) -> bool:
        try:
            self.client.models.list()
            return True
        except Exception:
            return False


def _is_bad_request(e: Exception) -> bool:
    """Erreur 400/422 (paramètre refusé) plutôt que serveur injoignable."""
    status = getattr(e, "status_code", None)
    return status in (400, 422, 500) and "timeout" not in str(e).lower()
