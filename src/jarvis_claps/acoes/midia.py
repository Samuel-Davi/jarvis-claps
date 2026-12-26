"""Controle local de mídia via playerctl (MPRIS), sem LLM e sem shell.

Reconhece frases fixas para pausar, continuar, avançar, voltar e consultar o que está
tocando em qualquer player compatível (Chrome/YouTube, Spotify, VLC).
"Para" e "espera" sozinhos continuam com sessao.eh_parar (calar o Jarvis), e
"pode parar" continua com sessao.eh_encerramento.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from jarvis_claps.acoes import acoes
from jarvis_claps.sessao.regras import Comando, executar_comando, normalizar

HOST_PONTE = "127.0.0.1"  # fixo de propósito: só máquina local
PORTA_PONTE = 8767        # 8765 = tela.py, 8766 = mcp_voz.py
TIMEOUT_S = 2.0
TIMEOUT_BUSCA_S = 8.0
MAX_MUSICA = 120
PASSO_VOLUME = 10
MAX_VOLUME = 100
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

_ARTIGOS = frozenset({"o", "a", "os", "as", "um", "uma"})
_NEGACOES = frozenset({"nao", "nunca", "nem"})
_EXTRAS = (
    ("por", "favor"), ("pra", "mim"), ("para", "mim"),
    ("voce", "pode"), ("me", "diz"), ("me", "diga"), ("me", "fala"),
    ("jarvis",), ("pode",), ("agora",), ("ai",), ("tambem",),
    ("senhor",), ("ei",), ("ok",), ("ta",), ("beleza",), ("entao",), ("bom",), ("certo",),
)

_FRASES_BRUTAS: dict[str, tuple[str, ...]] = {
    "pausar": (
        "pausa", "pause", "pausar",
        "pausa a musica", "pause a musica", "pausar a musica",
        "pausa o video", "pause o video", "pausar o video",
        "pausa o som", "pause o som", "pausar o som",
        "pausa a midia", "pause a midia", "pausar a midia",
        "pausa o player", "pause o player", "pausar o player",
        "pausa o audio", "pause o audio", "pausar o audio",
        "da pausa", "dar pausa", "coloca em pausa", "bota em pausa",
        "para a musica", "pare a musica", "parar a musica",
        "para o video", "pare o video", "parar o video",
        "para de tocar", "pare de tocar", "parar de tocar",
        "desliga a musica", "desligue a musica", "desligar a musica",
        "desliga o video", "desligue o video", "desligar o video",
    ),
    "continuar": (
        "continua a musica", "continue a musica", "continuar a musica",
        "continua o video", "continue o video", "continuar o video",
        "continua tocando", "continue tocando", "continuar tocando",
        "despausa", "despause", "despausar",
        "despausa a musica", "despause a musica", "despausar a musica",
        "despausa o video", "despause o video", "despausar o video",
        "tira da pausa", "tirar da pausa", "tira de pausa", "tirar de pausa",
        "volta a tocar", "volte a tocar", "voltar a tocar",
        "da play", "dar play", "da o play", "dar o play", "play",
        "da play na musica", "dar play na musica", "da o play na musica", "dar o play na musica",
        "da play no video", "dar play no video",
        "solta o som", "solta a musica", "toca a musica", "toca",
        "liga a musica", "ligue a musica", "ligar a musica",
        "liga o video", "ligue o video", "ligar o video",
    ),
    "proxima": (
        "proxima", "proxima musica", "proxima faixa", "proximo video",
        "passa a musica", "passar a musica", "passa essa", "passa de musica",
        "pula essa", "pule essa", "pular essa",
        "pula a musica", "pule a musica", "pular a musica",
        "pula essa musica", "pule essa musica", "pular essa musica",
        "pula de musica", "pular de musica",
        "pula o video", "pule o video", "pular o video",
        "muda a musica", "muda de musica", "troca a musica", "troca de musica",
        "avanca a musica", "avancar a musica",
    ),
    "anterior": (
        "musica anterior", "faixa anterior", "video anterior", "anterior",
        "volta a musica", "volte a musica", "voltar a musica",
        "volta a musica anterior", "volte a musica anterior", "voltar a musica anterior",
        "volta uma musica", "volte uma musica", "voltar uma musica",
        "volta o video", "volte o video", "voltar o video",
        "volta para a musica anterior", "volta pra musica anterior",
    ),
    "tocando": (
        "o que esta tocando", "o que ta tocando", "que esta tocando", "que ta tocando",
        "que musica e essa", "qual musica e essa", "qual e essa musica",
        "qual e a musica", "qual a musica",
        "qual musica esta tocando", "qual musica ta tocando",
        "que musica esta tocando", "que musica ta tocando",
        "nome da musica", "qual o nome da musica", "qual e o nome da musica",
    ),
}


def _tokens(texto: str) -> tuple[str, ...]:
    return tuple(p for p in normalizar(texto).split() if p not in _ARTIGOS)


def _so_extras(toks: tuple[str, ...]) -> bool:
    i = 0
    while i < len(toks):
        for extra in _EXTRAS:
            if toks[i:i + len(extra)] == extra:
                i += len(extra)
                break
        else:
            return False
    return True


def _posicoes(toks: tuple[str, ...], frase: tuple[str, ...]) -> list[int]:
    n = len(frase)
    return [i for i in range(len(toks) - n + 1) if toks[i:i + n] == frase]


_FRASES: tuple[tuple[tuple[str, ...], str], ...] = tuple(
    sorted(
        {(_tokens(f), acao) for acao, lista in _FRASES_BRUTAS.items() for f in lista},
        key=lambda item: len(item[0]),
        reverse=True,
    )
)


def intencao(texto: str) -> str | None:
    """Retorna 'pausar'|'continuar'|'proxima'|'anterior'|'tocando', ou None."""
    toks = _tokens(texto)
    if not toks or _NEGACOES & set(toks):
        return None
    for frase, acao in _FRASES:
        for i in _posicoes(toks, frase):
            if _so_extras(toks[:i]) and _so_extras(toks[i + len(frase):]):
                return acao
    return None


_COMANDOS: dict[str, tuple[str, ...]] = {
    "pausar": ("-a", "pause"),
    "continuar": ("play",),
    "proxima": ("next",),
    "anterior": ("previous",),
    "tocando": ("-a", "metadata", "--format", "{{status}}\t{{artist}} — {{title}}"),
}

_RESPOSTAS: dict[str, str] = {
    "pausar": "Pausado, senhor.",
    "continuar": "Continuando, senhor.",
    "proxima": "Próxima, senhor.",
    "anterior": "Voltando para a anterior, senhor.",
}


def _rodar(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_S,
        check=False,
    )


def _escolher_player(exe: str) -> tuple[str | None, str | None]:
    """Com vários players, prefere o que está Playing (senão Paused).

    Retorna (player_instance | None, mensagem_erro | None).
    """
    r = _rodar([exe, "-a", "status", "--format", "{{playerInstance}}\t{{status}}"])
    if r.returncode != 0:
        erro = f"{r.stderr or ''} {r.stdout or ''}".lower()
        if "no players found" in erro:
            return None, "Nenhum player aberto, senhor."
        return None, None
    pausado: str | None = None
    for linha in (r.stdout or "").splitlines():
        inst, sep, status = linha.partition("\t")
        inst, status = inst.strip(), status.strip().lower()
        if not sep or not inst:
            continue
        if status == "playing":
            return inst, None
        if status == "paused" and pausado is None:
            pausado = inst
    return pausado, None


def _formatar_tocando(saida: str) -> str:
    """Escolhe o player em reprodução (Playing) entre as linhas e formata a fala."""
    candidatos: list[tuple[int, str]] = []
    for linha in saida.splitlines():
        if "\t" in linha:
            status, _, meta = linha.partition("\t")
            prioridade = 0 if status.strip().lower() == "playing" else 1
        else:
            meta = linha
            prioridade = 1
        bruto = meta.strip("\r\n")
        artista, sep, titulo = bruto.partition(" — ")
        artista, titulo = artista.strip(), titulo.strip()
        if sep:
            if artista and titulo:
                candidatos.append((prioridade, f"Está tocando {titulo}, de {artista}, senhor."))
            elif titulo:
                candidatos.append((prioridade, f"Está tocando {titulo}, senhor."))
            elif artista:
                candidatos.append((prioridade, f"Está tocando {artista}, senhor."))
        elif bruto.strip():
            candidatos.append((prioridade, f"Está tocando {bruto.strip()}, senhor."))
    if not candidatos:
        return "Não consegui identificar o que está tocando, senhor."
    candidatos.sort(key=lambda item: item[0])
    return candidatos[0][1]


def executar(acao: str) -> str:
    """Executa a ação de mídia via playerctl (sem shell, timeout 2 s) e devolve a fala."""
    if acao not in _COMANDOS:
        raise ValueError(f"ação de mídia desconhecida: {acao!r}")
    exe = shutil.which("playerctl")
    if exe is None:
        return "Não encontrei o playerctl instalado, senhor."
    try:
        argv = [exe, *_COMANDOS[acao]]
        if acao in ("continuar", "proxima", "anterior"):
            alvo, erro_alvo = _escolher_player(exe)
            if erro_alvo is not None:
                return erro_alvo
            if alvo:
                argv = [exe, "-p", alvo, *_COMANDOS[acao]]
        r = _rodar(argv)
    except FileNotFoundError:
        return "Não encontrei o playerctl instalado, senhor."
    except subprocess.TimeoutExpired:
        return "O player não respondeu a tempo, senhor."
    except OSError:
        return "Não consegui controlar a mídia agora, senhor."

    if r.returncode != 0:
        erro = f"{r.stderr or ''} {r.stdout or ''}".lower()
        if "no player could handle" in erro:
            return "O player não aceitou esse comando, senhor."
        if "no players found" in erro or "no player" in erro:
            return "Nenhum player aberto, senhor."
        if acao == "tocando" and "no metadata" in erro:
            return "Não consegui identificar o que está tocando, senhor."
        return "Não consegui controlar a mídia agora, senhor."

    if acao != "tocando":
        return _RESPOSTAS[acao]

    return _formatar_tocando(r.stdout or "")


# ---------------------------------------------------------------------------
# Tocar música específica no YouTube Music (via yt-dlp, sem shell)
# ---------------------------------------------------------------------------

def _sem_acentos(texto: str) -> str:
    s = unicodedata.normalize("NFKD", texto.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


_MULETAS_TOCAR = (
    r"(?:(?:jarvis|ei|ok|ta|tah|entao|beleza|bom|agora|e|por favor|pode|"
    r"voce pode|tu pode|consegue|da pra|da para)[\s,]+)*"
)
_NEGACAO_INICIO = re.compile(
    r"^(?:(?:jarvis|ei|ok|ta|tah|entao|beleza|bom|agora|por favor|pode|voce pode)[\s,]+)*"
    r"(?:nao|nunca|nem)\b"
)
_TOCAR_DIRETO = re.compile(
    "^" + _MULETAS_TOCAR +
    r"(?:toca|toque|tocar)\b[\s,]*"
    r"(?:(?:pra mim|para mim|ai)\b[\s,]*)*"
    r"(?:(?:a musica|a faixa|o som|o video)\s+)?(.+)$"
)
_COLOCAR_TOCAR_FIM = re.compile(
    "^" + _MULETAS_TOCAR +
    r"(?:coloca|coloque|colocar|bota|bote|botar|poe|ponha)\b[\s,]*"
    r"(?:(?:pra mim|para mim|ai)\b[\s,]*)*"
    r"(?:(?:a musica|a faixa|o som|o video)\s+)?(.+?)\s+(?:pra|para)\s+tocar\b(.*)$"
)
_COLOCAR_TOCAR_INI = re.compile(
    "^" + _MULETAS_TOCAR +
    r"(?:coloca|coloque|colocar|bota|bote|botar|poe|ponha)\b[\s,]*"
    r"(?:(?:pra mim|para mim|ai)\b[\s,]*)*"
    r"(?:(?:pra|para)\s+tocar|a musica)\s+(.+)$"
)
_SUFIXOS_TOCAR = re.compile(
    r"(?:[\s,]+(?:no youtube music|no yt music|no youtube|pra mim|para mim|por favor|jarvis|ai))+$"
)
_GENERICAS = frozenset({
    "musica", "a musica", "faixa", "a faixa", "som", "o som", "video", "o video",
    "isso", "essa", "esse", "aqui", "ai", "play", "tocar",
    "por favor", "pra mim", "para mim", "jarvis",
})


def pedido_tocar(texto: str) -> str | None:
    """'Toca Bohemian Rhapsody' / 'Coloca lofi pra tocar' -> consulta; senão None."""
    if intencao(texto) is not None:
        return None
    original = texto.strip()
    if not original:
        return None
    base = _sem_acentos(original)
    if len(base) != len(original.lower()):
        base = original = original.lower()
    if _NEGACAO_INICIO.match(base):
        return None

    m = _TOCAR_DIRETO.match(base) or _COLOCAR_TOCAR_FIM.match(base) or _COLOCAR_TOCAR_INI.match(base)
    if not m:
        return None
    ini, fim = m.start(1), m.end(1)
    resto_base = base[ini:fim]
    suf = _SUFIXOS_TOCAR.search(resto_base)
    bruto = original[ini:ini + (suf.start() if suf else len(resto_base))]
    consulta = bruto.strip(" \t,.!?;:\"'")
    if not consulta:
        return None
    norm = normalizar(consulta)
    if not norm or norm in _GENERICAS or norm.startswith(("em ", "para frente", "pra frente")):
        return None
    return consulta[:MAX_MUSICA]


def _achar_yt_dlp() -> str | None:
    exe = shutil.which("yt-dlp")
    if exe:
        return exe
    local = Path.home() / ".local" / "bin" / "yt-dlp"
    if local.is_file() and os.access(local, os.X_OK):
        return str(local)
    return None


class _HTTPServerLocal(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


MAX_URL_PONTE = 2048
# ID fixo derivado da chave pública `"key"` em `extensao-musica/manifest.json`.
EXTENSAO_ID = "biieimpcignadkogmbpkifjhicondkak"
_SESSAO_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _validar_url_http(url: str) -> str:
    """Aceita apenas URLs http(s) válidas, sem espaços nem caracteres de controle."""
    if not isinstance(url, str):
        raise ValueError("URL inválida")
    u = url.strip()
    if not u or len(u) > MAX_URL_PONTE or any(ord(c) < 32 or c.isspace() for c in u):
        raise ValueError("URL inválida")
    partes = urlsplit(u)
    if partes.scheme not in ("http", "https") or not partes.netloc:
        raise ValueError("URL precisa ser http:// ou https://")
    return u


def _host_base(url: str) -> str:
    """'https://www.GitHub.com/u' -> 'github.com'."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


class PonteMusica:
    """Servidor HTTP mínimo em 127.0.0.1 para a extensão local do Chrome:
    - reutilizar a aba do YouTube Music ao trocar de música;
    - abrir URLs de comandos/pesquisas e fechar apenas abas abertas pelo próprio Jarvis.
    """

    def __init__(
        self,
        porta: int = PORTA_PONTE,
        espera_poll_s: float = 20.0,
        espera_ack_s: float = 1.0,
        extensao_id: str = EXTENSAO_ID,
    ):
        self._espera_poll_s = float(espera_poll_s)
        self._espera_ack_s = float(espera_ack_s)
        self.extensao_id = extensao_id
        self._origem_esperada = f"chrome-extension://{extensao_id}"
        self._envio_lock = threading.Lock()
        self._cond = threading.Condition()
        self._seq = 0
        self._seq_pendente: int | None = None
        self._ordem: dict | None = None
        self._ordem_expira_mono = 0.0
        self._ack_por_seq: dict[int, dict] = {}
        self._ouvintes = 0
        self._ultimo_contato = 0.0
        self._sessao_ext: str | None = None
        self._parando = False
        # (chave, tab_id, host_base, rotulo) em ordem de abertura
        self._abas: list[tuple[str, int, str, str]] = []

        dono = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):  # silencioso (nunca loga vídeo/música/URL)
                return

            def _host_ok(self) -> bool:
                host = (self.headers.get("Host") or "").strip().lower()
                return host in (f"127.0.0.1:{dono.porta}", f"localhost:{dono.porta}")

            def _origem_ok(self) -> bool:
                origin = self.headers.get("Origin")
                return origin == dono._origem_esperada

            def _autorizado(self) -> bool:
                if not self._host_ok():
                    self._responder(403, {"erro": "host recusado"}, cors=False)
                    return False
                if not self._origem_ok():
                    self._responder(403, {"erro": "origem recusada"}, cors=False)
                    return False
                return True

            def _responder(
                self,
                codigo: int,
                dados: dict | None = None,
                *,
                cors: bool = True,
                headers_extra: dict[str, str] | None = None,
            ) -> None:
                corpo = b"" if dados is None else json.dumps(dados).encode("utf-8")
                try:
                    self.send_response(codigo)
                    if dados is not None:
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                    if cors:
                        self.send_header("Access-Control-Allow-Origin", dono._origem_esperada)
                        self.send_header("Vary", "Origin")
                    if headers_extra:
                        for k, v in headers_extra.items():
                            self.send_header(k, v)
                    self.send_header("Content-Length", str(len(corpo)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    if corpo:
                        self.wfile.write(corpo)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_OPTIONS(self) -> None:
                if not self._autorizado():
                    return
                self._responder(
                    204,
                    headers_extra={
                        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                        "Access-Control-Allow-Headers": "Content-Type",
                    },
                )

            def _tratar_esperar(self, ultimo: int, sessao: str) -> None:
                if sessao and not _SESSAO_RE.fullmatch(sessao):
                    self._responder(400, {"erro": "sessao inválida"})
                    return
                with dono._cond:
                    if sessao:
                        if dono._sessao_ext is not None and sessao != dono._sessao_ext:
                            dono._abas.clear()
                        dono._sessao_ext = sessao
                    if ultimo > dono._seq:
                        ultimo = 0  # servidor reiniciou com seq menor que o último visto pela extensão
                    dono._ouvintes += 1
                    dono._ultimo_contato = time.monotonic()
                    dono._cond.notify_all()
                    try:
                        if dono._seq <= ultimo and not dono._parando:
                            dono._cond.wait(timeout=dono._espera_poll_s)
                        if dono._parando:
                            self._responder(503, {"erro": "encerrando"})
                            return
                        if (dono._ordem is not None
                                and dono._seq_pendente == dono._seq
                                and dono._seq > ultimo
                                and time.monotonic() < dono._ordem_expira_mono):
                            self._responder(200, dict(dono._ordem))
                            return
                    finally:
                        dono._ouvintes -= 1
                        dono._ultimo_contato = time.monotonic()
                self._responder(204)

            def _ler_json_post(self) -> dict | None:
                ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype != "application/json":
                    self._responder(415, {"erro": "Content-Type deve ser application/json"})
                    return None
                try:
                    tam = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    self._responder(400, {"erro": "corpo inválido"})
                    return None
                if tam <= 0 or tam > 4096:
                    self._responder(400, {"erro": "corpo inválido"})
                    return None
                try:
                    dados = json.loads(self.rfile.read(tam).decode("utf-8"))
                except ValueError:
                    self._responder(400, {"erro": "JSON inválido"})
                    return None
                if not isinstance(dados, dict):
                    self._responder(400, {"erro": "JSON inválido"})
                    return None
                return dados

            def do_GET(self) -> None:
                if not self._autorizado():
                    return
                partes = urlsplit(self.path)
                if partes.path == "/health":
                    with dono._cond:
                        self._responder(200, {"ok": True, "ouvintes": dono._ouvintes})
                    return
                if partes.path != "/esperar":
                    self._responder(404, {"erro": "rota desconhecida"})
                    return
                qs = parse_qs(partes.query)
                try:
                    ultimo = int((qs.get("ultimo") or ["0"])[0])
                except ValueError:
                    ultimo = 0
                sessao = (qs.get("sessao") or [""])[0]
                self._tratar_esperar(ultimo, sessao)

            def do_POST(self) -> None:
                if not self._autorizado():
                    return
                rota = urlsplit(self.path).path
                if rota == "/esperar":
                    dados = self._ler_json_post()
                    if dados is None:
                        return
                    ultimo = dados.get("ultimo", 0)
                    if not isinstance(ultimo, int) or isinstance(ultimo, bool):
                        self._responder(400, {"erro": "ultimo inválido"})
                        return
                    sessao = dados.get("sessao", "")
                    if not isinstance(sessao, str):
                        self._responder(400, {"erro": "sessao inválida"})
                        return
                    self._tratar_esperar(ultimo, sessao)
                    return
                if rota != "/ack":
                    self._responder(404, {"erro": "rota desconhecida"})
                    return
                dados = self._ler_json_post()
                if dados is None:
                    return
                seq = dados.get("seq")
                if not isinstance(seq, int) or isinstance(seq, bool):
                    self._responder(400, {"erro": "seq inválido"})
                    return
                with dono._cond:
                    if dono._seq_pendente is None or seq != dono._seq_pendente:
                        self._responder(409, {"erro": "seq não pendente"})
                        return
                    dono._ultimo_contato = time.monotonic()
                    dono._ack_por_seq[seq] = dados
                    dono._seq_pendente = None
                    dono._ordem = None
                    dono._ordem_expira_mono = 0.0
                    dono._cond.notify_all()
                self._responder(200, {"ok": True})

        self._http = _HTTPServerLocal((HOST_PONTE, int(porta)), Handler)
        self.porta = self._http.server_address[1]
        self._thread = threading.Thread(
            target=self._http.serve_forever, name="midia-ponte", daemon=True
        )

    def iniciar(self) -> None:
        self._thread.start()

    def parar(self) -> None:
        with self._cond:
            self._parando = True
            self._seq_pendente = None
            self._ordem = None
            self._ordem_expira_mono = 0.0
            self._cond.notify_all()
        self._http.shutdown()
        self._http.server_close()

    def conectada(self) -> bool:
        """True quando a extensão está ouvindo (ou acabou de responder entre dois polls)."""
        with self._cond:
            if self._parando:
                return False
            if self._ouvintes > 0:
                return True
            return self._ultimo_contato > 0 and (time.monotonic() - self._ultimo_contato) < 1.5

    def _registrar_aba(self, chave: str, tab_id: int, host: str = "", rotulo: str = "") -> None:
        if not isinstance(tab_id, int) or isinstance(tab_id, bool) or tab_id <= 0:
            return
        rot = rotulo or chave
        with self._cond:
            self._abas = [item for item in self._abas if item[1] != tab_id]
            self._abas.append((chave, tab_id, host, rot))

    def _remover_abas_registro(self, ids: set[int]) -> None:
        if not ids:
            return
        with self._cond:
            self._abas = [item for item in self._abas if item[1] not in ids]

    def _enviar(self, ordem: dict) -> dict | None:
        """Envia uma ordem à extensão conectada e devolve o dicionário do /ack (ou None)."""
        with self._envio_lock:
            with self._cond:
                if self._parando:
                    return None
                if self._ouvintes <= 0:
                    # Se a extensão acabou de atender outra ordem, espera brevemente o próximo poll.
                    if self._ultimo_contato > 0 and (time.monotonic() - self._ultimo_contato) < 1.5:
                        self._cond.wait_for(
                            lambda: self._ouvintes > 0 or self._parando,
                            timeout=min(0.25, self._espera_ack_s),
                        )
                    if self._parando or self._ouvintes <= 0:
                        return None
                self._seq += 1
                alvo = self._seq
                self._seq_pendente = alvo
                self._ordem_expira_mono = time.monotonic() + self._espera_ack_s
                self._ordem = {
                    "seq": alvo,
                    "expira_em": round(time.time() + self._espera_ack_s, 3),
                    **ordem,
                }
                self._cond.notify_all()
                try:
                    self._cond.wait_for(
                        lambda: alvo in self._ack_por_seq or self._parando,
                        timeout=self._espera_ack_s,
                    )
                    return self._ack_por_seq.pop(alvo, None)
                finally:
                    # Limpa sempre no fim/timeout: uma ordem expirada nunca é entregue depois.
                    if self._seq_pendente == alvo:
                        self._seq_pendente = None
                        self._ordem = None
                        self._ordem_expira_mono = 0.0

    def abrir(self, video_id: str) -> bool:
        """Entrega `video_id` para a extensão conectada e aguarda confirmação (ack).

        Sem extensão ouvindo, retorna False imediatamente para cair no fallback do navegador.
        """
        if not _VIDEO_ID_RE.fullmatch(video_id):
            raise ValueError("video_id inválido")
        resp = self._enviar({
            "acao": "musica",
            "video_id": video_id,
            "url": f"https://music.youtube.com/watch?v={video_id}",
        })
        if resp is None or resp.get("ok") is False:
            return False
        if resp.get("criada") is True and isinstance(resp.get("tab_id"), int):
            self._registrar_aba("youtube_music", resp["tab_id"], "music.youtube.com", "o YouTube Music")
        return True

    def abrir_url(self, url: str, chave: str = "aba", rotulo: str = "") -> bool:
        """Abre uma URL http(s) em nova aba pela extensão e registra o `tab_id` sob `chave`."""
        url_ok = _validar_url_http(url)
        resp = self._enviar({"acao": "abrir_url", "url": url_ok})
        if resp is None or resp.get("ok") is False:
            return False
        tab_id = resp.get("tab_id")
        if isinstance(tab_id, int) and not isinstance(tab_id, bool) and tab_id > 0:
            self._registrar_aba(chave, tab_id, _host_base(url_ok), rotulo or chave)
        return True

    def _candidatas(self, chave: str) -> list[tuple[int, str, str]]:
        """Devolve [(tab_id, host_base, rotulo), ...] registradas para `chave`."""
        with self._cond:
            if chave == "_todas":
                return [(tid, host, rot) for _, tid, host, rot in self._abas]
            if chave == "_ultima":
                return [(tid, host, rot) for _, tid, host, rot in reversed(self._abas)]
            return [(tid, host, rot) for k, tid, host, rot in self._abas if k == chave]

    def abas_ativas(self, chave: str) -> list[tuple[int, str]]:
        """Consulta na extensão quais abas abertas pelo Jarvis para `chave` continuam no mesmo site.

        Devolve `[(tab_id, rotulo), ...]`. Para `'_ultima'`, devolve no máximo a mais recente ativa.
        """
        cand = self._candidatas(chave)
        if not cand:
            return []
        resp = self._enviar({
            "acao": "verificar_abas",
            "abas": [{"id": tid, "host": host} for tid, host, _ in cand],
        })
        if resp is None or not isinstance(resp.get("ativas"), list):
            return []
        ativas_set = {x for x in resp["ativas"] if isinstance(x, int) and not isinstance(x, bool)}
        self._remover_abas_registro({tid for tid, _, _ in cand} - ativas_set)
        ativas = [(tid, rot) for tid, _, rot in cand if tid in ativas_set]
        if chave == "_ultima":
            return ativas[:1]
        return ativas

    def fechar_abas_ids(self, tab_ids: Iterable[int]) -> bool:
        """Fecha na extensão exatamente os `tab_ids` fornecidos (desde que ainda rastreados)."""
        alvos_ordem = [x for x in tab_ids if isinstance(x, int) and not isinstance(x, bool) and x > 0]
        if not alvos_ordem:
            return False
        with self._cond:
            por_id = {tid: host for _, tid, host, _ in self._abas}
        itens = [{"id": tid, "host": por_id[tid]} for tid in alvos_ordem if tid in por_id]
        if not itens:
            return False
        resp = self._enviar({"acao": "fechar_abas", "abas": itens})
        if resp is None:
            return False
        removidas = {
            x for x in (resp.get("removidas") or [])
            if isinstance(x, int) and not isinstance(x, bool)
        }
        if removidas:
            self._remover_abas_registro(removidas)
        if "fechadas" in resp:
            return (isinstance(resp["fechadas"], int)
                    and not isinstance(resp["fechadas"], bool)
                    and resp["fechadas"] > 0)
        return resp.get("ok") is True

    def fechar_abas(self, chave: str) -> bool:
        """Fecha na extensão apenas as abas ainda abertas pelo Jarvis para `chave`."""
        ativos = self.abas_ativas(chave)
        if not ativos:
            return False
        return self.fechar_abas_ids([tid for tid, _ in ativos])


_PONTE: PonteMusica | None = None


def ponte_ativa() -> PonteMusica | None:
    """Retorna a instância ativa da ponte da extensão (ou None fora do modo escuta)."""
    return _PONTE


def iniciar_ponte(porta: int = PORTA_PONTE) -> PonteMusica | None:
    """Inicia o servidor local da extensão (127.0.0.1); se a porta falhar, segue sem ela."""
    global _PONTE
    if _PONTE is not None:
        return _PONTE
    try:
        p = PonteMusica(porta=porta)
        p.iniciar()
    except OSError as e:
        print(f"  ⚠ ponte da extensão de música indisponível: {e}")
        return None
    _PONTE = p
    return p


def parar_ponte() -> None:
    global _PONTE
    p, _PONTE = _PONTE, None
    if p is not None:
        p.parar()


def tocar_musica(
    cfg: dict,
    consulta: str,
    executar_cmd: Callable[[Comando], None] = executar_comando,
    ponte: PonteMusica | None = None,
) -> str:
    """Busca o 1º resultado no YouTube via yt-dlp e abre tocando no YouTube Music.

    Se a extensão local estiver conectada na ponte, reutiliza a aba do YouTube Music
    sem criar uma aba nova; senão abre pelo comando de [pesquisa] cmd.
    """
    termo = consulta.strip()[:MAX_MUSICA]
    if not termo:
        return "Não entendi qual música tocar, senhor."
    exe = _achar_yt_dlp()
    if exe is None:
        return "Não encontrei o yt-dlp instalado, senhor."
    try:
        r = subprocess.run(
            [exe, "--flat-playlist", "--no-warnings", "--print", "id", "--", f"ytsearch1:{termo}"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT_BUSCA_S,
            check=False,
        )
    except FileNotFoundError:
        return "Não encontrei o yt-dlp instalado, senhor."
    except subprocess.TimeoutExpired:
        return "A busca da música demorou demais, senhor."
    except OSError:
        return "Não consegui buscar essa música agora, senhor."

    if r.returncode != 0:
        return "Não encontrei essa música, senhor."

    video_id = next(
        (linha.strip() for linha in (r.stdout or "").splitlines() if _VIDEO_ID_RE.fullmatch(linha.strip())),
        None,
    )
    if video_id is None:
        return "Não encontrei essa música, senhor."

    resposta = f"Tocando {termo}, senhor."
    ponte_ativa = ponte if ponte is not None else _PONTE
    if ponte_ativa is not None and ponte_ativa.abrir(video_id):
        return resposta

    argv = cfg.get("pesquisa", {}).get("cmd", ["xdg-open"])
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        return "Não consegui abrir a música, senhor."
    url = f"https://music.youtube.com/watch?v={video_id}"
    try:
        executar_cmd(Comando("midia_tocar", (*argv, url), resposta))
    except (RuntimeError, OSError):
        return "Não consegui abrir a música, senhor."
    return resposta


# ---------------------------------------------------------------------------
# Volume da música/player via PipeWire (pw-dump + wpctl), sem tocar no sistema
# ---------------------------------------------------------------------------

_ALVO_VOL_MIDIA = (
    r"(?:(?:da|a|na)\s+musica|(?:do|no|o)\s+(?:youtube music|yt music|youtube|spotify|player|chrome|video|vlc))"
)
_DICAS_APP = {
    "chrome": "chrome",
    "spotify": "spotify",
    "vlc": "vlc",
}
_IGNORAR_STREAMS = ("pw-play", "aplay", "paplay", "piper", "speech-dispatcher", "python")
_APPS_MIDIA = ("chrome", "chromium", "firefox", "brave", "spotify", "vlc", "mpv", "rhythmbox")

_VOL_EXTRAIR_NIVEL = re.compile(
    r"(?:para|pra|em|no|a)\s+(\d{1,3})\s*(?:%|por cento)?\b"
)
_VOL_CONSULTAR = re.compile(
    "^" + _MULETAS_TOCAR +
    r"(?:(?:qual|quanto|como)(?:\s+(?:e|esta|ta))?\s+(?:o\s+)?volume|volume)\s+"
    r"(?P<alvo>" + _ALVO_VOL_MIDIA + r")\b"
)
_VOL_DEFINIR = re.compile(
    "^" + _MULETAS_TOCAR +
    r"(?:(?:coloca|coloque|colocar|bota|bote|botar|poe|ponha|deixa|deixe|deixar|define|defina|definir|"
    r"ajusta|ajuste|ajustar|muda|mude|mudar|aumenta|aumente|aumentar|sobe|subir|"
    r"diminui|diminua|diminuir|abaixa|abaixe|abaixar|baixa|baixe|baixar)\s+)?"
    r"(?:(?:o\s+)?volume\s+)?"
    r"(?P<alvo>" + _ALVO_VOL_MIDIA + r")\s+"
    r"(?:para|pra|em|no|a)\s+(?P<nivel>\d{1,3})(?:\s*(?:%|por cento))?\b"
)
_VOL_AUMENTAR = re.compile(
    "^" + _MULETAS_TOCAR +
    r"(?:aumenta|aumente|aumentar|sobe|subir)\s+(?:(?:o\s+)?volume\s+)?(?P<alvo>" + _ALVO_VOL_MIDIA + r")\b"
)
_VOL_DIMINUIR = re.compile(
    "^" + _MULETAS_TOCAR +
    r"(?:diminui|diminua|diminuir|abaixa|abaixe|abaixar|baixa|baixe|baixar)\s+"
    r"(?:(?:o\s+)?volume\s+)?(?P<alvo>" + _ALVO_VOL_MIDIA + r")\b"
)
_VOL_MUDO = re.compile(
    "^" + _MULETAS_TOCAR +
    r"(?:(?:muta|mute|mutar|silencia|silencie|silenciar)\s+(?P<alvo1>" + _ALVO_VOL_MIDIA + r")"
    r"|(?:coloca|coloque|bota|bote|deixa|deixe|poe)\s+(?P<alvo2>" + _ALVO_VOL_MIDIA + r")\s+no\s+mudo)\b"
)
_VOL_DESMUTAR = re.compile(
    "^" + _MULETAS_TOCAR +
    r"(?:(?:desmuta|desmute|desmutar)\s+(?P<alvo1>" + _ALVO_VOL_MIDIA + r")"
    r"|(?:tira|tire|tirar)\s+(?P<alvo2>" + _ALVO_VOL_MIDIA + r")\s+do\s+mudo)\b"
)


def _dica_de_alvo(alvo: str) -> str | None:
    for chave, dica in _DICAS_APP.items():
        if chave in alvo:
            return dica
    return None


def _normalizar_numeros(texto: str) -> str:
    palavras = texto.split()
    return " ".join(acoes._numeros_por_extenso(palavras))


def pedido_volume(texto: str) -> tuple[str, int | None, str | None] | None:
    """Reconhece pedidos explícitos de volume da música/player (nunca volume geral).

    Retorna (acao, nivel, dica_app) ou None.
    """
    base = re.sub(r"[^\w\s%]", " ", _sem_acentos(texto))
    base = re.sub(r"\s+", " ", base).strip()
    if not base:
        return None
    base_num = _normalizar_numeros(base)

    # Consulta roda mesmo com "não sei qual o volume da música" (só leitura).
    m = _VOL_CONSULTAR.match(base_num)
    if m and not _VOL_EXTRAIR_NIVEL.search(base_num[m.end():]):
        return "consultar", None, _dica_de_alvo(m.group("alvo"))

    if _NEGACAO_INICIO.match(base_num) or (_NEGACOES & set(base_num.split())):
        return None

    m = _VOL_DEFINIR.match(base_num)
    if m:
        return "definir", int(m.group("nivel")), _dica_de_alvo(m.group("alvo"))
    m = _VOL_DESMUTAR.match(base_num)
    if m:
        alvo = m.group("alvo1") or m.group("alvo2") or ""
        return "tirar_mudo", None, _dica_de_alvo(alvo)
    m = _VOL_MUDO.match(base_num)
    if m:
        alvo = m.group("alvo1") or m.group("alvo2") or ""
        return "mudo", None, _dica_de_alvo(alvo)
    m = _VOL_AUMENTAR.match(base_num)
    if m:
        return "aumentar", None, _dica_de_alvo(m.group("alvo"))
    m = _VOL_DIMINUIR.match(base_num)
    if m:
        return "diminuir", None, _dica_de_alvo(m.group("alvo"))
    return None


def _player_ativo_hint() -> str | None:
    exe = shutil.which("playerctl")
    if not exe:
        return None
    try:
        alvo, _ = _escolher_player(exe)
    except (OSError, subprocess.SubprocessError):
        return None
    if not alvo:
        return None
    nome = alvo.split(".", 1)[0].lower()
    if "chrom" in nome:
        return "chrome"
    return nome


def _streams_audio() -> list[tuple[int, str, str]]:
    """Retorna [(node_id, state, texto_identificador)] dos streams de saída do PipeWire."""
    exe = shutil.which("pw-dump")
    if exe is None:
        raise RuntimeError("pw-dump não encontrado")
    r = _rodar([exe])
    if r.returncode != 0:
        raise RuntimeError("pw-dump falhou")
    objetos = json.loads(r.stdout or "[]")
    saida: list[tuple[int, str, str]] = []
    for o in objetos:
        info = o.get("info") or {}
        props = info.get("props") or {}
        if props.get("media.class") != "Stream/Output/Audio":
            continue
        nid = o.get("id")
        if not isinstance(nid, int):
            continue
        ident = " ".join(
            str(props.get(k) or "") for k in ("application.name", "application.process.binary", "node.name")
        ).lower()
        if any(ign in ident for ign in _IGNORAR_STREAMS):
            continue
        estado = str(info.get("state") or "").lower()
        saida.append((nid, estado, ident))
    return saida


def _escolher_stream(dica_app: str | None = None) -> int | None:
    streams = _streams_audio()
    if not streams:
        return None
    if dica_app:
        combinados = [s for s in streams if dica_app in s[2]]
        if not combinados:
            return None
        rodando = [s for s in combinados if s[1] == "running"]
        return (rodando or combinados)[0][0]

    ativo = _player_ativo_hint()
    if ativo:
        combinados = [s for s in streams if ativo in s[2]]
        if combinados:
            rodando = [s for s in combinados if s[1] == "running"]
            return (rodando or combinados)[0][0]

    rodando = [s for s in streams if s[1] == "running"]
    if rodando:
        midia_rodando = [s for s in rodando if any(a in s[2] for a in _APPS_MIDIA)]
        return (midia_rodando or rodando)[0][0]
    midia_aberta = [s for s in streams if any(a in s[2] for a in _APPS_MIDIA)]
    return (midia_aberta or streams)[0][0]


def _wpctl(*args: str) -> str:
    exe = shutil.which("wpctl")
    if exe is None:
        raise RuntimeError("wpctl não encontrado")
    r = _rodar([exe, *args])
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "wpctl falhou")
    return r.stdout or ""


def _ler_volume_stream(stream_id: int) -> tuple[int, bool]:
    saida = _wpctl("get-volume", str(stream_id))
    m = re.search(r"Volume:\s*([\d.]+)", saida)
    if not m:
        raise RuntimeError("volume ilegível")
    return round(float(m.group(1)) * 100), "[MUTED]" in saida


def executar_volume(acao: str, nivel: int | None = None, dica_app: str | None = None) -> str:
    """Ajusta ou consulta o volume do stream de áudio do player, sem tocar no sistema."""
    try:
        stream_id = _escolher_stream(dica_app)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
        return "Não consegui acessar o áudio da mídia agora, senhor."

    if stream_id is None:
        if dica_app:
            return f"Não encontrei o áudio do {dica_app} aberto, senhor."
        return "Nenhum player com áudio ativo, senhor."

    try:
        if acao == "consultar":
            atual, mudo = _ler_volume_stream(stream_id)
            return f"O volume da música está em {atual} por cento{', no mudo' if mudo else ''}, senhor."
        if acao == "mudo":
            _wpctl("set-mute", str(stream_id), "1")
            return "Música no mudo, senhor."
        if acao == "tirar_mudo":
            _wpctl("set-mute", str(stream_id), "0")
            return "Som da música ligado, senhor."
        if acao == "definir":
            if nivel is None:
                return "Não entendi o nível do volume da música, senhor."
            pedido = int(nivel)
        elif acao in ("aumentar", "diminuir"):
            atual, _ = _ler_volume_stream(stream_id)
            pedido = atual + (PASSO_VOLUME if acao == "aumentar" else -PASSO_VOLUME)
        else:
            raise ValueError(f"ação de volume de mídia desconhecida: {acao!r}")

        alvo = max(0, min(MAX_VOLUME, pedido))
        _wpctl("set-mute", str(stream_id), "0")
        _wpctl("set-volume", str(stream_id), f"{alvo / 100:.2f}")
        if pedido > MAX_VOLUME:
            return f"O limite da música é {MAX_VOLUME} por cento. Volume da música em {alvo} por cento, senhor."
        return f"Volume da música em {alvo} por cento, senhor."
    except subprocess.TimeoutExpired:
        return "O controle de áudio não respondeu a tempo, senhor."
    except (RuntimeError, OSError, ValueError):
        return "Não consegui ajustar o volume da música agora, senhor."
