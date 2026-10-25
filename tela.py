"""Tela local do modo sessão: HTTP só em 127.0.0.1 (stdlib), página única + SSE.

GET /         -> tela.html (sem dependências externas)
GET /eventos  -> Server-Sent Events com {estado, info, mensagens, versao}

Não há rotas de escrita: a página só mostra o que o claps.py publica.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ESTADOS = ("esperando", "ouvindo", "transcrevendo", "pensando", "falando", "encerrada")
CANDIDATOS_CHROME = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
_CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "connect-src 'self'; img-src 'self' data:")


class Tela:
    def __init__(self, porta: int, pasta: Path, max_mensagens: int = 50):
        if not 1024 <= porta <= 65535:
            raise ValueError(f"porta da tela inválida: {porta}")
        self.porta = porta
        self.url = f"http://127.0.0.1:{porta}/"
        self._html = (pasta / "tela.html").read_bytes()
        self._perfil = pasta / ".chrome-tela"  # perfil próprio do Chrome (fora do git)
        self._max = max_mensagens
        self._cond = threading.Condition()
        self._versao = 0
        self._estado = "esperando"
        self._info = ""
        self._mensagens: list[dict] = []
        self._parando = False
        self._srv: ThreadingHTTPServer | None = None
        self._janela: subprocess.Popen | None = None

    # --- estado publicado -------------------------------------------------

    def _mudou(self) -> None:
        self._versao += 1
        self._cond.notify_all()

    def estado(self, estado: str, info: str = "") -> None:
        assert estado in ESTADOS, estado
        with self._cond:
            self._estado, self._info = estado, info
            self._mudou()

    def mensagem(self, quem: str, texto: str) -> None:
        with self._cond:
            self._mensagens.append({"quem": quem, "texto": texto, "hora": time.strftime("%H:%M")})
            del self._mensagens[: -self._max]
            self._mudou()

    def limpar(self) -> None:
        with self._cond:
            self._mensagens.clear()
            self._mudou()

    def _instantaneo(self) -> dict:
        return {"estado": self._estado, "info": self._info,
                "mensagens": list(self._mensagens), "versao": self._versao}

    # --- servidor HTTP ----------------------------------------------------

    def iniciar(self) -> None:
        tela = self
        hosts_ok = {f"127.0.0.1:{self.porta}", f"localhost:{self.porta}"}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # sem log no terminal
                pass

            def do_GET(self):
                # Host fixo: bloqueia "DNS rebinding" de páginas externas abertas no navegador.
                if self.headers.get("Host", "") not in hosts_ok:
                    self.send_error(403)
                    return
                if self.path == "/":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Security-Policy", _CSP)
                    self.end_headers()
                    self.wfile.write(tela._html)
                elif self.path == "/eventos":
                    self._sse()
                else:
                    self.send_error(404)

            def _sse(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                visto = -1
                try:
                    while not tela._parando:
                        with tela._cond:
                            tela._cond.wait_for(lambda: tela._versao != visto or tela._parando,
                                                timeout=15)
                            snap = tela._instantaneo()
                        if snap["versao"] == visto:
                            self.wfile.write(b": ping\n\n")  # mantém a conexão viva
                        else:
                            visto = snap["versao"]
                            dados = json.dumps(snap, ensure_ascii=False)
                            self.wfile.write(f"data: {dados}\n\n".encode("utf-8"))
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    return

        self._srv = ThreadingHTTPServer(("127.0.0.1", self.porta), Handler)
        self._srv.daemon_threads = True
        threading.Thread(target=self._srv.serve_forever, name="tela-http", daemon=True).start()

    def parar(self) -> None:
        self.fechar_janela()
        with self._cond:
            self._parando = True
            self._cond.notify_all()
        if self._srv is not None:
            self._srv.shutdown()
            self._srv.server_close()
            self._srv = None

    # --- janela -----------------------------------------------------------

    def abrir_janela(self) -> str | None:
        """Chrome em modo app (sem barra), com perfil próprio para poder fechar depois."""
        if self._janela is not None and self._janela.poll() is None:
            return "chrome"
        for nome in CANDIDATOS_CHROME:
            exe = shutil.which(nome)
            if exe:
                self._janela = subprocess.Popen(
                    [exe, f"--app={self.url}", f"--user-data-dir={self._perfil}",
                     "--no-first-run", "--no-default-browser-check", "--window-size=520,760"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, start_new_session=True,
                )
                return "chrome"
        if shutil.which("xdg-open"):
            # Abre no navegador padrão; essa aba não é fechada automaticamente.
            subprocess.Popen(["xdg-open", self.url], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            return "xdg-open"
        return None

    def fechar_janela(self) -> None:
        proc, self._janela = self._janela, None
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
