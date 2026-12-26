#!/usr/bin/env python3
"""Servidor MCP (stdio) + servidor local de avisos por voz para o Jarvis.

Permite que o Claude Code (ou outro agente MCP, ou um hook de terminal) avise o usuário
por voz sem instalar nenhuma dependência externa (JSON-RPC 2.0 puro sobre stdio).

Entrega em 2 camadas:
  1. Se o `jarvis-claps` estiver rodando com `[mcp_voz] ativo = true`, envia o texto para
     `http://127.0.0.1:<porta>/falar`. Se houver uma sessão de voz em andamento, o aviso
     entra na fila e só é falado quando a sessão terminar (nunca fala por cima).
  2. Se o `jarvis-claps` estiver parado, fala direto pelo Piper local (carregado sob demanda).

Uso:
    .venv/bin/python -I mcp_voz.py                       # servidor MCP (stdio)
    .venv/bin/python -I mcp_voz.py --falar "Build ok."   # aviso direto (útil em hooks)
    .venv/bin/python -I mcp_voz.py --status              # checa o servidor local do Jarvis

Registro no Claude Code:
    claude mcp add --transport stdio jarvis-voz -- \\
      <caminho-do-repo>/.venv/bin/python -I \\
      <caminho-do-repo>/mcp_voz.py
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import queue
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from jarvis_claps.caminhos import RAIZ

HOST = "127.0.0.1"  # fixo de propósito: nunca aceitar nem enviar para outra máquina
PORTA_PADRAO = 8766  # 8765 é usada pela tela.py
MAX_TEXTO = 300
MAX_FILA = 10
PROTOCOLO_MCP = "2024-11-05"
MAX_CORPO = 4096
DECISOES = ("allow", "deny", "ask")
TIMEOUT_PERMISSAO_PADRAO = 20.0
# O servidor nunca segura um hook mais que isto, qualquer que seja a config; o cliente espera
# 25 s e o hook (settings.json / hooks.json) precisa de timeout >= 30 s.
TIMEOUT_MAX_SERVIDOR = 20.0
TIMEOUT_LEITURA = 5  # s para o cliente mandar cabeçalhos e corpo (Handler.timeout)
# Só o que permissoes.py usa para decidir/resumir; o resto (conteúdo de arquivo etc.) fica fora.
CHAVES_ENTRADA = ("command", "CommandLine", "description", "file_path", "notebook_path",
                  "TargetFile", "path", "AbsolutePath", "url")
MAX_VALOR_ENTRADA = 512
MARCA_CORTE = "…"  # não-ASCII: permissoes.aprovavel_por_voz reprova o valor cortado
MAX_PENDENTES_TELA = 10  # C6: pedidos que caíram na tela, só em memória
MOTIVOS_TELA = ("voz", "timeout", "ocupado")  # ask por esses motivos = ficou na tela

_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# Uma voz por vez: o worker de avisos e a sessão do claps só chamam voz.falar com ela.
TRAVA_FALA = threading.Lock()


# ---------------------------------------------------------------------------
# Servidor HTTP local (roda dentro do jarvis-claps, apenas em 127.0.0.1)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PedidoPermissao:
    """Visão imutável do pedido pendente, entregue ao consumidor (claps).
    `frase` é para falar; nunca logar `frase`. A decisão fica só no servidor."""
    id: str
    origem: str
    categoria: str
    frase: str
    aprovavel: bool
    criado: float


def _entrada_reprovada(entrada: dict) -> bool:
    """Chave conhecida com valor não-str (o agente pode usar o valor que permissoes ignora)
    ou sandbox desligado: por voz, só negar."""
    return (any(k in entrada and not isinstance(entrada[k], str) for k in CHAVES_ENTRADA)
            or bool(entrada.get("dangerouslyDisableSandbox")))


@dataclass(eq=False)
class _Pedido:
    """Estado interno do pedido (com a decisão). Nunca sai do servidor."""
    origem: str
    ferramenta: str
    entrada: dict
    cwd: str | None
    aprovavel: bool
    frase: str
    categoria: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    criado: float = field(default_factory=time.monotonic)
    decisao: str | None = None
    motivo: str | None = None
    _evento: threading.Event = field(default_factory=threading.Event, repr=False)

    @classmethod
    def criar(cls, origem: str, ferramenta: str, entrada: dict,
              cwd: str | None = None) -> "_Pedido":
        from jarvis_claps.integracoes import permissoes  # tardio: os hooks importam este módulo só pelo cliente
        rotulo = permissoes.rotulo_agente(origem)
        if _entrada_reprovada(entrada):
            aprovavel = False
            frase = permissoes.resumo_falado(rotulo, ferramenta, {}, cwd=cwd)
        else:
            aprovavel = permissoes.aprovavel_por_voz(ferramenta, entrada, cwd)
            frase = permissoes.resumo_falado(rotulo, ferramenta, entrada, cwd=cwd)
        return cls(origem=origem, ferramenta=ferramenta, entrada=entrada, cwd=cwd,
                   aprovavel=aprovavel, frase=frase,
                   categoria=permissoes.categoria(ferramenta))

    def visao(self) -> PedidoPermissao:
        return PedidoPermissao(id=self.id, origem=self.origem, categoria=self.categoria,
                               frase=self.frase, aprovavel=self.aprovavel, criado=self.criado)


class ServidorAvisos:
    """Recebe avisos em 127.0.0.1:<porta> e fala usando a `voz` já carregada do Jarvis.
    Também recebe pedidos de permissão (POST /permissao) e os entrega a um consumidor."""

    def __init__(self, voz, porta: int = PORTA_PADRAO,
                 em_sessao: Callable[[], bool] = lambda: False,
                 permissoes_cfg: dict | None = None,
                 timeout_permissao: float | None = None,
                 relogio: Callable[[], float] = time.monotonic):
        self._voz = voz
        self._perm_cfg = permissoes_cfg
        if timeout_permissao is None:
            timeout_permissao = (permissoes_cfg or {}).get("timeout_hook", TIMEOUT_PERMISSAO_PADRAO)
        self.timeout_permissao = float(timeout_permissao)
        self._perm_lock = threading.Lock()
        self._pendente: _Pedido | None = None
        self._relogio = relogio
        self.pendentes_ttl_s = float((permissoes_cfg or {}).get("pendentes_ttl_s", 600))
        # {origem, categoria, criado}: nunca o comando, a frase nem o cwd.
        self._tela: deque[dict] = deque(maxlen=MAX_PENDENTES_TELA)
        self._consumidor = False
        self.tem_pedido = threading.Event()  # setado enquanto há pedido não respondido
        self._em_sessao = em_sessao
        self._lock = threading.Lock()
        self._adiados: list[str] = []
        self._n_urgentes = 0
        self._fila_fala: queue.Queue[tuple[str, bool] | None] = queue.Queue(maxsize=MAX_FILA)
        self._parando = threading.Event()
        self._worker = threading.Thread(target=self._loop_fala, name="mcp-voz", daemon=True)
        self._worker.start()

        dono = self

        class Handler(http.server.BaseHTTPRequestHandler):
            timeout = TIMEOUT_LEITURA  # cliente lento não prende uma thread para sempre

            def log_message(self, _fmt, *_args):  # silencioso (nunca loga texto de aviso)
                return

            def _responder(self, codigo: int, dados: dict) -> None:
                corpo = json.dumps(dados, ensure_ascii=False).encode("utf-8")
                self.send_response(codigo)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(corpo)))
                self.end_headers()
                self.wfile.write(corpo)

            def do_GET(self) -> None:
                if self.path != "/health":
                    self._responder(404, {"erro": "rota desconhecida"})
                    return
                with dono._lock:
                    fila = len(dono._adiados)
                self._responder(200, {
                    "ok": True,
                    "em_sessao": bool(dono._em_sessao()),
                    "fila": fila,
                })

            def _ler_json(self) -> dict | None:
                """Valida o POST e devolve o objeto JSON; senão já respondeu o erro e
                devolve None. Mesmas proteções para todas as rotas."""
                try:
                    tam = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    self._responder(400, {"erro": "corpo inválido"})
                    return None
                if tam <= 0 or tam > MAX_CORPO:
                    self._responder(400, {"erro": "corpo inválido"})
                    return None
                try:
                    bruto = self.rfile.read(tam)
                except OSError:  # timeout de leitura ou cliente caiu: só fecha
                    self.close_connection = True
                    return None
                # Páginas abertas no navegador alcançam o 127.0.0.1: todo POST delas leva
                # Origin, e application/json de outra origem exige um preflight que
                # este servidor não atende.
                if self.headers.get("Origin") is not None:
                    self._responder(403, {"erro": "requisição de navegador recusada"})
                    return None
                tipo = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if tipo != "application/json":
                    self._responder(415, {"erro": "use Content-Type: application/json"})
                    return None
                try:
                    dados = json.loads(bruto.decode("utf-8"))
                except ValueError:
                    self._responder(400, {"erro": "JSON inválido"})
                    return None
                if not isinstance(dados, dict):
                    self._responder(400, {"erro": "JSON inválido"})
                    return None
                return dados

            def do_POST(self) -> None:
                if self.path == "/falar":
                    self._falar()
                elif self.path == "/permissao":
                    self._permissao()
                else:
                    self._responder(404, {"erro": "rota desconhecida"})

            def _permissao(self) -> None:
                dados = self._ler_json()
                if dados is None:
                    return
                origem = dados.get("origem")
                ferramenta = dados.get("ferramenta")
                entrada = dados.get("entrada")
                cwd = dados.get("cwd")
                if (not isinstance(origem, str) or not 0 < len(origem) <= 64
                        or not isinstance(ferramenta, str) or not 0 < len(ferramenta) <= 200
                        or not isinstance(entrada, dict)
                        or not (cwd is None or isinstance(cwd, str))):
                    self._responder(400, {"erro": "campos inválidos"})
                    return
                resultado = dono.solicitar(origem, ferramenta, entrada, cwd)
                try:
                    self._responder(200, resultado)
                except OSError:  # o hook desistiu antes da decisão: nada a fazer
                    self.close_connection = True

            def _falar(self) -> None:
                dados = self._ler_json()
                if dados is None:
                    return
                texto = str(dados.get("texto") or "").strip()[:MAX_TEXTO]
                if not texto:
                    self._responder(400, {"erro": "texto vazio"})
                    return
                prioridade = "urgente" if dados.get("prioridade") == "urgente" else "normal"
                status = dono.receber(texto, prioridade)
                self._responder(200, status)

        self._http = http.server.ThreadingHTTPServer((HOST, int(porta)), Handler)
        self.porta = self._http.server_address[1]
        self._thread_http = threading.Thread(
            target=self._http.serve_forever, kwargs={"poll_interval": 0.1},
            name="mcp-voz-http", daemon=True,
        )
        self._thread_http.start()

    def _loop_fala(self) -> None:
        while not self._parando.is_set():
            try:
                item = self._fila_fala.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                break
            texto, urgente = item
            with TRAVA_FALA:
                # Conferido já com a trava: a sessão pode ter aberto com o aviso na fila.
                if not self._adiar_se_em_sessao(texto, urgente) and self._voz is not None:
                    # tem_pedido só fica setado com consumidor ativo: o pedido passa na
                    # frente e o aviso volta inteiro aos adiados (drenar_fila o devolve).
                    if self.tem_pedido.is_set():
                        self._adiar(texto, urgente)
                        print("  🔔 aviso externo adiado (pedido de permissão)")
                    else:
                        try:
                            print("  🔔 aviso externo por voz")  # só categoria, nunca o texto
                            if self._voz.falar(texto, parar=self.tem_pedido) is True:
                                self._adiar(texto, urgente)
                                print("  🔔 aviso externo interrompido (pedido de permissão)")
                        except Exception as e:
                            print(f"  ⚠ aviso por voz falhou: {e}")
            self._fila_fala.task_done()

    def _adiar_se_em_sessao(self, texto: str, urgente: bool = False) -> int:
        """Com sessão ativa, guarda o aviso e devolve o tamanho da fila (-1 se descartado por
        fila cheia de urgentes); sem sessão, devolve 0. Sob a mesma trava de drenar_fila."""
        with self._lock:
            if not self._em_sessao():
                return 0
            return self._adiar_travado(texto, urgente)

    def _adiar(self, texto: str, urgente: bool = False) -> int:
        """Guarda o aviso nos adiados mesmo sem sessão (pedido de permissão na frente)."""
        with self._lock:
            return self._adiar_travado(texto, urgente)

    def _adiar_travado(self, texto: str, urgente: bool) -> int:
        """Urgentes primeiro, em ordem de chegada; devolve o tamanho da fila (-1 se
        descartado por fila cheia de urgentes). Chamar com _lock."""
        if urgente:
            if len(self._adiados) >= MAX_FILA:
                if self._n_urgentes < len(self._adiados):
                    self._adiados.pop(self._n_urgentes)  # descarta o normal mais antigo
                else:
                    self._adiados.pop(0)
                    self._n_urgentes -= 1
            self._adiados.insert(self._n_urgentes, texto)  # urgentes em ordem de chegada
            self._n_urgentes += 1
        else:
            if len(self._adiados) >= MAX_FILA:
                if self._n_urgentes < len(self._adiados):
                    self._adiados.pop(self._n_urgentes)  # descarta o normal mais antigo
                else:
                    return -1  # fila cheia de urgentes: preserva os urgentes e sinaliza cheia
            self._adiados.append(texto)
        return len(self._adiados)

    def receber(self, texto: str, prioridade: str = "normal") -> dict:
        """Enfileira se houver sessão ativa; caso contrário, fala imediatamente."""
        urgente = prioridade == "urgente"
        tam = self._adiar_se_em_sessao(texto, urgente)
        if tam < 0:
            return {"status": "fila_cheia", "fila": MAX_FILA}
        if tam:
            return {"status": "enfileirado", "fila": tam}
        try:
            self._fila_fala.put_nowait((texto, urgente))
            return {"status": "falando", "fila": self._fila_fala.qsize()}
        except queue.Full:
            return {"status": "fila_cheia", "fila": MAX_FILA}

    def drenar_fila(self) -> int:
        """Move avisos adiados durante a sessão para a fila de fala. Retorna quantos moveu."""
        with self._lock:
            n_urg = self._n_urgentes
            pendentes = [(txt, i < n_urg) for i, txt in enumerate(self._adiados)]
            self._adiados.clear()
            self._n_urgentes = 0
        movidos = 0
        for item in pendentes:
            try:
                self._fila_fala.put_nowait(item)
                movidos += 1
            except queue.Full:
                break
        return movidos

    # ---- permissões -------------------------------------------------------

    def _encerrar_pendente(self, motivo: str) -> None:
        """Libera o pedido pendente com ask. Chamar com _perm_lock."""
        p = self._pendente
        if p is None:
            return
        if p.decisao is None:
            p.decisao, p.motivo = "ask", motivo
        self._pendente = None
        self.tem_pedido.clear()
        p._evento.set()

    def registrar_consumidor(self, ativo: bool = True) -> None:
        """O claps registra ao iniciar e desregistra ao parar/pausar (libera o pendente)."""
        with self._perm_lock:
            self._consumidor = bool(ativo)
            if not ativo:
                self._encerrar_pendente("sem_consumidor")

    def pedido_pendente(self) -> PedidoPermissao | None:
        """Cópia imutável do pendente (sem entrada/cwd/decisão)."""
        with self._perm_lock:
            return self._pendente.visao() if self._pendente is not None else None

    def _registrar_tela(self, origem: str, ferramenta: str) -> None:
        """Pedido que terminou em ask (voz, timeout, ocupado): ficou no diálogo da tela."""
        from jarvis_claps.integracoes import permissoes
        reg = {"origem": permissoes.origem_registro(origem),
               "categoria": permissoes.categoria(ferramenta), "criado": self._relogio()}
        with self._perm_lock:
            self._tela.append(reg)

    def pendentes_tela(self) -> list[dict]:
        """Cópias dos pedidos que caíram na tela nos últimos `pendentes_ttl_s` s (o Jarvis
        não sabe quando o senhor respondeu lá)."""
        limite = self._relogio() - self.pendentes_ttl_s
        with self._perm_lock:
            while self._tela and self._tela[0]["criado"] < limite:
                self._tela.popleft()
            return [dict(r) for r in self._tela]

    def frase_pendentes(self) -> str:
        from jarvis_claps.integracoes import permissoes
        return permissoes.frase_pendentes(self.pendentes_tela(), self._relogio())

    def espera_permissao(self) -> float:
        return min(self.timeout_permissao, TIMEOUT_MAX_SERVIDOR)

    def expirado(self, pedido_id: str) -> bool:
        """True se o pedido não é mais o pendente (respondido, timeout, outro id)."""
        with self._perm_lock:
            return self._pendente is None or self._pendente.id != pedido_id

    def responder(self, pedido_id: str, decisao: str) -> bool:
        """Entrega a decisão ao hook. Valor fora de allow/deny/ask vira ask; allow em pedido
        não aprovável por voz vira ask. False (e nada muda) se o id não é o pendente atual."""
        dec = decisao if isinstance(decisao, str) and decisao in DECISOES else "ask"
        with self._perm_lock:
            p = self._pendente
            if p is None or p.id != pedido_id or p.decisao is not None:
                return False
            if dec == "allow" and not p.aprovavel:  # estado do servidor, não do consumidor
                dec = "ask"
            p.decisao, p.motivo = dec, "voz"
            self._encerrar_pendente("voz")
        return True

    def solicitar(self, origem: str, ferramenta: str, entrada: dict,
                  cwd: str | None = None) -> dict:
        """Chamado pela thread HTTP: bloqueia até a decisão ou o timeout."""
        if not self._perm_cfg or not self._perm_cfg.get("ativo"):
            return self._resultado("ask", "desativado")
        with self._perm_lock:
            if self._parando.is_set():
                motivo = "parando"
            elif not self._consumidor:
                motivo = "sem_consumidor"
            elif self._pendente is not None:
                motivo = "ocupado"
            else:
                motivo = None
        if motivo:
            if motivo == "ocupado":
                self._registrar_tela(origem, ferramenta)
            return self._resultado("ask", motivo)
        # Monta fora da trava (permissoes faz regex/normpath); confere de novo ao publicar.
        pedido = _Pedido.criar(origem, ferramenta, entrada, cwd)
        with self._perm_lock:
            if self._parando.is_set():
                motivo = "parando"
            elif not self._consumidor:
                motivo = "sem_consumidor"
            elif self._pendente is not None:
                motivo = "ocupado"
            else:
                self._pendente = pedido
                self.tem_pedido.set()
        if motivo:
            if motivo == "ocupado":
                self._registrar_tela(origem, ferramenta)
            return self._resultado("ask", motivo, pedido.categoria)
        print(f"  🔐 pedido de permissão ({pedido.categoria})")  # nunca o comando/frase/cwd
        pedido._evento.wait(self.espera_permissao())
        with self._perm_lock:
            if self._pendente is pedido:
                self._encerrar_pendente("timeout")
            elif pedido.decisao is None:  # defensivo: nunca allow sem responder()
                pedido.decisao, pedido.motivo = "ask", "timeout"
            dec, motivo = pedido.decisao, pedido.motivo
        if dec == "ask" and motivo in MOTIVOS_TELA:
            self._registrar_tela(origem, ferramenta)
        return self._resultado(dec, motivo, pedido.categoria)

    @staticmethod
    def _resultado(decisao: str, motivo: str, cat: str | None = None) -> dict:
        if decisao not in DECISOES:
            decisao = "ask"
        rotulo = f" [{cat}]" if cat else ""
        if motivo != "desativado":  # desligado: silêncio (cada hook bateria no log)
            print(f"  🔐 decisão: {decisao} ({motivo}){rotulo}")
        return {"decisao": decisao, "motivo": motivo}

    def parar(self) -> None:
        self._parando.set()
        with self._perm_lock:
            self._consumidor = False
            self._encerrar_pendente("parando")
        self._http.shutdown()
        self._http.server_close()
        try:
            self._fila_fala.put_nowait(None)
        except queue.Full:
            pass
        self._worker.join(timeout=2)


def iniciar_servidor(cfg: dict, voz, em_sessao: Callable[[], bool]) -> ServidorAvisos | None:
    """Inicia o servidor local se [mcp_voz] ativo = true e houver `voz`."""
    m = cfg.get("mcp_voz", {})
    if not m.get("ativo", True) or voz is None:
        return None
    porta = int(m.get("porta", PORTA_PADRAO))
    from jarvis_claps.integracoes import permissoes  # tardio: mantém o cliente dos hooks leve
    try:
        return ServidorAvisos(voz, porta=porta, em_sessao=em_sessao,
                              permissoes_cfg=permissoes.ler_config(cfg))
    except OSError as e:
        print(f"  ⚠ mcp_voz não subiu na porta {porta}: {e}")
        return None


# ---------------------------------------------------------------------------
# Cliente local + fallback direto (usado pelo processo MCP / hooks)
# ---------------------------------------------------------------------------

def consultar_status(porta: int = PORTA_PADRAO, timeout: float = 2.0) -> dict:
    req = urllib.request.Request(f"http://{HOST}:{porta}/health")
    try:
        with _HTTP.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, ValueError):
        return {"ok": False, "em_sessao": False, "fila": 0}


def enviar_aviso(texto: str, porta: int = PORTA_PADRAO,
                 prioridade: str = "normal", timeout: float = 3.0) -> dict | None:
    """Envia ao `jarvis-claps` em execução; retorna None se o serviço não responder."""
    corpo = json.dumps({"texto": texto[:MAX_TEXTO], "prioridade": prioridade}).encode("utf-8")
    req = urllib.request.Request(
        f"http://{HOST}:{porta}/falar", data=corpo, method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with _HTTP.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, ValueError):
        return None


def _cortar(valor: str, limite: int) -> str:
    """Marca no início e no fim: o que sobra nunca parece um valor inteiro
    (ex.: uma URL cortada perde o esquema e não pode virar outro host)."""
    if len(valor) <= limite:
        return valor
    return MARCA_CORTE + valor[:limite - 2] + MARCA_CORTE


def filtrar_entrada(entrada, limite: int = MAX_VALOR_ENTRADA) -> dict:
    """Só as chaves que permissoes.py usa, cortadas com MARCA_CORTE. Cortar nunca torna um
    pedido aprovável: o valor cortado tem > 60 caracteres e não é ASCII. Valor não-str numa
    dessas chaves vira None e sandbox desligado viaja como True: o servidor reprova os dois."""
    if not isinstance(entrada, dict):
        return {}
    saida: dict = {}
    for k in CHAVES_ENTRADA:
        if k in entrada:
            v = entrada[k]
            saida[k] = _cortar(v, limite) if isinstance(v, str) else None
    if entrada.get("dangerouslyDisableSandbox"):
        saida["dangerouslyDisableSandbox"] = True
    return saida


def _corpo_permissao(origem, ferramenta, entrada, cwd) -> bytes:
    origem = _cortar(origem if isinstance(origem, str) else "", 64)
    ferramenta = _cortar(ferramenta if isinstance(ferramenta, str) else "", 200)
    cwd = cwd if isinstance(cwd, str) else None
    for limite in (MAX_VALOR_ENTRADA, 256, 128, 64):
        dados = {"origem": origem, "ferramenta": ferramenta,
                 "entrada": filtrar_entrada(entrada, limite)}
        if cwd is not None:
            dados["cwd"] = _cortar(cwd, limite)
        corpo = json.dumps(dados, ensure_ascii=False).encode("utf-8")
        if len(corpo) <= MAX_CORPO:
            return corpo
    # Raro: origem/ferramenta/cwd/valores cheios de caracteres de controle (\u00XX = 6 bytes
    # cada) ainda podem passar de 4 KB com limite 64. Vai sem entrada: nunca é aprovável.
    return json.dumps({"origem": origem, "ferramenta": ferramenta, "entrada": {}},
                      ensure_ascii=False).encode("utf-8")


def pedir_permissao(origem: str, ferramenta: str, entrada, cwd: str | None = None,
                    porta: int = PORTA_PADRAO, timeout: float = 25.0) -> str:
    """Cliente dos hooks: "allow"/"deny"/"ask". Qualquer erro -> "ask" (diálogo normal).

    O servidor espera no máximo TIMEOUT_MAX_SERVIDOR (20 s); este cliente, `timeout` (25 s).
    O timeout do hook em ~/.claude/settings.json / hooks.json do Antigravity tem de ser
    >= 30 s, senão o agente mata o hook antes da resposta.
    Sem autenticação de propósito: qualquer processo do mesmo usuário leria um token e já
    pode editar as settings do agente; a rota só fica em 127.0.0.1 e recusa navegador."""
    try:
        corpo = _corpo_permissao(origem, ferramenta, entrada, cwd)
        req = urllib.request.Request(
            f"http://{HOST}:{int(porta)}/permissao", data=corpo, method="POST",
            headers={"Content-Type": "application/json"},
        )
        with _HTTP.open(req, timeout=timeout) as r:
            resp = json.loads(r.read(MAX_CORPO).decode("utf-8"))
        dec = resp.get("decisao") if isinstance(resp, dict) else None
        return dec if isinstance(dec, str) and dec in DECISOES else "ask"
    except Exception:  # serviço parado, timeout, HTTP ruim, JSON ruim: nunca decide sozinho
        return "ask"


class FaladorMCP:
    """Despacha avisos para o Jarvis ativo ou cai no Piper local se o serviço estiver parado."""

    def __init__(self, cfg: dict, porta: int | None = None,
                 enviar: Callable[..., dict | None] = enviar_aviso,
                 status_fn: Callable[..., dict] = consultar_status,
                 falar_local: Callable[[str], None] | None = None):
        self.cfg = cfg
        self.porta = int(porta if porta is not None else cfg.get("mcp_voz", {}).get("porta", PORTA_PADRAO))
        self._enviar = enviar
        self._status = status_fn
        self._falar_local = falar_local
        self._voz_local = None

    def _falar_direto(self, texto: str) -> None:
        if self._falar_local is not None:
            self._falar_local(texto)
            return
        if self._voz_local is None:
            from jarvis_claps import cli as claps  # import tardio para não carregar numpy/piper se o serviço estiver no ar
            self._voz_local = claps.Voz(self.cfg)
        self._voz_local.falar(texto)

    def falar(self, texto: str, prioridade: str = "normal") -> dict:
        limpo = " ".join(texto.split()).strip()[:MAX_TEXTO]
        if not limpo:
            raise ValueError("texto vazio")
        resp = self._enviar(limpo, porta=self.porta, prioridade=prioridade)
        if resp is not None:
            return {"via": "jarvis-claps", **resp}
        self._falar_direto(limpo)
        return {"via": "piper-local", "status": "falado"}

    def status(self) -> dict:
        return {"porta": self.porta, **self._status(porta=self.porta)}


# ---------------------------------------------------------------------------
# Protocolo MCP (JSON-RPC 2.0 sobre stdio)
# ---------------------------------------------------------------------------

FERRAMENTAS_MCP = [
    {
        "name": "falar",
        "description": (
            "Fala um aviso curto em português usando a voz do Jarvis (Piper/PipeWire). "
            "Use para avisar o usuário quando uma tarefa longa terminar, um build falhar "
            "ou precisar de aprovação. Nunca fala por cima de uma sessão ativa."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "texto": {
                    "type": "string",
                    "description": "Frase curta em português para o Jarvis falar (até 300 chars).",
                },
                "prioridade": {
                    "type": "string",
                    "enum": ["normal", "urgente"],
                    "default": "normal",
                    "description": "urgente: com sessão de voz aberta, é o primeiro aviso falado quando ela terminar.",
                },
            },
            "required": ["texto"],
        },
    },
    {
        "name": "status_jarvis",
        "description": "Verifica se o serviço jarvis-claps está ativo, se há sessão de voz aberta e quantos avisos estão na fila.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def tratar_mensagem(msg: dict, falador: FaladorMCP) -> dict | None:
    """Processa uma mensagem JSON-RPC 2.0 do MCP. Retorna resposta ou None (notificação)."""
    if not isinstance(msg, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "requisição inválida"},
        }
    req_id = msg.get("id")
    metodo = msg.get("method")
    params = msg.get("params")
    if not isinstance(params, dict):
        params = {}

    if metodo == "notifications/initialized" or (req_id is None and str(metodo).startswith("notifications/")):
        return None
    if metodo == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOLO_MCP,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "jarvis-voz", "version": "1.0.0"},
            },
        }
    if metodo == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if metodo == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": FERRAMENTAS_MCP}}
    if metodo == "tools/call":
        nome = params.get("name")
        args = params.get("arguments")
        if not isinstance(args, dict):
            args = {}
        try:
            if nome == "falar":
                res = falador.falar(str(args.get("texto") or ""),
                                    str(args.get("prioridade") or "normal"))
            elif nome == "status_jarvis":
                res = falador.status()
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"ferramenta desconhecida: {nome}"},
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                    "isError": False,
                },
            }
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Erro: {e}"}],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"método não suportado: {metodo}"},
    }


def _canal_protocolo():
    """Separa o canal do JSON-RPC de qualquer outra saída.

    Duplica o fd 1 (o stdout que o cliente MCP lê) só para o protocolo e aponta o fd 1 e
    o sys.stdout para o stderr: print() e subprocessos (pw-play) passam a escrever no
    stderr e não corrompem as respostas."""
    sys.stdout.flush()
    fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return os.fdopen(fd, "w", encoding="utf-8", buffering=1)


def rodar_mcp(falador: FaladorMCP, entrada=None, saida=None) -> None:
    inp = entrada or sys.stdin
    out = saida if saida is not None else _canal_protocolo()
    for linha in inp:
        linha = linha.strip()
        if not linha:
            continue
        try:
            msg = json.loads(linha)
        except ValueError:
            resp = {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32700, "message": "JSON inválido"}}
        else:
            resp = tratar_mensagem(msg, falador)
        if resp is not None:
            out.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out.flush()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Servidor MCP de avisos por voz do Jarvis.")
    ap.add_argument("--config", type=Path, default=RAIZ / "config.toml")
    ap.add_argument("--falar", metavar="TEXTO", help="Envia um aviso direto e sai (útil em hooks).")
    ap.add_argument("--status", action="store_true", help="Mostra o status do servidor local e sai.")
    args = ap.parse_args(argv)

    cfg = tomllib.loads(args.config.read_text(encoding="utf-8"))
    falador = FaladorMCP(cfg)
    if args.status:
        print(json.dumps(falador.status(), ensure_ascii=False))
        return 0
    if args.falar is not None:
        print(json.dumps(falador.falar(args.falar), ensure_ascii=False))
        return 0
    rodar_mcp(falador)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
