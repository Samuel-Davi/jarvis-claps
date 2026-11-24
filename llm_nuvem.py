"""LLM na nuvem (Gemini, rota compatível com a OpenAI) na frente do LLM local.

Recebe o mesmo payload que o claps manda ao OpenJarvis (messages, tools, max_tokens) e
devolve a `message` da resposta (content + tool_calls, formato OpenAI). A chave vem de
GEMINI_API_KEY (ambiente ou o `.env` desta pasta, fora do git) e nunca é impressa.

Quando a nuvem não responde, o claps usa o LLM local (qwen pelo OpenJarvis):
- rede, timeout, 503 e outros 5xx: pausa por `pausa_falha_s`;
- 429 (limite por minuto ou por dia): pausa por `pausa_cota_s`;
- 400/401/403/404 (chave, modelo ou parâmetro errado): desliga até reiniciar.
"""

from __future__ import annotations

import http.client
import json
import os
import stat
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from routinely import ler_env

URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"


class SemNuvem(Exception):
    """Este pedido não sai pela nuvem; quem chama usa o LLM local."""


class Gemini:
    def __init__(self, cfg: dict, chave: str,
                 abrir: Callable = urllib.request.urlopen,
                 relogio: Callable[[], float] = time.monotonic):
        self.cfg, self._chave = cfg, chave
        self._abrir, self._relogio = abrir, relogio
        self.modelo = cfg.get("modelo", "gemini-3.5-flash-lite")
        self.timeout = float(cfg.get("timeout_s", 4))
        self._pausado_ate = 0.0
        self.desligado = False

    def disponivel(self) -> bool:
        return not self.desligado and self._relogio() >= self._pausado_ate

    def _pausar(self, segundos: float, motivo: str) -> None:
        self._pausado_ate = self._relogio() + segundos
        print(f"  ⚠ Gemini: {motivo}; LLM local por {segundos / 60:.0f} min")

    def pedir(self, payload: dict) -> dict:
        """`message` da resposta; levanta SemNuvem (e ajusta a pausa) se não der."""
        corpo = {k: v for k, v in payload.items() if k in ("messages", "tools", "max_tokens")}
        corpo |= {"model": self.modelo, "stream": False}
        if self.cfg.get("reasoning_effort"):
            corpo["reasoning_effort"] = self.cfg["reasoning_effort"]
        req = urllib.request.Request(
            URL, data=json.dumps(corpo).encode(), method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self._chave}"})
        try:
            with self._abrir(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))["choices"][0]["message"]
        except urllib.error.HTTPError as e:
            if e.code == 429:
                self._pausar(float(self.cfg.get("pausa_cota_s", 600)), "limite de uso (429)")
            elif e.code in (400, 401, 403, 404):
                self.desligado = True
                print(f"  ⚠ Gemini: HTTP {e.code} (confira GEMINI_API_KEY, modelo e "
                      "reasoning_effort); LLM local até reiniciar")
            else:
                self._pausar(float(self.cfg.get("pausa_falha_s", 60)), f"HTTP {e.code}")
        except (OSError, http.client.HTTPException) as e:  # URLError e timeout são OSError
            self._pausar(float(self.cfg.get("pausa_falha_s", 60)),
                         f"sem resposta ({e.__class__.__name__})")
        except (ValueError, KeyError, IndexError, TypeError):  # JSON inválido ou sem choices
            self._pausar(float(self.cfg.get("pausa_falha_s", 60)), "resposta inesperada")
        raise SemNuvem


def chave(pasta: Path) -> str:
    arquivo = pasta / ".env"
    valor = os.environ.get("GEMINI_API_KEY") or ler_env(arquivo).get("GEMINI_API_KEY", "")
    if valor and arquivo.is_file() and arquivo.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        print("  ⚠ o .env pode ser lido por outros usuários; rode: chmod 600 .env")
    return valor


def cliente(cfg: dict, pasta: Path) -> Gemini | None:
    """Gemini se [llm_nuvem] ativo e houver chave; senão None (fica só o LLM local)."""
    c = cfg.get("llm_nuvem", {})
    if not c.get("ativo", False):
        return None
    k = chave(pasta)
    if not k:
        print("  ⚠ [llm_nuvem] ativo, mas falta GEMINI_API_KEY no .env; usando o LLM local")
        return None
    return Gemini(c, k)
