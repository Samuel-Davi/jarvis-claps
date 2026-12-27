"""Cliente do OpenJarvis (só 127.0.0.1), Claude/Gemini/Routinely criados em main e o STT.

Donas únicas das globais _TRANSCRITOR, _ROUTINELY, _NUVEM, _CLAUDE, _PROVEDOR, _SO_NUVEM e
_ULTIMO_LLM: fora daqui, leia e escreva sempre `cliente_llm.X` (nunca importe o valor por nome,
que copia)."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Generator, Iterator

from jarvis_claps.llm import llm_nuvem
from jarvis_claps.caminhos import RAIZ
from jarvis_claps.configuracao import HOST, _HTTP
from jarvis_claps.sessao.regras import _FIM_DE_FRASE, com_data


# ---------------------------------------------------------------------------
# Cliente HTTP (só 127.0.0.1)
# ---------------------------------------------------------------------------

def _url(cfg: dict, caminho: str) -> str:
    return f"http://{HOST}:{cfg['servidor']['porta']}{caminho}"


def _requisitar(req: urllib.request.Request, timeout: float) -> dict:
    try:
        with _HTTP.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        corpo = e.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"HTTP {e.code} em {req.full_url}: {corpo}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise RuntimeError(f"Sem resposta de {req.full_url}: {e}") from None
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise RuntimeError(f"Resposta que não é JSON válido de {req.full_url}: {e}") from None


PROVEDORES = ("claude", "gemini", "local")
_TRANSCRITOR = None  # TranscritorLocal, carregado em main() quando [stt] backend = "local"
_ROUTINELY = None  # routinely.ClienteRoutinely, criado em main() com [routinely] ativo e o .env
_NUVEM = None  # llm_nuvem.Gemini, criado em main() com [llm_nuvem] ativo e a chave no .env
_CLAUDE = None  # claude_cli.ClaudeCLI, criado em main() com [llm_claude] ativo e o binário
_PROVEDOR = "gemini"  # quem responde a conversa: "claude", "gemini" ou "local"
_SO_NUVEM = False  # --so-nuvem / JARVIS_SO_NUVEM=1: sem GPU e sem cair para o LLM local


def definir_provedor(nome: str) -> bool:
    """Troca o provedor da conversa; devolve False sem mudar nada se indisponível."""
    global _PROVEDOR
    if nome not in PROVEDORES:
        return False
    if nome == "claude" and (_CLAUDE is None or not _CLAUDE.disponivel()):
        return False
    if nome == "gemini" and _NUVEM is None:
        return False
    if nome == "local" and _SO_NUVEM:
        return False
    anterior = _PROVEDOR
    _PROVEDOR = nome
    if anterior == "claude" and nome != "claude":
        encerrar_claude()
    return True


def aquecer_claude() -> None:
    """Marca a sessão aberta e abre a reserva do Claude quando ele é o provedor ativo."""
    if _PROVEDOR == "claude" and _CLAUDE is not None:
        _CLAUDE.aquecer()


def encerrar_claude() -> None:
    """Encerra o processo de reserva do Claude (seguro quando _CLAUDE é None)."""
    if _CLAUDE is not None:
        _CLAUDE.encerrar()


def aplicar_so_nuvem(cfg: dict) -> dict:
    """Modo só nuvem: o LLM é só o Gemini (sem reserva local, nada carregado no Ollama) e o
    Whisper roda na CPU com o modelo de [stt] reserva. Devolve uma cópia; o config.toml não muda."""
    st = dict(cfg.get("stt", {}))
    r = st.get("reserva") or {}
    st.update(modelo=r.get("modelo", "small"), device="cpu",
              compute_type=r.get("compute_type", "int8"), reserva=None)
    nuvem = {**cfg.get("llm_nuvem", {}), "ativo": True, "estrategia": "nuvem_primeiro",
             "pre_carregar_local": False}
    return {**cfg, "stt": st, "llm_nuvem": nuvem}


_ULTIMO_LLM = ""  # quem respondeu o último conversar(): "claude", "nuvem" ou "local" (só para o -v)


def transcrever(cfg: dict, wav: bytes) -> dict:
    """Whisper local (se carregado) ou a rota /v1/speech/transcribe do servidor."""
    if _TRANSCRITOR is not None:
        return _TRANSCRITOR.transcrever(wav)
    return transcrever_servidor(cfg, wav)


def transcrever_servidor(cfg: dict, wav: bytes) -> dict:
    """POST multipart: campo `file` (obrigatório) e `language` (opcional)."""
    fronteira = uuid.uuid4().hex
    partes = [
        f"--{fronteira}\r\n"
        'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
        "Content-Type: audio/wav\r\n\r\n".encode() + wav + b"\r\n"
    ]
    idioma = cfg.get("stt", {}).get("idioma", cfg["servidor"].get("idioma", ""))
    if idioma:
        partes.append(
            f'--{fronteira}\r\nContent-Disposition: form-data; name="language"\r\n\r\n'
            f"{idioma}\r\n".encode()
        )
    corpo = b"".join(partes) + f"--{fronteira}--\r\n".encode()
    req = urllib.request.Request(
        _url(cfg, "/v1/speech/transcribe"), data=corpo, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={fronteira}"},
    )
    return _requisitar(req, cfg["servidor"]["timeout_transcricao_s"])


class SemLLM(RuntimeError):
    """Nem a nuvem nem o LLM local responderam: a sessão avisa e segue aberta."""


_MAX_CHARS_SEM_PONTO = 120


def _montar_pedido(cfg: dict, texto: str, mensagens: list[dict] | None) -> tuple[list[dict], dict]:
    s = cfg["servidor"]
    if mensagens is None:
        mensagens = []
        if s.get("system_prompt", "").strip():
            mensagens.append({"role": "system", "content": s["system_prompt"].strip()})
        mensagens.append({"role": "user", "content": com_data(cfg, texto)})
    payload = {
        "model": s["modelo"],
        "messages": mensagens,
        "max_tokens": s.get("max_tokens", 512),
        "stream": False,
    }
    return mensagens, payload


def _extrair_frases(buf: str) -> tuple[list[str], str]:
    """Corta frases completas em `_FIM_DE_FRASE` ou após `_MAX_CHARS_SEM_PONTO` sem ponto."""
    frases: list[str] = []
    partes = _FIM_DE_FRASE.split(buf)
    if len(partes) > 1:
        for p in partes[:-1]:
            p = p.strip()
            if p:
                frases.append(p)
        buf = partes[-1]
    buf = buf.lstrip()
    while len(buf) >= _MAX_CHARS_SEM_PONTO:
        corte = max(buf.rfind(" ", 0, _MAX_CHARS_SEM_PONTO + 1),
                    buf.rfind("\n", 0, _MAX_CHARS_SEM_PONTO + 1))
        if corte <= 0:
            corte = _MAX_CHARS_SEM_PONTO
        p = buf[:corte].strip()
        buf = buf[corte:].lstrip()
        if p:
            frases.append(p)
    return frases, buf


def _stream_de(cliente, nome: str, payload: dict) -> Generator[str, None, bool]:
    """Consome `cliente.pedir_stream` emitindo frases completas; fecha a conexão no finally.

    Devolve True se chegou ao menos um pedaço útil (mesmo que o stream corte no meio);
    devolve False se falhou ou terminou vazio antes do 1º pedaço.
    """
    global _ULTIMO_LLM
    recebeu = False
    buf = ""
    stream = None
    try:
        stream = cliente.pedir_stream(payload)
        for pedaco in stream:
            if not recebeu and not pedaco.strip():
                continue
            if not recebeu:
                recebeu = True
                _ULTIMO_LLM = nome
            buf += pedaco
            frases, buf = _extrair_frases(buf)
            for frase in frases:
                yield frase
    except llm_nuvem.SemNuvem:
        return recebeu  # depois do 1º pedaço: descarta frase parcial pendente
    finally:
        if stream is not None and hasattr(stream, "close"):
            stream.close()
    if recebeu and buf.strip():
        yield buf.strip()
    return recebeu


def conversar(cfg: dict, texto: str, mensagens: list[dict] | None = None,
              ferramentas: list[dict] | None = None, so_local: bool = False,
              motivos: frozenset[str] = frozenset()) -> "str | dict":
    """Sem `mensagens`, envia system_prompt + texto; o modo sessão passa o histórico pronto.

    Com `ferramentas` (formato OpenAI), devolve {"content": ..., "tool_calls": [...]}: o
    OpenJarvis repassa as tools ao modelo e devolve a escolha sem executar nada
    (server/routes.py, caminho com request_body.tools). Sem elas, devolve o texto.
    Com `_PROVEDOR == "claude"` (e sem ferramentas), tenta o Claude primeiro; se falhar, cai no
    Gemini e depois no local. `so_local` (ou `_PROVEDOR == "local"`) pula toda a nuvem."""
    global _ULTIMO_LLM
    so_local = so_local or _PROVEDOR == "local"
    s = cfg["servidor"]
    mensagens, payload = _montar_pedido(cfg, texto, mensagens)
    if ferramentas:
        payload["tools"] = ferramentas
    if (not so_local and not ferramentas and _PROVEDOR == "claude"
            and _CLAUDE is not None and _CLAUDE.disponivel()):
        frases = list(_stream_de(_CLAUDE, "claude", payload))
        if frases:
            return " ".join(frases)
    msg = None
    if not so_local and _NUVEM is not None and _NUVEM.deve_usar(mensagens, ferramentas, motivos):
        try:
            msg, _ULTIMO_LLM = _NUVEM.pedir(payload), "nuvem"
        except llm_nuvem.SemNuvem:
            pass
    resp: object = msg
    if msg is None and _SO_NUVEM and not so_local:
        # Sem a reserva local: o Ollama carregaria o modelo na GPU.
        raise SemLLM("a nuvem não respondeu e o modo só nuvem desliga o LLM local")
    try:
        if msg is None:
            req = urllib.request.Request(
                _url(cfg, "/v1/chat/completions"), data=json.dumps(payload).encode(),
                method="POST", headers={"Content-Type": "application/json"},
            )
            try:
                resp = _requisitar(req, s["timeout_chat_s"])
                msg, _ULTIMO_LLM = resp["choices"][0]["message"], "local"
            except RuntimeError as e:
                # Local fora do ar: tenta a nuvem de novo se a pausa dela foi só por falha
                # passageira e há cota (pode_retentar); senão, ninguém respondeu.
                if so_local or _NUVEM is None or not _NUVEM.pode_retentar():
                    raise SemLLM(f"nenhum LLM respondeu (local: {e})") from None
                try:
                    msg, _ULTIMO_LLM = _NUVEM.pedir(payload), "nuvem"
                except llm_nuvem.SemNuvem:
                    raise SemLLM(f"nenhum LLM respondeu (local: {e})") from None
                resp = msg
        if ferramentas:
            return {"content": msg.get("content") or "", "tool_calls": msg.get("tool_calls") or []}
        return msg["content"] or ""
    except (KeyError, IndexError, TypeError, AttributeError):
        raise RuntimeError(f"Resposta inesperada do chat: {str(resp)[:300]}") from None


def conversar_stream(cfg: dict, texto: str, mensagens: list[dict] | None = None,
                     so_local: bool = False,
                     motivos: frozenset[str] = frozenset()) -> Iterator[str]:
    """Gera frases completas da resposta (sem ferramentas), seguindo `_PROVEDOR`.

    Falha ou stream vazio antes do 1º pedaço cai para o próximo provedor (Claude -> Gemini ->
    local) ou levanta SemLLM com _SO_NUVEM. Falha depois do 1º pedaço encerra normalmente
    descartando a frase parcial pendente.
    """
    so_local = so_local or _PROVEDOR == "local"
    mensagens, payload = _montar_pedido(cfg, texto, mensagens)
    if not so_local and _PROVEDOR == "claude" and _CLAUDE is not None and _CLAUDE.disponivel():
        if (yield from _stream_de(_CLAUDE, "claude", payload)):
            return
    if not so_local and _NUVEM is not None and _NUVEM.deve_usar(mensagens, None, motivos):
        if (yield from _stream_de(_NUVEM, "nuvem", payload)):
            return
    if _SO_NUVEM and not so_local:
        raise SemLLM("a nuvem não respondeu e o modo só nuvem desliga o LLM local")
    try:
        resp = conversar(cfg, texto, mensagens=mensagens, so_local=True, motivos=motivos)
    except SemLLM:
        if so_local or _NUVEM is None or not _NUVEM.pode_retentar():
            raise
        if not (yield from _stream_de(_NUVEM, "nuvem", payload)):
            raise
        return
    frases, resto = _extrair_frases(resp if isinstance(resp, str) else "")
    for frase in frases:
        yield frase
    if resto.strip():
        yield resto.strip()


def testar_servidor(cfg: dict) -> bool:
    ok = True
    for caminho in ("/health", "/v1/speech/health"):
        req = urllib.request.Request(_url(cfg, caminho))
        try:
            print(f"  GET {caminho}: {_requisitar(req, 5)}")
        except RuntimeError as e:
            print(f"  GET {caminho}: FALHOU — {e}")
            ok = False
    return ok


def carregar_stt(cfg: dict, verboso: bool) -> None:
    """Carrega o Whisper local uma vez; se falhar, segue com o servidor."""
    global _TRANSCRITOR
    if cfg.get("stt", {}).get("backend", "servidor") != "local":
        if verboso:
            print("  STT: servidor (/v1/speech/transcribe)")
        return
    from jarvis_claps.audio.stt_local import TranscritorLocal
    pre_carregar = (_PROVEDOR == "local" or _NUVEM is None
                    or cfg.get("llm_nuvem", {}).get("pre_carregar_local", True))
    if cfg["stt"].get("device", "cpu") == "cuda" and pre_carregar:
        # O LLM vai para a GPU antes do Whisper: se o Whisper ocupar a memória primeiro, o
        # Ollama põe parte do LLM na CPU (medido: ~21%, metade da velocidade).
        t0 = time.monotonic()
        try:
            conversar(cfg, "Responda só: ok.", so_local=True)
            if verboso:
                print(f"  LLM carregado antes do STT na GPU em {time.monotonic() - t0:.1f}s")
        except (RuntimeError, OSError) as e:
            print(f"  ⚠ não consegui carregar o LLM antes do STT: {e}")
    try:
        _TRANSCRITOR = TranscritorLocal(cfg, RAIZ, verboso)
    except RuntimeError as e:
        print(f"⚠ STT local indisponível: {e}. Usando o servidor.")


def _stt_em_cpu() -> bool:
    """True se o TranscritorLocal estiver rodando na CPU (ex.: caiu para a reserva)."""
    atual = getattr(_TRANSCRITOR, "atual", None)
    return bool(atual and len(atual) >= 2 and atual[1] == "cpu")
