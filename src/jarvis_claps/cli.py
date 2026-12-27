#!/usr/bin/env python3
"""jarvis-claps — ativador por duas palmas para o OpenJarvis local.

Fluxo: escuta o microfone (só mede volume, nada vai para o disco) -> detecta
duas palmas -> bipe -> grava a fala na memória até o silêncio -> transcreve em
/v1/speech/transcribe -> envia o texto para /v1/chat/completions -> imprime.

O áudio vem do `pw-record` (PipeWire) como PCM cru por pipe. Só fala com
127.0.0.1. Uso:

    .venv/bin/python claps.py                 # escuta e ativa
    .venv/bin/python claps.py --calibrar      # mede ruído, palmas e fala
    .venv/bin/python claps.py --calibrar --salvar
    .venv/bin/python claps.py --testar-servidor   # não usa o microfone
    .venv/bin/python claps.py --testar-voz "Olá"  # só a voz (Piper), sem microfone nem servidor
    .venv/bin/python claps.py --salvar-audio      # também salva cada WAV enviado em debug_audio/
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess  # noqa: F401 (testes: claps.subprocess.Popen/run)
import sys
import time
import tomllib
import urllib.error
from pathlib import Path
from typing import TYPE_CHECKING

# Usados por main() e, pelo atributo, pelos testes (mock.patch.object(claps.<módulo>, ...)).
from jarvis_claps.acoes import agenda
from jarvis_claps.llm import claude_cli
from jarvis_claps.llm import cliente_llm
from jarvis_claps.llm import ferramentas  # noqa: F401
from jarvis_claps.acoes import lembretes  # noqa: F401
from jarvis_claps.llm import llm_nuvem
from jarvis_claps.integracoes import mcp_voz  # noqa: F401
from jarvis_claps.acoes import pc  # noqa: F401
from jarvis_claps.llm import rag_fts
from jarvis_claps.integracoes import routinely
from jarvis_claps.sessao import skills  # noqa: F401
from jarvis_claps.audio import voz_fish

# Fachada: o claps.py antigo foi dividido (Fase R3); os nomes continuam em claps.<nome>.
# As globais vivas de cliente_llm NÃO são importadas aqui (seriam cópias): veja __getattr__.
from jarvis_claps.caminhos import RAIZ
from jarvis_claps.configuracao import (CONFIG_PADRAO, HOST, _HTTP, carregar_config,  # noqa: F401
                                       salvar_valores)
from jarvis_claps.audio.microfone import (CapturaFala, EscutaContinua, MedianaMovel, Microfone, PALMAS, PEDIDO,  # noqa: F401
                                          fone_conectado, gravar_fala, medir, posicionar_apos_bipe, salvar_wav_debug,
                                          suavizar, tocar_bipe)
from jarvis_claps.audio.palmas import DetectorPalmas, Interruptor, modo_calibrar  # noqa: F401
from jarvis_claps.audio.sintese import (LATENCIA_PLAY_S, QUADRO_NIVEL_S, TOM_MAX, TOM_MIN, Voz, VozComReserva,  # noqa: F401
                                        carregar_voz, com_fish, limpar_para_fala, niveis_por_quadro)
from jarvis_claps.llm.cliente_llm import (_requisitar, _stt_em_cpu, _url, aplicar_so_nuvem, carregar_stt,  # noqa: F401
                                          conversar, testar_servidor, transcrever, transcrever_servidor)
from jarvis_claps.sessao.permissao_voz import (CONFIRMACAO_PERMISSAO, MIN_APOS_BIPE_PERMISSAO_S,  # noqa: F401
                                               PERMISSAO_EXPIROU, atender_permissao, voz_local, voz_permissao)
from jarvis_claps.sessao.sessao_voz import (NAO_ENTENDI, PC_UM_DE_CADA_VEZ, PENDENTES_DESLIGADO,  # noqa: F401
                                            executar_sessao, mostrar_turno, responder)
from jarvis_claps.sessao.escuta import modo_escuta  # noqa: F401
from jarvis_claps.sessao.regras import (FiltroTranscricao, Memoria, agora_no_fuso, carregar_comandos,  # noqa: F401
                                        em_servico, escopos_ativos, executar_comando, fechar_escopos, prefixo_data)

if TYPE_CHECKING:  # só para as anotações; tela.py é importado tarde em iniciar_tela
    from jarvis_claps.integracoes.tela import Tela


def verificar_perfil() -> str | None:
    """Aviso sobre o USER.md que o servidor do OpenJarvis injeta no prompt, ou None se ok.

    Lê o caminho de [memory_files] (user_path / persona_name) e o limite de
    [system_prompt] user_max_chars do config do OpenJarvis, como o servidor faz.
    """
    base = Path(os.environ.get("OPENJARVIS_HOME", "~/.openjarvis")).expanduser()
    try:
        oj = tomllib.loads((base / "config.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        oj = {}
    mf = oj.get("memory_files", {})
    persona = mf.get("persona_name", "")
    if persona == "none":
        return None  # perfil desligado de propósito
    if persona:
        caminho = base / "personas" / persona / "USER.md"
    else:
        caminho = Path(mf.get("user_path", str(base / "USER.md"))).expanduser()
    limite = int(oj.get("system_prompt", {}).get("user_max_chars", 1500))
    try:
        texto = caminho.read_text(encoding="utf-8")
    except OSError:
        return f"perfil não encontrado em {caminho} (o servidor não terá fatos sobre você)"
    # Títulos markdown e comentários não contam como conteúdo.
    conteudo = re.sub(r"(?s)<!--.*?-->", "", texto)
    conteudo = "\n".join(l for l in conteudo.splitlines() if l.strip() and not l.lstrip().startswith("#"))
    if not conteudo.strip():
        return f"perfil vazio em {caminho} (veja config/perfil.exemplo.md)"
    if len(texto) > limite:
        return (f"perfil com {len(texto)} caracteres em {caminho}: o servidor corta acima de "
                f"{limite} ([system_prompt] user_max_chars)")
    return None


def iniciar_tela(cfg: dict) -> "Tela | None":
    t = cfg.get("tela", {})
    if not (t.get("ativo", False) and cfg.get("sessao", {}).get("ativo", False)):
        return None
    from jarvis_claps.integracoes.tela import Tela
    try:
        tela = Tela(int(t.get("porta", 8765)), RAIZ, legenda=bool(t.get("legenda", True)),
                    legenda_s=float(t.get("legenda_segundos", 6)),
                    tela_cheia=bool(t.get("tela_cheia", False)),
                    tamanho=tuple(t.get("tamanho", (360, 360))),
                    pedido_s=float(cfg.get("faixa", {}).get("mostrar_pedido_s", 0)))
        tela.iniciar()
    except (OSError, ValueError) as e:
        print(f"⚠ Tela indisponível: {e}. Seguindo sem tela.")
        return None
    print(f"Tela da sessão em {tela.url}")
    return tela


_GLOBAIS_VIVAS = frozenset({
    "_CLAUDE", "_NUVEM", "_PROVEDOR", "_ROUTINELY", "_SO_NUVEM", "_TRANSCRITOR", "_ULTIMO_LLM",
})


def __getattr__(nome):  # PEP 562: claps.<global> lê o valor atual de cliente_llm (nunca uma cópia)
    if nome in _GLOBAIS_VIVAS:
        return getattr(cliente_llm, nome)
    raise AttributeError(f"module {__name__!r} has no attribute {nome!r}")


def _sigterm(signum, frame):
    raise KeyboardInterrupt  # "systemctl --user stop" passa pelo mesmo caminho do Ctrl+C


def main() -> None:
    signal.signal(signal.SIGTERM, _sigterm)
    ap = argparse.ArgumentParser(description="Ativador por duas palmas para o OpenJarvis local.")
    ap.add_argument("--config", type=Path, default=CONFIG_PADRAO)
    ap.add_argument("--calibrar", action="store_true", help="mede ruído, palmas e fala")
    ap.add_argument("--salvar", action="store_true", help="com --calibrar, grava os valores no config")
    ap.add_argument("--testar-servidor", action="store_true", help="só verifica a API, sem microfone")
    ap.add_argument("--testar-voz", metavar="TEXTO",
                    help="só fala TEXTO com a voz configurada (sem microfone nem servidor)")
    ap.add_argument("--testar-nuvem", action="store_true",
                    help="manda um pedido curto ao Gemini de [llm_nuvem] (gasta 1 pedido da cota)")
    ap.add_argument("--testar-claude", action="store_true",
                    help="manda um pedido curto ao Claude de [llm_claude] (usa o login da assinatura)")
    ap.add_argument("--testar-fish", action="store_true",
                    help="confere a FISH_API_KEY e mostra o crédito da API (não gasta crédito)")
    ap.add_argument("--testar-routinely", action="store_true",
                    help="busca a rotina de hoje no Routinely e mostra o resumo (sem microfone)")
    ap.add_argument("--testar-stt", type=Path, metavar="WAV",
                    help="transcreve um WAV com o [stt] configurado (sem microfone)")
    ap.add_argument("--voz", metavar="NOME",
                    help="sobrepõe [voz] modelo (ex.: pt_BR-jeff-medium; precisa estar em voices/)")
    ap.add_argument("--tom", type=float, metavar="T",
                    help=f"sobrepõe [voz] tom ({TOM_MIN}–{TOM_MAX}; menor = mais grave)")
    ap.add_argument("--velocidade", type=float, metavar="V",
                    help="sobrepõe [voz] velocidade (length_scale; > 1 mais lento)")
    ap.add_argument("--sem-tela", action="store_true", help="modo sessão sem abrir a tela local")
    ap.add_argument("--so-nuvem", action="store_true",
                    help="sem GPU: LLM só no Gemini, Whisper na CPU (também JARVIS_SO_NUVEM=1)")
    ap.add_argument("--salvar-audio", action="store_true",
                    help="salva cada WAV enviado ao servidor em debug_audio/ (para scripts/comparar_stt.py)")
    ap.add_argument("-v", "--verboso", action="store_true", help="mostra o medidor de volume")
    args = ap.parse_args()

    try:
        cfg = carregar_config(args.config)
    except ValueError as e:
        sys.exit(f"Erro no config: {e}")
    if args.so_nuvem or os.environ.get("JARVIS_SO_NUVEM") == "1":
        os.environ["CUDA_VISIBLE_DEVICES"] = ""  # nenhuma biblioteca deste processo vê a GPU
        cfg, cliente_llm._SO_NUVEM = aplicar_so_nuvem(cfg), True
        print("  Modo só nuvem: Gemini sem reserva local, Whisper "
              f"{cfg['stt']['modelo']} na CPU, GPU livre")
    if args.testar_servidor:
        sys.exit(0 if testar_servidor(cfg) else 1)
    if args.testar_voz is not None:
        try:
            com_fish(cfg, Voz(cfg, verboso=True, tom=args.tom, velocidade=args.velocidade,
                              voz=args.voz), True).falar(args.testar_voz)
        except KeyboardInterrupt:
            print("\nEncerrado.")
        except Exception as e:
            sys.exit(f"Voz falhou: {e}")
        return
    if args.testar_nuvem:
        nuvem = llm_nuvem.cliente({**cfg, "llm_nuvem": {**cfg.get("llm_nuvem", {}), "ativo": True}},
                                  RAIZ)
        if nuvem is None:
            sys.exit("Falta GEMINI_API_KEY no .env.")
        t0 = time.monotonic()
        try:
            msg = nuvem.pedir({"messages": [{"role": "user", "content": "Responda só: ok."}],
                               "max_tokens": 10})
        except llm_nuvem.SemNuvem:
            sys.exit("Gemini não respondeu (motivo acima).")
        c = nuvem.cota.resumo()
        print(f"  Gemini {nuvem.modelo}: {time.monotonic() - t0:.2f}s -> {msg.get('content')!r} "
              f"(cota hoje: {c['usados_dia']}/{c['max_dia']})")
        return
    if args.testar_claude:
        cli_claude = claude_cli.cliente(
            {**cfg, "llm_claude": {**cfg.get("llm_claude", {}), "ativo": True}}
        )
        if cli_claude is None:
            sys.exit("Binário `claude` não encontrado.")
        t0 = time.monotonic()
        try:
            texto = "".join(cli_claude.pedir_stream(
                {"messages": [{"role": "user", "content": "Responda só: ok."}]}
            )).strip()
        except llm_nuvem.SemNuvem:
            sys.exit("Claude não respondeu (motivo acima).")
        print(f"  Claude {cli_claude.modelo}: {time.monotonic() - t0:.2f}s -> {texto!r}")
        return
    if args.testar_fish:
        k = voz_fish.chave(RAIZ)
        if not k:
            sys.exit("Falta FISH_API_KEY no .env.")
        try:
            print(f"  Fish Audio: crédito da API {voz_fish.FishTTS({}, k).credito()}")
        except urllib.error.HTTPError as e:
            sys.exit(f"Fish Audio: HTTP {e.code}")
        except OSError as e:
            sys.exit(f"Fish Audio: sem resposta ({e.__class__.__name__})")
        return
    if args.testar_routinely:
        rt = routinely.cliente({**cfg, "routinely": {**cfg.get("routinely", {}), "ativo": True}},
                               RAIZ)
        if rt is None:
            sys.exit("Routinely não configurado (ROUTINELY_API e ROUTINELY_TOKEN no .env).")
        agora = agora_no_fuso(cfg["servidor"].get("fuso") or "America/Manaus")
        t0 = time.monotonic()
        try:
            dados = rt.buscar(agora.date())
        except routinely.ErroRoutinely as e:
            sys.exit(f"Routinely: {e}")
        print(f"  {time.monotonic() - t0:.1f}s: {len(dados.get('blocks', []))} blocos, "
              f"{len(dados.get('commitments', []))} compromissos, "
              f"{len(dados.get('tasksDue', []))} tarefas com prazo")
        try:
            aulas_t = agenda.carregar_agenda(RAIZ / cfg.get("agenda", {}).get("arquivo", "agenda.toml"))
        except (ValueError, OSError):
            aulas_t = None
        print("  " + routinely.resumo(dados, aulas_t, agora.date()))
        return
    if args.testar_stt is not None:
        carregar_stt(cfg, verboso=True)
        try:
            t0 = time.monotonic()
            r = transcrever(cfg, args.testar_stt.read_bytes())
            print(f"  {time.monotonic() - t0:.2f}s -> {r}")
        except (OSError, RuntimeError) as e:
            sys.exit(f"Transcrição falhou: {e}")
        return
    for prog in ("pw-record", "pw-play"):
        if shutil.which(prog) is None:
            sys.exit(f"{prog} não encontrado (precisa do PipeWire).")
    try:
        if args.calibrar:
            modo_calibrar(cfg, args.config, args.salvar)
        else:
            if not testar_servidor(cfg):
                print("Aviso: a API não respondeu; rode `jarvis gui` ou `jarvis start` antes.")
            if cfg.get("sessao", {}).get("ativo", False):
                try:
                    carregar_comandos(cfg)  # valida [comandos] antes de começar
                except ValueError as e:
                    sys.exit(f"Erro no config: {e}")
            try:
                data = prefixo_data(cfg["servidor"].get("fuso", ""))
            except ValueError as e:
                sys.exit(f"Erro no config: {e}")
            if args.verboso and data:
                print(f"  Data na mensagem do usuário: {data}")
            if args.verboso and (aviso := verificar_perfil()):
                print(f"  ⚠ {aviso}. Depois de editar, reinicie o servidor do OpenJarvis.")
            cliente_llm._NUVEM = llm_nuvem.cliente(cfg, RAIZ)
            if cliente_llm._SO_NUVEM and cliente_llm._NUVEM is None:
                sys.exit("Modo só nuvem precisa da GEMINI_API_KEY no .env.")
            cliente_llm._CLAUDE = claude_cli.cliente(cfg)
            provedor = (cfg.get("llm") or {}).get("provedor", "gemini")
            if provedor not in cliente_llm.PROVEDORES:
                sys.exit(
                    f"Erro no config: [llm] provedor={provedor!r} inválido "
                    f"(use {', '.join(cliente_llm.PROVEDORES)})."
                )
            if not cliente_llm.definir_provedor(provedor):
                fallback = "gemini" if cliente_llm._NUVEM is not None else "local"
                print(f"  ⚠ [llm] provedor={provedor!r} indisponível; usando {fallback}")
                cliente_llm._PROVEDOR = fallback
            if cliente_llm._SO_NUVEM:
                print(f"  LLM: Gemini {cliente_llm._NUVEM.modelo} (sem reserva local)")
            elif cliente_llm._PROVEDOR == "local":
                print(f"  LLM: {cfg['servidor']['modelo']} local (nada vai à nuvem)")
            elif cliente_llm._NUVEM is not None:
                print(f"  LLM: Gemini {cliente_llm._NUVEM.modelo} (reserva: {cfg['servidor']['modelo']} local)")
            if cliente_llm._PROVEDOR == "claude" and cliente_llm._CLAUDE is not None:
                reserva = ("Gemini" if cliente_llm._NUVEM is not None
                           else f"{cfg['servidor']['modelo']} local")
                print(f"  Conversa: Claude {cliente_llm._CLAUDE.modelo} (reserva: {reserva})")
            carregar_stt(cfg, args.verboso)
            cliente_llm._ROUTINELY = routinely.cliente(cfg, RAIZ)
            if cliente_llm._ROUTINELY is not None:  # mantém o dia de hoje em cache (o Render dorme)
                fuso_rt = cfg["servidor"].get("fuso") or "America/Manaus"
                cliente_llm._ROUTINELY.iniciar(lambda: agora_no_fuso(fuso_rt).date())
                print("  Routinely: ligado (atualiza em segundo plano)")
            if rag_fts.iniciar_indexacao(cfg, RAIZ) is not None:
                print("  RAG: indexação em segundo plano")
            tela = None if args.sem_tela else iniciar_tela(cfg)
            try:
                modo_escuta(cfg, args.verboso,
                            carregar_voz(cfg, args.verboso, args.tom, args.velocidade, args.voz),
                            salvar_audio=args.salvar_audio, tela=tela)
            finally:
                if tela is not None:
                    tela.parar()  # fecha a janela e o servidor da tela
    except KeyboardInterrupt:
        print("\nEncerrado.")
    except (RuntimeError, OSError) as e:
        sys.exit(f"Erro: {e}")


if __name__ == "__main__":
    main()
