"""Avisos de WhatsApp por voz, a partir das notificações espelhadas pelo GSConnect.

O GSConnect espelha as notificações do celular como `AddNotification` no
barramento de sessão. Este módulo tem:
- `extrair`: função pura que lê uma linha do `busctl --json=short` e devolve só o
  nome do remetente (o texto da mensagem nunca sai dela);
- `Agrupador`: junta mensagens da mesma conversa, limita os avisos por minuto e
  impõe um silêncio por conversa para grupos movimentados;
- `Monitor`: roda o `busctl monitor` em threads daemon e entrega os avisos falados.
"""

from __future__ import annotations

import json
import queue
import re
import subprocess
import threading
import time
import unicodedata
from collections import deque
from typing import Callable

APP_GSCONNECT = "org.gnome.Shell.Extensions.GSConnect"
MAX_NOME = 40
MATCH = "type='method_call',interface='org.gtk.Notifications',member='AddNotification'"
ARGV = ["busctl", "--user", "monitor", "--json=short", "--match", MATCH]
_RESUMO = re.compile(r"^\d+\s+(mensage|message)", re.IGNORECASE)
_SUFIXO_CONTAGEM = re.compile(r"\s*\(\d+\s+(mensage|message)\w*\)\s*$", re.IGNORECASE)
_PADRAO = {"juntar_s": 20, "max_por_minuto": 3, "silencio_s": 300}


def _texto(dados: dict, chave: str) -> str | None:
    valor = dados.get(chave)
    if not isinstance(valor, dict) or not isinstance(valor.get("data"), str):
        return None
    return valor["data"]


def _limpar(nome: str) -> str:
    nome = re.sub(r"\s+", " ", nome)
    nome = "".join(c for c in nome
                   if c.isprintable() and unicodedata.category(c) not in ("So", "Sk"))
    nome = re.sub(r"\s+", " ", nome).strip()
    nome = _SUFIXO_CONTAGEM.sub("", nome)
    nome = re.sub(r"\s+", " ", nome)
    return nome.strip()[:MAX_NOME].strip()


def extrair(linha: str, pacotes: tuple[str, ...], apps: tuple[str, ...]) -> str | None:
    """Devolve o nome do remetente (ou da conversa) de uma notificação do WhatsApp.

    None para qualquer outra coisa: linha inválida, outro app, resumo.
    """
    try:
        msg = json.loads(linha)
        if msg["member"] != "AddNotification":
            return None
        app_id, nid, dados = msg["payload"]["data"]
        if app_id != APP_GSCONNECT or not isinstance(nid, str) or not isinstance(dados, dict):
            return None
        titulo = _texto(dados, "title")
        corpo = _texto(dados, "body")
    except Exception:
        return None
    if titulo is None or corpo is None:
        return None
    if not (any(f"|{p}|" in nid for p in pacotes) or titulo in apps):
        return None
    if ": " not in corpo:
        return None
    nome = corpo.split(": ", 1)[0]
    if nome.strip() == titulo.strip() or _RESUMO.match(nome.strip()):
        return None
    return _limpar(nome) or None


def frase(nome: str, n: int) -> str:
    if n == 1:
        return f"Mensagem de {nome} no WhatsApp."
    return f"{n} mensagens de {nome} no WhatsApp."


class Agrupador:
    """Junta mensagens da mesma conversa e limita os avisos por minuto.

    A janela de junção conta da primeira mensagem da conversa. Depois que uma conversa
    é entregue em T, as mensagens dela antes de T + `silencio_s` só acumulam; o
    acumulado sai como um aviso no primeiro `prontos` com agora >= T + `silencio_s` e o
    silêncio recomeça. O limite é uma janela deslizante de 60 s sobre os avisos
    entregues; conversa cortada é descartada (não adiada) e conta 1 em `descartados`.
    """

    def __init__(self, juntar_s: float = 20, max_por_minuto: int = 3, silencio_s: float = 300):
        self.juntar_s = juntar_s
        self.max_por_minuto = max_por_minuto
        self.silencio_s = silencio_s
        self.descartados = 0
        self._conversas: dict[str, list] = {}  # nome -> [primeiro_t, n]
        self._ultimo: dict[str, float] = {}    # nome -> instante da última entrega
        self._enviados: deque[float] = deque()

    def adicionar(self, nome: str, agora: float) -> None:
        conversa = self._conversas.get(nome)
        if conversa is None:
            self._conversas[nome] = [agora, 1]
        else:
            conversa[1] += 1

    def _vence(self, nome: str, t0: float) -> float:
        ultimo = self._ultimo.get(nome)
        if ultimo is None:
            return t0 + self.juntar_s
        return max(t0 + self.juntar_s, ultimo + self.silencio_s)

    def prontos(self, agora: float) -> list[str]:
        saida = []
        for nome in [n for n, (t0, _) in self._conversas.items() if agora >= self._vence(n, t0)]:
            _, n = self._conversas.pop(nome)
            while self._enviados and agora - self._enviados[0] >= 60:
                self._enviados.popleft()
            if len(self._enviados) < self.max_por_minuto:
                self._enviados.append(agora)
                self._ultimo[nome] = agora
                saida.append(frase(nome, n))
            else:
                self.descartados += 1
        for nome in [n for n, t in self._ultimo.items()
                     if agora >= t + self.silencio_s and n not in self._conversas]:
            del self._ultimo[nome]
        return saida


def _encerrar(proc) -> None:
    """Termina o processo (kill se não sair em 2 s) e fecha o stdout. Seguro chamar duas vezes."""
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    except Exception:
        pass
    try:
        if proc.stdout is not None:
            proc.stdout.close()
    except Exception:
        pass


class Monitor:
    """Roda `busctl monitor`, extrai remetentes do WhatsApp e entrega avisos falados.

    Duas threads daemon: a leitora (linhas -> `extrair` -> fila; reinicia o busctl
    com espera crescente se cair) e a de entrega (agrupa e chama
    `entregar(texto, "normal")`; confere `prontos()` a cada ~1 s).
    Avisos pendentes (ainda não falados) são descartados em `parar()`.
    Depois de `parar()` o Monitor não reinicia; crie um novo.
    """

    INTERVALO = 1.0

    def __init__(self, cfg: dict, entregar: Callable[[str, str], object], *,
                 abrir=subprocess.Popen, relogio: Callable[[], float] = time.monotonic,
                 espera_reinicio=(1, 2, 5, 15, 60)):
        c = cfg.get("notificacoes", {})
        self._pacotes = self._lista(c, "pacotes", ("com.whatsapp", "com.whatsapp.w4b"))
        self._apps = self._lista(c, "apps", ("WhatsApp", "WhatsApp Business"))
        self._agrupador = Agrupador(
            self._numero(c, "juntar_s", float), self._numero(c, "max_por_minuto", int),
            self._numero(c, "silencio_s", float))
        self._entregar = entregar
        self._abrir = abrir
        self._relogio = relogio
        self._espera = tuple(espera_reinicio) or (1,)
        self._fila: queue.Queue = queue.Queue()
        self._parar = threading.Event()
        self._proc = None
        self._threads: list[threading.Thread] = []

    @staticmethod
    def _numero(c: dict, chave: str, tipo):
        padrao = _PADRAO[chave]
        if chave not in c:
            return padrao
        v = c[chave]
        minimo = 1 if tipo is int else 0
        ok = (isinstance(v, int) if tipo is int else isinstance(v, (int, float))) \
            and not isinstance(v, bool) and v >= minimo
        if not ok:
            print(f"  ⚠ notificações: valor inválido em {chave}, usando o padrão")
            return padrao
        return tipo(v)

    @staticmethod
    def _lista(c: dict, chave: str, padrao: tuple) -> tuple:
        v = c.get(chave, padrao)
        if isinstance(v, str):
            return (v,)
        if isinstance(v, (list, tuple)):
            return tuple(v)
        return padrao

    def iniciar(self) -> None:
        if self._threads:
            return
        try:
            self._threads = [
                threading.Thread(target=self._ler, name="notif-leitora", daemon=True),
                threading.Thread(target=self._entregar_loop, name="notif-entrega", daemon=True),
            ]
            for t in self._threads:
                t.start()
        except Exception as e:
            print(f"  ⚠ notificações: não iniciou ({type(e).__name__})")

    def parar(self) -> None:
        self._parar.set()
        self._fila.put(None)
        proc = self._proc
        if proc is not None:
            _encerrar(proc)
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(timeout=5)

    def _ler(self) -> None:
        falhas = 0
        passo = 0
        try:
            while not self._parar.is_set():
                tipo = "encerrou"
                proc = None
                try:
                    proc = self._abrir(ARGV, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, text=True, errors="replace")
                except FileNotFoundError:
                    print("  ⚠ notificações: busctl ausente, recurso desligado")
                    return
                except Exception as e:
                    tipo = type(e).__name__
                if proc is not None:
                    self._proc = proc
                    try:
                        if self._parar.is_set():
                            break
                        for texto in proc.stdout:
                            if self._parar.is_set():
                                break
                            falhas = passo = 0
                            try:
                                nome = extrair(texto, self._pacotes, self._apps)
                            except Exception:
                                continue  # linha ruim nunca derruba o busctl
                            if nome:
                                print("  🔔 aviso whatsapp")
                                self._fila.put(nome)
                    except Exception as e:
                        tipo = type(e).__name__
                    finally:
                        _encerrar(proc)
                        self._proc = None
                if self._parar.is_set():
                    break
                falhas += 1
                seg = self._espera[min(passo, len(self._espera) - 1)]
                passo += 1
                if falhas <= 3 or falhas % 10 == 0:
                    print(f"  ⚠ notificações: busctl caiu ({tipo}), reinicia em {seg} s")
                self._parar.wait(seg)
        finally:
            self._fila.put(None)

    def _entregar_loop(self) -> None:
        while not self._parar.is_set():
            try:
                try:
                    nome = self._fila.get(timeout=self.INTERVALO)
                except queue.Empty:
                    nome = ""
                if nome is None:  # parar() ou leitora encerrada (busctl ausente)
                    return
                if nome:
                    self._agrupador.adicionar(nome, self._relogio())
                for texto in self._agrupador.prontos(self._relogio()):
                    self._entregar(texto, "normal")
            except Exception as e:
                print(f"  ⚠ notificações: erro na entrega ({type(e).__name__})")
