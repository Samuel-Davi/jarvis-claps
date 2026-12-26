"""LLM na nuvem (Gemini, rota compatível com a OpenAI) com controle de cota/saldo e roteamento.

Recebe o mesmo payload que o claps manda ao OpenJarvis (messages, tools, max_tokens) e
devolve a `message` da resposta (content + tool_calls, formato OpenAI). A chave vem de
GEMINI_API_KEY (ambiente ou o `.env` desta pasta, fora do git) e nunca é impressa.

Controle de saldo/cota e queda para o LLM local (qwen pelo OpenJarvis):
- Limite local de cota: `max_por_minuto` (janela de 60 s) e `max_por_dia` (persistido em
  `cota_nuvem.json`, fora do git, zera a cada dia). Sem cota, vai direto ao local.
- Estratégia (`estrategia`):
  - "nuvem_primeiro" (padrão): usa a nuvem sempre que houver cota/saldo.
  - "economico": reserva a nuvem para turnos com motivo `rag` ou `agenda` (passados pelo claps)
    ou com a pergunta longa.
  - "so_local": nunca chama a nuvem.
- Erros HTTP:
  - 402 (sem saldo/crédito): pausa por `pausa_saldo_s` (padrão 6 h) (não é o caso do Gemini, mas vale para outros provedores);
  - 429: pausa até o reset diário (cota do dia), pelo `retryDelay` (cota por minuto) ou por `pausa_cota_s`;
  - rede, timeout, 503 e outros 5xx: pausa por `pausa_falha_s` (padrão 60 s);
  - 400/401/403/404 (chave/modelo/parâmetro errado): desliga até reiniciar.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import stat
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from jarvis_claps.integracoes.routinely import ler_env

URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"

# Motivos (vindos do claps) que justificam a nuvem no modo "economico": RAG de notas e
# continuação de agenda, onde o qwen 4B fez 3/6 no eval agenda_memoria.
MOTIVOS_NUVEM = frozenset({"rag", "agenda"})

FUSO_COTA = ZoneInfo("America/Los_Angeles")  # a cota grátis do Gemini zera à meia-noite do Pacífico
_RE_RETRY = re.compile(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"')


def hoje_pacifico() -> date:
    return datetime.now(FUSO_COTA).date()


def segundos_ate_reset(agora: datetime | None = None) -> float:
    """Segundos até a meia-noite do Pacífico (+1 min de folga)."""
    agora = agora or datetime.now(FUSO_COTA)
    amanha = (agora.astimezone(FUSO_COTA) + timedelta(days=1)).date()
    meia_noite = datetime(amanha.year, amanha.month, amanha.day, tzinfo=FUSO_COTA)
    # em UTC: subtrair dois datetimes com o mesmo tzinfo ignora a virada do horário de verão
    utc = timezone.utc
    return max(60.0, (meia_noite.astimezone(utc) - agora.astimezone(utc)).total_seconds() + 60)


def pausa_429(corpo: str, padrao: float, agora: datetime | None = None) -> tuple[float, str]:
    """(segundos de pausa, motivo) para um 429, lendo o corpo da resposta do Google."""
    if "PerDay" in corpo:  # quotaId "...PerDayPerProjectPerModel..."
        return segundos_ate_reset(agora), "cota diária esgotada (429)"
    m = _RE_RETRY.search(corpo)
    if m:
        return min(padrao, float(m.group(1)) + 1), "limite por minuto (429)"
    return padrao, "limite de uso (429)"


class SemNuvem(Exception):
    """Este pedido não sai pela nuvem; quem chama usa o LLM local."""


class ControladorCota:
    """Controla cota por minuto (RAM) e por dia (JSON atômico, zera ao virar o dia)."""

    def __init__(self, max_por_minuto: int = 15, max_por_dia: int = 500,
                 arquivo: Path | None = None,
                 relogio: Callable[[], float] = time.monotonic,
                 hoje: Callable[[], date] = hoje_pacifico):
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
            if isinstance(dados, dict) and dados.get("dia") == self._dia:
                self._usados_dia = max(self._usados_dia, int(dados.get("usados", 0)))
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
            self._usados_dia = 0  # sem salvar: apagaria o que o outro processo já gastou hoje
        # Relê o arquivo: serviço e eval usam o mesmo cota_nuvem.json, e a decisão de ir à
        # nuvem (tem_cota) precisa ver o que o outro processo gastou. Sem trava entre
        # processos: dois registros no mesmo instante podem contar como um.
        self._carregar()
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
            self._atualizar_travado()  # relê o arquivo antes de somar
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
                 relogio: Callable[[], float] = time.time,
                 arquivo_cota: Path | None = None,
                 hoje: Callable[[], date] = hoje_pacifico):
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
        self._pausa_transitoria = False  # pausa por falha (timeout, 5xx), não por cota/saldo
        self._ultima_retentativa = float("-inf")
        self.desligado = False

    def disponivel(self) -> bool:
        return (not self.desligado
                and self._relogio() >= self._pausado_ate
                and self.cota.tem_cota())

    def deve_usar(self, mensagens: list[dict], ferramentas: list[dict] | None = None,
                  motivos: frozenset[str] = frozenset()) -> bool:
        """Decide se este turno vai à nuvem conforme `estrategia`, cota/saldo e `motivos`."""
        if self.estrategia == "so_local" or not self.disponivel():
            return False
        if self.estrategia != "economico":
            return True
        if set(motivos) & MOTIVOS_NUVEM:
            return True
        ultima = (mensagens[-1].get("content") or "") if mensagens else ""
        return len(ultima) >= self.limiar_chars  # pergunta longa

    def pode_retentar(self) -> bool:
        """Se o LLM local também falhou: vale tentar a nuvem de novo agora? Só durante uma
        pausa por falha passageira (timeout, 5xx), com cota e no máximo uma vez a cada
        `intervalo_retentar_s` (padrão 10 s). Pausas por cota (429), saldo (402) ou chave
        inválida são respeitadas: nunca estouram limite."""
        if self.desligado or self.estrategia == "so_local" or not self.cota.tem_cota():
            return False
        agora = self._relogio()
        if agora < self._pausado_ate and not self._pausa_transitoria:
            return False
        if agora - self._ultima_retentativa < float(self.cfg.get("intervalo_retentar_s", 10)):
            return False
        self._ultima_retentativa = agora
        return True

    def _pausar(self, segundos: float, motivo: str, transitoria: bool = False) -> None:
        self._pausado_ate = self._relogio() + segundos
        self._pausa_transitoria = transitoria
        print(f"  ⚠ Gemini: {motivo}; LLM local por {segundos / 60:.0f} min")

    def _requisicao(self, payload: dict, stream: bool = False) -> urllib.request.Request:
        campos = ("messages", "max_tokens") if stream else ("messages", "tools", "max_tokens")
        corpo = {k: v for k, v in payload.items() if k in campos}
        corpo |= {"model": self.modelo, "stream": stream}
        if self.cfg.get("reasoning_effort"):
            corpo["reasoning_effort"] = self.cfg["reasoning_effort"]
        return urllib.request.Request(
            URL, data=json.dumps(corpo).encode(), method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self._chave}"})

    def _tratar_erro(self, e: Exception) -> None:
        if isinstance(e, urllib.error.HTTPError):
            if e.code == 402:
                self._pausar(float(self.cfg.get("pausa_saldo_s", 21600)), "sem saldo/crédito (402)")
            elif e.code == 429:
                try:
                    corpo = e.read().decode("utf-8", "replace")[:4000]
                except Exception:
                    corpo = ""
                segundos, motivo = pausa_429(corpo, float(self.cfg.get("pausa_cota_s", 600)))
                self._pausar(segundos, motivo)
            elif e.code in (400, 401, 403, 404):
                self.desligado = True
                print(f"  ⚠ Gemini: HTTP {e.code} (confira GEMINI_API_KEY, modelo e "
                      "reasoning_effort); LLM local até reiniciar")
            else:
                self._pausar(float(self.cfg.get("pausa_falha_s", 60)), f"HTTP {e.code}",
                             transitoria=True)
        elif isinstance(e, (OSError, http.client.HTTPException)):  # URLError e timeout são OSError
            self._pausar(float(self.cfg.get("pausa_falha_s", 60)),
                         f"sem resposta ({e.__class__.__name__})", transitoria=True)
        else:  # JSON inválido ou sem choices
            self._pausar(float(self.cfg.get("pausa_falha_s", 60)), "resposta inesperada",
                         transitoria=True)

    def pedir(self, payload: dict) -> dict:
        """`message` da resposta; levanta SemNuvem (e ajusta a pausa) se não der."""
        if not self.cota.tem_cota():
            raise SemNuvem
        req = self._requisicao(payload, stream=False)
        try:
            with self._abrir(req, timeout=self.timeout) as r:
                msg = json.loads(r.read().decode("utf-8"))["choices"][0]["message"]
                self.cota.registrar()
                return msg
        except (urllib.error.HTTPError, OSError, http.client.HTTPException,
                ValueError, KeyError, IndexError, TypeError) as e:
            self._tratar_erro(e)
        raise SemNuvem

    def pedir_stream(self, payload: dict) -> Iterator[str]:
        """Gera pedaços de texto da resposta em streaming (SSE); não aceita `tools`."""
        if payload.get("tools"):
            raise ValueError("pedir_stream não aceita tools")
        if not self.cota.tem_cota():
            raise SemNuvem
        req = self._requisicao(payload, stream=True)
        return self._ler_stream(req)

    def _ler_stream(self, req: urllib.request.Request) -> Iterator[str]:
        recebeu = False
        try:
            with self._abrir(req, timeout=self.timeout) as r:
                for linha_bytes in r:
                    linha = linha_bytes.decode("utf-8", "replace").strip()
                    if not linha.startswith("data:"):
                        continue
                    dado = linha[5:].strip()
                    if dado == "[DONE]":
                        break
                    try:
                        evento = json.loads(dado)
                        pedaco = evento["choices"][0]["delta"].get("content")
                    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                        continue
                    if not isinstance(pedaco, str) or not pedaco:
                        continue
                    if not recebeu:
                        recebeu = True
                        self.cota.registrar()
                    yield pedaco
        except (urllib.error.HTTPError, OSError, http.client.HTTPException) as e:
            if not recebeu:
                self._tratar_erro(e)
            raise SemNuvem from None


def chave(pasta: Path) -> str:
    arquivo = pasta / ".env"
    valor = os.environ.get("GEMINI_API_KEY") or ler_env(arquivo).get("GEMINI_API_KEY", "")
    if valor and arquivo.is_file() and arquivo.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        print("  ⚠ o .env pode ser lido por outros usuários; rode: chmod 600 .env")
    return valor


def arquivo_cota(c: dict, pasta: Path) -> Path | None:
    """Arquivo da contagem diária de [llm_nuvem] (o mesmo para o serviço e os evals)."""
    arq = c.get("arquivo_cota", "cota_nuvem.json")
    if not arq:
        return None
    return Path(arq) if Path(arq).is_absolute() else pasta / arq


def cliente(cfg: dict, pasta: Path) -> Gemini | None:
    """Gemini se [llm_nuvem] ativo e houver chave; senão None (fica só o LLM local)."""
    c = cfg.get("llm_nuvem", {})
    if not c.get("ativo", False) or c.get("estrategia") == "so_local":
        return None
    k = chave(pasta)
    if not k:
        print("  ⚠ [llm_nuvem] ativo, mas falta GEMINI_API_KEY no .env; usando o LLM local")
        return None
    return Gemini(c, k, arquivo_cota=arquivo_cota(c, pasta))
