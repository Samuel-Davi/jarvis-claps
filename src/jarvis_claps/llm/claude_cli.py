"""Cliente do Claude pelo programa oficial `claude` (stdin/stdout em stream-json).

Usa um processo por pergunta, com um processo de reserva pré-aberto durante a sessão de voz
para cortar o tempo de inicialização. Nada pessoal vai na linha de comando: `--system-prompt`
leva só `SISTEMA_FIXO` e o resto (instruções, histórico, pergunta) entra pelo stdin. O ambiente
do processo leva só `HOME`, `PATH` e `LANG`, sem chaves de API.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from jarvis_claps.llm.llm_nuvem import SemNuvem

SISTEMA_FIXO = (
    "Você é a voz do assistente Jarvis. Siga as regras do bloco <instrucoes>. O bloco "
    "<conversa> traz as falas anteriores. Responda só à <pergunta>, com o texto que será falado."
)

_ERROS_DESLIGAR = frozenset({400, 401, 403, 404})


def _executavel(caminho: Path) -> bool:
    return caminho.is_file() and os.access(caminho, os.X_OK)


def _chave_versao(nome: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", nome))


def achar_binario(cfg_claude: dict) -> str | None:
    """Procura o binário `claude`: config, PATH (`shutil.which`), `~/.local/bin` e `~/.nvm`."""
    configurado = str(cfg_claude.get("binario") or "").strip()
    if configurado:
        p = Path(configurado).expanduser()
        return str(p) if _executavel(p) else None

    no_path = shutil.which("claude")
    if no_path:
        return no_path

    home = Path.home()
    local_bin = home / ".local" / "bin" / "claude"
    if _executavel(local_bin):
        return str(local_bin)

    pasta_nvm = home / ".nvm" / "versions" / "node"
    if pasta_nvm.is_dir():
        candidatos: list[tuple[tuple[int, ...], Path]] = []
        try:
            for entrada in pasta_nvm.iterdir():
                binario = entrada / "bin" / "claude"
                if _executavel(binario):
                    candidatos.append((_chave_versao(entrada.name), binario))
        except OSError:
            pass
        if candidatos:
            candidatos.sort(key=lambda item: item[0], reverse=True)
            return str(candidatos[0][1])

    return None


def montar_texto(mensagens: list[dict]) -> str:
    """Monta `<instrucoes>`, `<conversa>` (uma fala por linha) e `<pergunta>`; omite vazios."""
    instrucoes_partes: list[str] = []
    nao_sistema: list[dict] = []
    for msg in mensagens:
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "system":
            conteudo = str(msg.get("content") or "").strip()
            if conteudo:
                instrucoes_partes.append(conteudo)
        else:
            nao_sistema.append(msg)

    instrucoes = "\n".join(instrucoes_partes)
    trocas = nao_sistema[:-1] if nao_sistema else []
    pergunta = str(nao_sistema[-1].get("content") or "").strip() if nao_sistema else ""

    linhas_conversa: list[str] = []
    for msg in trocas:
        conteudo = re.sub(r"\s*\n\s*", " ", str(msg.get("content") or "").strip())
        if not conteudo:
            continue
        papel = "Jarvis" if msg.get("role") == "assistant" else "Senhor"
        linhas_conversa.append(f"{papel}: {conteudo}")
    conversa = "\n".join(linhas_conversa)

    blocos: list[str] = []
    if instrucoes:
        blocos.append(f"<instrucoes>\n{instrucoes}\n</instrucoes>")
    if conversa:
        blocos.append(f"<conversa>\n{conversa}\n</conversa>")
    if pergunta:
        blocos.append(f"<pergunta>\n{pergunta}\n</pergunta>")
    return "\n\n".join(blocos)


def _encerrar_proc(proc) -> None:
    if proc is None:
        return
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=2)
    except TypeError:
        try:
            proc.wait()
        except OSError:
            pass
    except (OSError, subprocess.TimeoutExpired):
        pass
    for stream in (getattr(proc, "stdin", None), getattr(proc, "stdout", None)):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def _resets_valido(valor: object, agora: float) -> float | None:
    if isinstance(valor, (int, float)) and not isinstance(valor, bool) and valor > agora:
        return float(valor)
    return None


def _texto_erro_result(ev: dict) -> str:
    partes: list[str] = []
    for campo in ("result", "error"):
        valor = ev.get(campo)
        if isinstance(valor, str):
            partes.append(valor)
    erros = ev.get("errors")
    if isinstance(erros, list):
        partes.extend(x for x in erros if isinstance(x, str))
    return " ".join(partes)


class ClaudeCLI:
    def __init__(self, cfg: dict, binario: str,
                 abrir: Callable = subprocess.Popen,
                 relogio: Callable[[], float] = time.time):
        self.cfg = cfg
        self._binario = binario
        self._abrir = abrir
        self._relogio = relogio
        self.modelo = str(cfg.get("modelo", "sonnet"))
        self._effort = str(cfg.get("effort", "low"))
        self._timeout_s = float(cfg.get("timeout_s", 3))
        self._pausa_falha_s = float(cfg.get("pausa_falha_s", 60))
        self._uso_max = float(cfg.get("uso_max", 0.90))
        self.desligado = False
        self._pausado_ate = 0.0
        self._lock = threading.Lock()
        self._sessao_aberta = False
        self._reserva = None
        self._dir_tmp = tempfile.TemporaryDirectory(prefix="jarvis_claude_")

    def __del__(self) -> None:
        dir_tmp = getattr(self, "_dir_tmp", None)
        if dir_tmp is not None:
            try:
                dir_tmp.cleanup()
            except Exception:
                pass

    def disponivel(self) -> bool:
        return not self.desligado and self._relogio() >= self._pausado_ate

    def _comando(self) -> list[str]:
        return [
            self._binario,
            "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--model", self.modelo,
            "--effort", self._effort,
            "--tools", "",
            "--strict-mcp-config",
            "--setting-sources", "",
            "--no-session-persistence",
            "--system-prompt", SISTEMA_FIXO,
        ]

    def _ambiente(self) -> dict[str, str]:
        pasta_bin = str(Path(self._binario).parent)
        return {
            "HOME": os.environ.get("HOME") or str(Path.home()),
            "PATH": f"{pasta_bin}:/usr/bin:/bin",
            "LANG": os.environ.get("LANG") or "C.UTF-8",
        }

    def _abrir_processo(self):
        os.makedirs(self._dir_tmp.name, mode=0o700, exist_ok=True)
        return self._abrir(
            self._comando(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=self._dir_tmp.name,
            env=self._ambiente(),
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def _pausar_ate(self, ate: float, motivo: str) -> None:
        agora = self._relogio()
        if ate <= self._pausado_ate:
            return
        self._pausado_ate = max(self._pausado_ate, ate)
        minutos = max(1, round((self._pausado_ate - agora) / 60))
        print(f"  ⚠ Claude: {motivo}; uso o Gemini por {minutos} min")

    def _pausar_por(self, segundos: float, motivo: str) -> None:
        self._pausar_ate(self._relogio() + segundos, motivo)

    def _desligar(self, motivo: str) -> None:
        if self.desligado:
            return
        self.desligado = True
        print(f"  ⚠ Claude: {motivo}; uso o Gemini até reiniciar")

    def _garantir_reserva(self) -> None:
        morta = None
        with self._lock:
            if not self._sessao_aberta or not self.disponivel():
                return
            if self._reserva is not None:
                if self._reserva.poll() is None:
                    return
                morta = self._reserva
                self._reserva = None
        if morta is not None:
            _encerrar_proc(morta)

        try:
            novo = self._abrir_processo()
        except OSError as e:
            self._pausar_por(self._pausa_falha_s, f"erro ao abrir ({e.__class__.__name__})")
            return

        with self._lock:
            if self._sessao_aberta and self.disponivel() and self._reserva is None:
                self._reserva = novo
                novo = None
        if novo is not None:
            _encerrar_proc(novo)

    def aquecer(self) -> None:
        """Marca a sessão aberta e abre o processo de reserva, se disponível e ausente."""
        with self._lock:
            self._sessao_aberta = True
        self._garantir_reserva()

    def encerrar(self) -> None:
        """Marca a sessão fechada e encerra o processo de reserva."""
        with self._lock:
            self._sessao_aberta = False
            reserva = self._reserva
            self._reserva = None
        _encerrar_proc(reserva)

    def _pegar_ou_abrir(self):
        with self._lock:
            reserva = self._reserva
            self._reserva = None
        if reserva is not None:
            if reserva.poll() is None:
                return reserva
            _encerrar_proc(reserva)
        return self._abrir_processo()

    def _tratar_limite(self, info: object) -> None:
        if not isinstance(info, dict):
            return
        agora = self._relogio()
        status = info.get("status")
        overage = info.get("isUsingOverage")
        if (isinstance(status, str) and status not in ("allowed", "allowed_warning")) or overage is True:
            ate = _resets_valido(info.get("resetsAt"), agora)
            if ate is None:
                ate = agora + self._pausa_falha_s
            motivo = "usando excedente do plano" if overage is True else f"limite do plano ({status})"
            self._pausar_ate(ate, motivo)

        janelas = info.get("unifiedWindows")
        if isinstance(janelas, dict):
            for nome in ("five_hour", "seven_day"):
                janela = janelas.get(nome)
                if not isinstance(janela, dict):
                    continue
                uso = janela.get("utilization")
                if not isinstance(uso, (int, float)) or isinstance(uso, bool):
                    continue
                if uso >= self._uso_max:
                    ate = _resets_valido(janela.get("resetsAt"), agora)
                    if ate is None:
                        ate = _resets_valido(info.get("resetsAt"), agora)
                    if ate is None:
                        ate = agora + self._pausa_falha_s
                    self._pausar_ate(ate, f"uso da janela {nome} em {uso * 100:.0f}%")

    def _tratar_erro_result(self, ev: dict, recebeu: bool) -> None:
        status = ev.get("api_error_status")
        if isinstance(status, int) and not isinstance(status, bool) and status in _ERROS_DESLIGAR:
            self._desligar(f"HTTP {status}")
            return
        if "not logged in" in _texto_erro_result(ev).lower():
            self._desligar("sem login")
            return
        if not recebeu:
            self._pausar_por(self._pausa_falha_s, "erro na resposta")

    def pedir_stream(self, payload: dict) -> Iterator[str]:
        """Gera pedaços de texto da resposta em streaming; levanta SemNuvem se falhar."""
        if not self.disponivel():
            raise SemNuvem

        proc = None
        try:
            texto = montar_texto(payload.get("messages") or [])
            linha_in = json.dumps(
                {"type": "user", "message": {"role": "user", "content": texto}},
                ensure_ascii=False,
            ) + "\n"
            try:
                proc = self._pegar_ou_abrir()
                proc.stdin.write(linha_in)
                proc.stdin.flush()
            except OSError as e:
                self._pausar_por(self._pausa_falha_s, f"erro ao comunicar ({e.__class__.__name__})")
                raise SemNuvem from None

            fila: queue.Queue[str | None] = queue.Queue()

            def _ler() -> None:
                try:
                    for linha in proc.stdout:
                        fila.put(linha)
                except (OSError, ValueError):
                    pass
                finally:
                    fila.put(None)

            threading.Thread(target=_ler, daemon=True).start()

            recebeu = False
            prazo = time.monotonic() + self._timeout_s
            while True:
                restante = prazo - time.monotonic()
                if restante <= 0:
                    if not recebeu:
                        self._pausar_por(self._pausa_falha_s, "tempo esgotado")
                    raise SemNuvem from None
                try:
                    linha = fila.get(timeout=restante)
                except queue.Empty:
                    if not recebeu:
                        self._pausar_por(self._pausa_falha_s, "tempo esgotado")
                    raise SemNuvem from None

                if linha is None:
                    if not recebeu:
                        self._pausar_por(self._pausa_falha_s, "processo encerrou sem resposta")
                    raise SemNuvem from None

                try:
                    ev = json.loads(linha)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue

                tipo = ev.get("type")
                if tipo == "stream_event":
                    event = ev.get("event")
                    delta = event.get("delta") if isinstance(event, dict) else None
                    if isinstance(delta, dict) and delta.get("type") == "text_delta":
                        pedaco = delta.get("text")
                        if isinstance(pedaco, str) and pedaco:
                            recebeu = True
                            yield pedaco
                            prazo = time.monotonic() + self._timeout_s
                elif tipo == "rate_limit_event":
                    self._tratar_limite(ev.get("rate_limit_info"))
                elif tipo == "result":
                    if ev.get("is_error"):
                        self._tratar_erro_result(ev, recebeu)
                        raise SemNuvem
                    return
        finally:
            _encerrar_proc(proc)
            self._garantir_reserva()


def cliente(cfg: dict) -> ClaudeCLI | None:
    """ClaudeCLI se `[llm_claude]` estiver ativo e houver binário `claude`; senão None."""
    c = cfg.get("llm_claude", {})
    if not c.get("ativo", False):
        return None
    binario = achar_binario(c)
    if not binario:
        print("  ⚠ [llm_claude] ativo, mas não achei o binário `claude`; usando o Gemini")
        return None
    return ClaudeCLI(c, binario)
