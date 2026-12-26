"""Tela local do modo sessão: HTTP só em 127.0.0.1 (stdlib), página única + SSE.

GET /         -> tela.html (sem dependências externas)
GET /painel   -> painel.html (painel do celular; via `adb reverse`, ver systemd/jarvis-painel)
GET /painel.json -> dados do painel (painel.py): hora, tempo, agenda e lembretes
GET /eventos  -> Server-Sent Events:
                 data: {estado, info, legenda, legenda_id, legenda_s, versao}
                 event: nivel / data: {"f": "mic"|"voz", "v": 0..1}   (até ~20 por segundo)
GET /faixa    -> o mesmo SSE para a faixa do topo (extensao-gnome/jarvis-faixa@jarvis-claps),
                 com `pedido`, `pedido_id` e `pedido_s` a mais.

Não há rotas de escrita. A página e o painel (/eventos) recebem só o estado, os níveis
de áudio e (se ligada) a última frase do Jarvis, nunca o texto do usuário. Só a /faixa
pode levar o pedido transcrito, e só com [faixa] mostrar_pedido_s > 0 (fala privada já
chega mascarada). O painel só recebe títulos da rotina e texto dos lembretes com
[painel] mostrar_textos = true.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ESTADOS = ("esperando", "ouvindo", "transcrevendo", "pensando", "falando", "encerrada")
CANDIDATOS_CHROME = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
INTERVALO_NIVEL_S = 0.05  # no máximo ~20 níveis por segundo no SSE
_CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "connect-src 'self'; img-src 'self' data:")


def canto_superior_direito(saida_xrandr: str, largura: int, margem: int = 16) -> tuple[int, int] | None:
    """Posição (x, y) do canto superior direito do monitor principal, a partir do `xrandr --query`."""
    monitores = re.findall(r" connected( primary)? (\d+)x(\d+)\+(\d+)\+(\d+)", saida_xrandr)
    if not monitores:
        return None
    m = next((m for m in monitores if m[0]), monitores[0])
    w, _, x, y = (int(v) for v in m[1:])
    return x + w - largura - margem, y + margem


def _posicao_pop_up(largura: int) -> tuple[int, int] | None:
    try:
        saida = subprocess.run(["xrandr", "--query"], capture_output=True, text=True,
                               timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return canto_superior_direito(saida, largura)


class Tela:
    def __init__(self, porta: int, pasta: Path, *, legenda: bool = True,
                 legenda_s: float = 6.0, tela_cheia: bool = True,
                 tamanho: tuple[int, int] = (360, 360), pedido_s: float = 0.0):
        if not 1024 <= porta <= 65535:
            raise ValueError(f"porta da tela inválida: {porta}")
        self.porta = porta
        self.url = f"http://127.0.0.1:{porta}/"
        self._html = (Path(__file__).with_name("tela.html")).read_bytes()
        caminho_painel = Path(__file__).with_name("painel.html")
        self._painel_html = caminho_painel.read_bytes() if caminho_painel.exists() else None
        self._dados_painel = None  # Callable[[], dict], definido com definir_painel
        self._perfil = pasta / ".chrome-tela"  # perfil próprio do Chrome (fora do git)
        self._legenda_ligada = legenda
        self._legenda_s = float(legenda_s)
        self._tela_cheia = tela_cheia
        largura, altura = (int(v) for v in tamanho)
        if not (200 <= largura <= 4000 and 200 <= altura <= 4000):
            raise ValueError(f"tamanho da tela inválido: {largura}x{altura}")
        self._tamanho = (largura, altura)
        self._cond = threading.Condition()
        self._versao = 0
        self._estado = "esperando"
        self._info = ""
        self._legenda = ""
        self._legenda_id = 0
        self._pedido_s = max(0.0, float(pedido_s))  # 0 = o pedido nunca é guardado
        self._pedido = ""
        self._pedido_id = 0
        self._nivel = {"f": "mic", "v": 0.0}
        self._nivel_versao = 0
        self._nivel_t = 0.0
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
            self._nivel = {"f": self._nivel["f"], "v": 0.0}  # cada estado começa do zero
            self._nivel_versao += 1
            self._mudou()

    def mensagem(self, quem: str, texto: str) -> None:
        """A fala do Jarvis vira legenda. O texto do usuário é descartado, salvo com
        `pedido_s` > 0: aí vai só para a /faixa, por `pedido_s` segundos."""
        if quem != "jarvis":
            if self._pedido_s > 0:
                with self._cond:
                    self._pedido = texto
                    self._pedido_id += 1
                    self._mudou()
            return
        if not self._legenda_ligada:
            return
        with self._cond:
            self._legenda = texto
            self._legenda_id += 1
            self._mudou()

    def limpar(self) -> None:
        with self._cond:
            self._legenda = ""
            self._pedido = ""
            self._mudou()

    def nivel(self, fonte: str, valor: float) -> None:
        """Nível de áudio 0..1 ("mic" ou "voz"). Chamadas além de ~20/s são descartadas."""
        agora = time.monotonic()
        if agora - self._nivel_t < INTERVALO_NIVEL_S:
            return
        self._nivel_t = agora
        with self._cond:
            self._nivel = {"f": fonte, "v": round(min(1.0, max(0.0, float(valor))), 3)}
            self._nivel_versao += 1
            self._cond.notify_all()

    def definir_painel(self, fornecedor) -> None:
        """Liga /painel.json: `fornecedor()` devolve o dict do painel (painel.dados)."""
        self._dados_painel = fornecedor

    def _instantaneo(self, com_pedido: bool = False) -> dict:
        snap = {"estado": self._estado, "info": self._info, "legenda": self._legenda,
                "legenda_id": self._legenda_id, "legenda_s": self._legenda_s,
                "versao": self._versao}
        if com_pedido:
            snap |= {"pedido": self._pedido, "pedido_id": self._pedido_id,
                     "pedido_s": self._pedido_s}
        return snap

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
                elif self.path == "/faixa":
                    self._sse(com_pedido=True)
                elif self.path == "/painel" and tela._painel_html is not None:
                    self._enviar(tela._painel_html, "text/html; charset=utf-8", html=True)
                elif self.path == "/painel.json" and tela._dados_painel is not None:
                    try:
                        corpo = json.dumps(tela._dados_painel(), ensure_ascii=False)
                    except Exception as e:  # nunca derruba a tela; o erro não leva texto
                        print(f"  ⚠ painel falhou ({type(e).__name__})")
                        self.send_error(500)
                        return
                    self._enviar(corpo.encode("utf-8"), "application/json; charset=utf-8")
                else:
                    self.send_error(404)

            def _enviar(self, corpo: bytes, tipo: str, html: bool = False):
                self.send_response(200)
                self.send_header("Content-Type", tipo)
                self.send_header("Cache-Control", "no-store")
                if html:
                    self.send_header("Content-Security-Policy", _CSP)
                self.end_headers()
                self.wfile.write(corpo)

            def _sse(self, com_pedido: bool = False):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                visto, visto_nivel = -1, -1
                try:
                    while not tela._parando:
                        with tela._cond:
                            tela._cond.wait_for(
                                lambda: tela._parando or tela._versao != visto
                                or tela._nivel_versao != visto_nivel, timeout=15)
                            snap = (tela._instantaneo(com_pedido)
                                    if tela._versao != visto else None)
                            nivel = dict(tela._nivel) if tela._nivel_versao != visto_nivel else None
                            visto, visto_nivel = tela._versao, tela._nivel_versao
                        partes = []
                        if snap is not None:
                            partes.append(f"data: {json.dumps(snap, ensure_ascii=False)}\n\n")
                        if nivel is not None:
                            partes.append(f"event: nivel\ndata: {json.dumps(nivel)}\n\n")
                        self.wfile.write("".join(partes).encode("utf-8") if partes else b": ping\n\n")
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
        """Chrome em modo app (sem barra), com perfil próprio para poder fechar depois.

        Com tela_cheia, usa --start-fullscreen (o mesmo que apertar F11 ao abrir; sai com F11);
        sem ela, uma janela pequena de `tamanho` (pop-up) no canto superior direito do
        monitor principal.
        Não usa --kiosk, que não deixa sair da tela cheia.
        """
        if self._janela is not None and self._janela.poll() is None:
            return "chrome"
        for nome in CANDIDATOS_CHROME:
            exe = shutil.which(nome)
            if exe:
                if self._tela_cheia:
                    tamanho = ["--start-fullscreen"]
                else:
                    tamanho = ["--window-size={},{}".format(*self._tamanho)]
                    pos = _posicao_pop_up(self._tamanho[0])
                    if pos:
                        # No Wayland nativo o Chrome ignora --window-position; via XWayland, não.
                        tamanho += ["--ozone-platform=x11", "--window-position={},{}".format(*pos)]
                self._janela = subprocess.Popen(
                    [exe, f"--app={self.url}", f"--user-data-dir={self._perfil}",
                     "--no-first-run", "--no-default-browser-check", *tamanho],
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

    def cpu_janela_s(self) -> float | None:
        """Tempo de CPU (s) de todos os processos do Chrome desta janela (mesma sessão Unix)."""
        proc = self._janela
        if proc is None or proc.poll() is not None:
            return None
        total, ticks = 0, os.sysconf("SC_CLK_TCK")
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open(f"/proc/{pid}/stat") as f:
                    campos = f.read().rsplit(")", 1)[1].split()
            except OSError:
                continue
            if int(campos[3]) == proc.pid:  # campo 6 do stat: id da sessão
                total += int(campos[11]) + int(campos[12])  # utime + stime
        return total / ticks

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
