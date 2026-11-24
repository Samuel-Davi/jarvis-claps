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
      /home/samuel/Desktop/myarchives/studies/github/jarvis/jarvis-claps/.venv/bin/python -I \\
      /home/samuel/Desktop/myarchives/studies/github/jarvis/jarvis-claps/mcp_voz.py
"""

from __future__ import annotations

import argparse
import http.server
import json
import queue
import sys
import threading
import tomllib
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from pathlib import Path

HOST = "127.0.0.1"  # fixo de propósito: nunca aceitar nem enviar para outra máquina
PORTA_PADRAO = 8766  # 8765 é usada pela tela.py
MAX_TEXTO = 300
MAX_FILA = 10
PROTOCOLO_MCP = "2024-11-05"

PASTA = Path(__file__).resolve().parent
if str(PASTA) not in sys.path:
    sys.path.insert(0, str(PASTA))

_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------------------
# Servidor HTTP local (roda dentro do jarvis-claps, apenas em 127.0.0.1)
# ---------------------------------------------------------------------------

class ServidorAvisos:
    """Recebe avisos em 127.0.0.1:<porta> e fala usando a `voz` já carregada do Jarvis."""

    def __init__(self, voz, porta: int = PORTA_PADRAO,
                 em_sessao: Callable[[], bool] = lambda: False):
        self._voz = voz
        self._em_sessao = em_sessao
        self._lock = threading.Lock()
        self._adiados: deque[str] = deque(maxlen=MAX_FILA)
        self._fila_fala: queue.Queue[str | None] = queue.Queue(maxsize=MAX_FILA)
        self._parando = threading.Event()
        self._worker = threading.Thread(target=self._loop_fala, name="mcp-voz", daemon=True)
        self._worker.start()

        dono = self

        class Handler(http.server.BaseHTTPRequestHandler):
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

            def do_POST(self) -> None:
                if self.path != "/falar":
                    self._responder(404, {"erro": "rota desconhecida"})
                    return
                tam = int(self.headers.get("Content-Length") or 0)
                if tam <= 0 or tam > 4096:
                    self._responder(400, {"erro": "corpo inválido"})
                    return
                try:
                    dados = json.loads(self.rfile.read(tam).decode("utf-8"))
                except ValueError:
                    self._responder(400, {"erro": "JSON inválido"})
                    return
                texto = str(dados.get("texto") or "").strip()[:MAX_TEXTO]
                if not texto:
                    self._responder(400, {"erro": "texto vazio"})
                    return
                status = dono.receber(texto)
                self._responder(200, status)

        self._http = http.server.ThreadingHTTPServer((HOST, int(porta)), Handler)
        self.porta = self._http.server_address[1]
        self._thread_http = threading.Thread(
            target=self._http.serve_forever, name="mcp-voz-http", daemon=True,
        )
        self._thread_http.start()

    def _loop_fala(self) -> None:
        while not self._parando.is_set():
            try:
                texto = self._fila_fala.get(timeout=0.2)
            except queue.Empty:
                continue
            if texto is None:
                break
            if self._voz is not None:
                try:
                    print("  🔔 aviso externo por voz")  # só categoria, nunca o texto
                    self._voz.falar(texto)
                except Exception as e:
                    print(f"  ⚠ aviso por voz falhou: {e}")
            self._fila_fala.task_done()

    def receber(self, texto: str) -> dict:
        """Enfileira se houver sessão ativa; caso contrário, fala imediatamente."""
        if self._em_sessao():
            with self._lock:
                self._adiados.append(texto)
                tam = len(self._adiados)
            return {"status": "enfileirado", "fila": tam}
        try:
            self._fila_fala.put_nowait(texto)
            return {"status": "falando", "fila": self._fila_fala.qsize()}
        except queue.Full:
            return {"status": "fila_cheia", "fila": MAX_FILA}

    def drenar_fila(self) -> int:
        """Move avisos adiados durante a sessão para a fila de fala. Retorna quantos moveu."""
        with self._lock:
            pendentes = list(self._adiados)
            self._adiados.clear()
        movidos = 0
        for texto in pendentes:
            try:
                self._fila_fala.put_nowait(texto)
                movidos += 1
            except queue.Full:
                break
        return movidos

    def parar(self) -> None:
        self._parando.set()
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
    try:
        return ServidorAvisos(voz, porta=porta, em_sessao=em_sessao)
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
            import claps  # import tardio para não carregar numpy/piper se o serviço estiver no ar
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
    req_id = msg.get("id")
    metodo = msg.get("method")
    params = msg.get("params") or {}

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
        args = params.get("arguments") or {}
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


def rodar_mcp(falador: FaladorMCP, entrada=None, saida=None) -> None:
    inp = entrada or sys.stdin
    out = saida or sys.stdout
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
    ap.add_argument("--config", type=Path, default=PASTA / "config.toml")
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
