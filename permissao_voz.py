"""Permissão por voz (Fase 2): fala o pedido pendente do Claude Code, ouve e responde allow/deny/ask."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if str(Path(__file__).resolve().parent) not in sys.path:  # módulos irmãos, mesmo com python -I
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import pc  # noqa: E402
import permissoes  # noqa: E402
from cliente_llm import transcrever  # noqa: E402
from microfone import gravar_fala, tocar_bipe  # noqa: E402
from sessao import FiltroTranscricao  # noqa: E402

if TYPE_CHECKING:  # só a anotação de atender_permissao
    import mcp_voz


CONFIRMACAO_PERMISSAO = {"allow": "Aprovado, senhor.", "deny": "Negado, senhor.",
                         "ask": "Deixei para confirmar na tela, senhor."}
PERMISSAO_EXPIROU = "O pedido expirou; ficou na tela, senhor."
MIN_APOS_BIPE_PERMISSAO_S = 0.8  # o eco do "Aprova?" não pode virar resposta


def voz_local(voz):
    """A voz local (Piper) de uma VozComReserva; a própria voz nos outros casos."""
    return getattr(voz, "local", None) or voz


def voz_permissao(voz, pcfg: dict | None):
    """A voz das frases de permissão (pedido, confirmações, "expirou"). Padrão: a local,
    para o comando não ir à nuvem. Com [permissoes] voz_nuvem = true, a voz normal (Fish
    com reserva local): o texto do comando vai ao Fish Audio, por escolha do usuário."""
    return voz if pcfg and pcfg.get("voz_nuvem") is True else voz_local(voz)


def _ouvir_apos_fala(cfg: dict, mic) -> None:
    """Depois de o Jarvis falar: toca o bipe e aceita só o que vier `minimo` s depois dele
    (maior entre eco_s, descartar_apos_bipe_s e MIN_APOS_BIPE_PERMISSAO_S).

    EscutaContinua (sessão): já está muda; bipe e ouvir(agora + mínimo). Microfone cru
    (modo_escuta): o pipe acumulou a própria fala; reabre, descarta o transitório, toca o
    bipe e descarta pelo relógio de amostras (como posicionar_apos_bipe)."""
    g = cfg["gravacao"]
    eco = float(cfg.get("sessao", {}).get("eco_s", 0.4))
    minimo = max(eco, float(g["descartar_apos_bipe_s"]), MIN_APOS_BIPE_PERMISSAO_S)
    if hasattr(mic, "ouvir"):
        tocar_bipe(cfg)
        mic.ouvir(time.monotonic() + minimo)
        return
    abertura = float(g["descartar_abertura_s"])
    mic.fechar()
    mic.abrir()
    mic.descartar(abertura)
    t_stream = mic.tempo
    t0 = time.monotonic()
    tocar_bipe(cfg)
    decorrido = time.monotonic() - t0
    if decorrido > float(g["bipe_max_s"]):  # pipe perto de encher: reabre de novo
        mic.fechar()
        mic.abrir()
        mic.descartar(max(abertura, minimo))
        return
    mic.descartar(max(0.0, t_stream + decorrido + minimo - mic.tempo))


def atender_permissao(cfg: dict, srv: "mcp_voz.ServidorAvisos", mic, voz, pcfg: dict,
                      falar: Callable[[str], "bool | None"], verboso: bool = False, *,
                      antes: Callable[[], None] | None = None,
                      ao_ouvir: Callable[[], None] | None = None) -> str | None:
    """Atende o pedido de permissão pendente por voz: fala a frase, escuta uma janela de
    `janela_escuta` s e responde allow/deny/ask ao servidor.

    `falar` fala sem pegar TRAVA_FALA (quem chama decide a trava). `voz` não é usada aqui
    (a fala vai por `falar`). Na dúvida (silêncio, palmas, filtro, erro no STT/gravação)
    responde "ask", nunca "allow". Retorna a decisão, "expirado" (respondido/timeout no
    servidor enquanto ouvia: avisa só que expirou) ou None sem pedido. O log tem só
    categoria e decisão: nunca a frase (tem o comando) nem o que o senhor disse.

    Com desligar/reiniciar armado, responde "ask" na hora e não fala nada (o "cancela"
    continua livre). `antes` roda só com pedido confirmado (ex.: descartar pendências da
    sessão); `ao_ouvir`, logo antes da janela. Se `falar` levantar ou devolver False na
    frase do pedido, responde "ask" sem abrir a janela."""
    pedido = srv.pedido_pendente()
    if pedido is None:
        return None
    pid = pedido.id
    cat = pedido.categoria

    def expirou() -> bool:
        return srv.expirado(pid)

    def dizer_seguro(texto: str) -> bool:
        try:
            return falar(texto) is not False
        except Exception as e:  # nunca o texto: a frase tem o comando
            print(f"  ⚠ permissão: voz falhou ({type(e).__name__})")
            return False

    if pc.desligamento_pendente() is not None:
        srv.responder(pid, "ask")
        print(f"  🔐 permissão {cat}: ask (desligamento armado)")
        return "ask"
    if antes is not None:
        antes()
    silenciar = getattr(mic, "silenciar", None)
    if silenciar is not None:
        silenciar()
    if not dizer_seguro(pedido.frase):
        if not srv.responder(pid, "ask"):
            print(f"  🔐 permissão {cat}: expirado")
            return "expirado"
        print(f"  🔐 permissão {cat}: ask (voz falhou)")
        return "ask"
    decisao = "ask"
    if not expirou():
        try:
            if ao_ouvir is not None:
                ao_ouvir()
            _ouvir_apos_fala(cfg, mic)
            wav = gravar_fala(cfg, mic, verboso, espera_fala_s=float(pcfg["janela_escuta"]),
                              interromper=expirou)
            if silenciar is not None:
                silenciar()
            if isinstance(wav, bytes) and not expirou():
                r = transcrever(cfg, wav)
                if not FiltroTranscricao(cfg).avaliar(r):
                    decisao = permissoes.decisao(
                        r.get("text") or "", r.get("logprob"), aprovavel=pedido.aprovavel,
                        logprob_min=pcfg["logprob_min"], frases_aprovar=pcfg["frases_aprovar"])
        except Exception as e:  # microfone/STT: na dúvida, a tela decide
            print(f"  ⚠ permissão: falha ao ouvir ({type(e).__name__}); fica para a tela")
            decisao = "ask"
        finally:
            if silenciar is not None:
                silenciar()
    if expirou() or not srv.responder(pid, decisao):
        print(f"  🔐 permissão {cat}: expirado")
        dizer_seguro(PERMISSAO_EXPIROU)
        return "expirado"
    print(f"  🔐 permissão {cat}: {decisao}")
    dizer_seguro(CONFIRMACAO_PERMISSAO.get(decisao, CONFIRMACAO_PERMISSAO["ask"]))
    return decisao

