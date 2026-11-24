"""LLM na nuvem (Gemini, rota compatível com a OpenAI) com controle de cota/saldo e roteamento.

Recebe o mesmo payload que o claps manda ao OpenJarvis (messages, tools, max_tokens) e
devolve a `message` da resposta (content + tool_calls, formato OpenAI). A chave vem de
GEMINI_API_KEY (ambiente ou o `.env` desta pasta, fora do git) e nunca é impressa.

Controle de saldo/cota e queda para o LLM local (qwen pelo OpenJarvis):
- Limite local de cota: `max_por_minuto` (janela de 60 s) e `max_por_dia` (persistido em
  `cota_nuvem.json`, fora do git, zera a cada dia). Sem cota, vai direto ao local.
- Estratégia (`estrategia`):
  - "nuvem_primeiro" (padrão): usa a nuvem sempre que houver cota/saldo.
  - "economico": usa o qwen local em turnos simples e reserva a nuvem para turnos longos,
    com RAG de notas ou histórico de agenda (onde o 4B teve 3/6 no eval).
  - "so_local": nunca chama a nuvem.
- Erros HTTP:
  - 402 (sem saldo/crédito): pausa por `pausa_saldo_s` (padrão 6 h);
  - 429 (limite de uso): pausa por `pausa_cota_s` (padrão 10 min);
  - rede, timeout, 503 e outros 5xx: pausa por `pausa_falha_s` (padrão 60 s);
  - 400/401/403/404 (chave/modelo/parâmetro errado): desliga até reiniciar.
"""

from __future__ import annotations

import http.client
import json
import os
import stat
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from datetime import date
from pathlib import Path

from routinely import ler_env

URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"


class SemNuvem(Exception):
    """Este pedido não sai pela nuvem; quem chama usa o LLM local."""


class ControladorCota:
    """Controla cota por minuto (RAM) e por dia (JSON atômico, zera ao virar o dia)."""

    def __init__(self, max_por_minuto: int = 15, max_por_dia: int = 500,
                 arquivo: Path | None = None,
                 relogio: Callable[[], float] = time.monotonic,
                 hoje: Callable[[], date] = date.today):
        self.max_por_minuto = max(0, int(max_por_minuto))
        self.max_por_dia = max(0, int(max_por_dia))
        self.arquivo = Path(arquivo) if arquivo is not None else None
        self._relogio = relogio
        self._hoje = hoje
        self._lock = threading.Lock()
        self._recentes: deque[float] = deque()
        self._dia = self._hoje().isoformat()
        self._usados_dia = 0
        self._carregar()

    def _carregar(self) -> None:
        if self.arquivo is None or not self.arquivo.is_file():
            return
        try:
            dados = json.loads(self.arquivo.read_text(encoding="utf-8"))
            if dados.get("dia") == self._dia:
                self._usados_dia = max(0, int(dados.get("usados", 0)))
        except (OSError, ValueError, TypeError):
            pass

    def _salvar_travado(self) -> None:
        if self.arquivo is None:
            return
        try:
            self.arquivo.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".cota_", suffix=".tmp", dir=self.arquivo.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"dia": self._dia, "usados": self._usados_dia}, f)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.arquivo)
        except OSError:
            pass

    def _atualizar_travado(self) -> None:
        hoje_str = self._hoje().isoformat()
        if hoje_str != self._dia:
            self._dia = hoje_str
            self._usados_dia = 0
            self._salvar_travado()
        agora = self._relogio()
        while self._recentes and agora - self._recentes[0] >= 60.0:
            self._recentes.popleft()

    def tem_cota(self) -> bool:
        with self._lock:
            self._atualizar_travado()
            if self.max_por_dia and self._usados_dia >= self.max_por_dia:
                return False
            if self.max_por_minuto and len(self._recentes) >= self.max_por_minuto:
                return False
            return True

    def registrar(self) -> None:
        with self._lock:
            self._atualizar_travado()
            self._recentes.append(self._relogio())
            self._usados_dia += 1
            self._salvar_travado()

    def resumo(self) -> dict:
        with self._lock:
            self._atualizar_travado()
            return {
                "dia": self._dia,
                "usados_dia": self._usados_dia,
                "max_dia": self.max_por_dia,
                "usados_minuto": len(self._recentes),
                "max_minuto": self.max_por_minuto,
            }


class Gemini:
    def __init__(self, cfg: dict, chave: str,
                 abrir: Callable = urllib.request.urlopen,
                 relogio: Callable[[], float] = time.monotonic,
                 arquivo_cota: Path | None = None,
                 hoje: Callable[[], date] = date.today):
        self.cfg, self._chave = cfg, chave
        self._abrir, self._relogio = abrir, relogio
        self.modelo = cfg.get("modelo", "gemini-3.5-flash-lite")
        self.timeout = float(cfg.get("timeout_s", 4))
        self.estrategia = str(cfg.get("estrategia", "nuvem_primeiro"))
        self.limiar_chars = int(cfg.get("limiar_chars", 140))
        self.cota = ControladorCota(
            max_por_minuto=int(cfg.get("max_por_minuto", 15)),
            max_por_dia=int(cfg.get("max_por_dia", 500)),
            arquivo=arquivo_cota,
            relogio=relogio,
            hoje=hoje,
        )
        self._pausado_ate = 0.0
        self.desligado = False

    def disponivel(self) -> bool:
        return (not self.desligado
                and self._relogio() >= self._pausado_ate
                and self.cota.tem_cota())

    def deve_usar(self, mensagens: list[dict], ferramentas: list[dict] | None = None) -> bool:
        """Decide se este turno deve ir para a nuvem conforme `estrategia` e cota/saldo."""
        if self.estrategia == "so_local" or not self.disponivel():
            return False
        if self.estrategia != "economico":
            return True
        # Modo econômico: reserva a nuvem para turnos onde o 4B sofre mais.
        sys_txt = " ".join(m.get("content", "") for m in mensagens if m.get("role") == "system")
        if "Trechos encontrados nas notas" in sys_txt:
            return True  # RAG FTS5
        if any("Agenda completa de " in (m.get("content") or "") for m in mensagens):
            return True  # continuação de agenda (qwen 4B fez 3/6 no eval)
        trocas = sum(1 for m in mensagens if m.get("role") == "assistant")
        if trocas >= 3:
            return True  # conversa longa
        ultima = mensagens[-1].get("content", "") if mensagens else ""
        if len(ultima) >= self.limiar_chars:
            return True
        return False

    def _pausar(self, segundos: float, motivo: str) -> None:
        self._pausado_ate = self._relogio() + segundos
        print(f"  ⚠ Gemini: {motivo}; LLM local por {segundos / 60:.0f} min")

    def pedir(self, payload: dict) -> dict:
        """`message` da resposta; levanta SemNuvem (e ajusta a pausa) se não der."""
        if not self.cota.tem_cota():
            raise SemNuvem
        corpo = {k: v for k, v in payload.items() if k in ("messages", "tools", "max_tokens")}
        corpo |= {"model": self.modelo, "stream": False}
        if self.cfg.get("reasoning_effort"):
            corpo["reasoning_effort"] = self.cfg["reasoning_effort"]
        req = urllib.request.Request(
            URL, data=json.dumps(corpo).encode(), method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self._chave}"})
        try:
            with self._abrir(req, timeout=self.timeout) as r:
                msg = json.loads(r.read().decode("utf-8"))["choices"][0]["message"]
                self.cota.registrar()
                return msg
        except urllib.error.HTTPError as e:
            if e.code == 402:
                self._pausar(float(self.cfg.get("pausa_saldo_s", 21600)), "sem saldo/crédito (402)")
            elif e.code == 429:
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
    if not c.get("ativo", False) or c.get("estrategia") == "so_local":
        return None
    k = chave(pasta)
    if not k:
        print("  ⚠ [llm_nuvem] ativo, mas falta GEMINI_API_KEY no .env; usando o LLM local")
        return None
    arq = c.get("arquivo_cota", "cota_nuvem.json")
    caminho_cota = (Path(arq) if Path(arq).is_absolute() else pasta / arq) if arq else None
    return Gemini(c, k, arquivo_cota=caminho_cota)
