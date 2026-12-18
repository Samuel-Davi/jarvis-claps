"""Modo escuta: espera duas palmas ou o despertar por voz e abre a sessão (ou um turno único)."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

if str(Path(__file__).resolve().parent) not in sys.path:  # módulos irmãos, mesmo com python -I
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import agenda  # noqa: E402
import cliente_llm  # noqa: E402
import lembretes  # noqa: E402
import mcp_voz  # noqa: E402
import midia  # noqa: E402
import notificacoes  # noqa: E402
import painel  # noqa: E402
import permissoes  # noqa: E402
from cliente_llm import _stt_em_cpu, transcrever  # noqa: E402
from configuracao import PASTA  # noqa: E402
from microfone import (CapturaFala, Microfone, gravar_fala, medir, posicionar_apos_bipe,  # noqa: E402
                       salvar_wav_debug)
from palmas import DetectorPalmas, limiar_palmas  # noqa: E402
from permissao_voz import atender_permissao, voz_permissao  # noqa: E402
from sessao import FiltroTranscricao, agora_no_fuso, eh_despertar  # noqa: E402
from sessao_voz import executar_sessao, responder  # noqa: E402

if TYPE_CHECKING:  # só para as anotações
    from sintese import Voz
    from tela import Tela



def modo_escuta(cfg: dict, verboso: bool, voz: "Voz | None" = None,
                salvar_audio: bool = False, tela: "Tela | None" = None) -> None:
    det = DetectorPalmas(cfg)
    espera = float(cfg["palmas"]["espera_apos_ativar_s"])
    em_sessao = bool(cfg.get("sessao", {}).get("ativo", False))
    d = cfg.get("despertar", {})
    despertar_cfg = bool(d.get("ativo", False)) and em_sessao
    apos_palmas = bool(d.get("apos_palmas", True))
    min_fala_s = float(d.get("min_fala_s", 0.12))
    max_fala_s = float(d.get("max_fala_s", 6.0))
    intervalo_min_s = float(d.get("intervalo_min_s", 0.5))
    limiar_despertar = float(d.get("silencio_rms", cfg["gravacao"]["silencio_rms"]))
    silencio_despertar_s = float(d.get("silencio_s", 0.8))
    eco_s = float(cfg.get("sessao", {}).get("eco_s", 0.4))
    bipe_max_s = float(cfg["gravacao"]["bipe_max_s"])
    cfg_filtro_desp = {**cfg, "filtro": {
        **cfg.get("filtro", {}),
        "min_logprob": float(d.get("min_logprob", -1.3)),
    }}
    filtro_despertar = FiltroTranscricao(cfg_filtro_desp)
    armado = despertar_cfg and not apos_palmas
    aviso_cpu_dado = False
    if armado and _stt_em_cpu():
        print("  ⚠ despertar por voz desligado: STT na CPU")
        aviso_cpu_dado = True
        armado = False

    sessao_ativa = threading.Event()
    avisos = mcp_voz.iniciar_servidor(cfg, voz, sessao_ativa.is_set)
    # Pedidos de permissão por voz (Bloco C): só com [permissoes] ativo e o servidor no ar.
    pcfg = permissoes.ler_config(cfg)
    perm_ativa = avisos is not None and pcfg["ativo"]
    if perm_ativa:
        avisos.registrar_consumidor(True)
    entregador_lemb: lembretes.EntregadorVoz | None = None
    repo_lemb = lembretes.abrir(cfg, PASTA)
    disparador_lemb: lembretes.Disparador | None = None
    if repo_lemb is not None:
        if avisos is not None:
            disparador_lemb = lembretes.Disparador(repo_lemb, avisos.receber)
            disparador_lemb.iniciar()
        elif voz is not None:
            entregador_lemb = lembretes.EntregadorVoz(
                voz, em_sessao=sessao_ativa.is_set, trava=mcp_voz.TRAVA_FALA
            )
            disparador_lemb = lembretes.Disparador(repo_lemb, entregador_lemb.receber)
            disparador_lemb.iniciar()
    monitor_notif: notificacoes.Monitor | None = None
    if avisos is None and cfg.get("notificacoes", {}).get("ativo", False):
        print("  ⚠ notificações: precisam do [mcp_voz] ligado; recurso desligado")
    if avisos is not None and cfg.get("notificacoes", {}).get("ativo", False):
        monitor_notif = notificacoes.Monitor(cfg, avisos.receber)
        monitor_notif.iniciar()
    if tela is not None and cfg.get("painel", {}).get("ativo", False):
        aulas_painel = agenda.carregar_agenda(PASTA / cfg.get("agenda", {}).get("arquivo", "agenda.toml"))
        fuso_painel = cfg["servidor"].get("fuso") or "America/Manaus"
        tela.definir_painel(lambda: painel.dados(
            cfg, agora_no_fuso(fuso_painel), repo_lembretes=repo_lemb,
            cliente_routinely=cliente_llm._ROUTINELY, aulas=aulas_painel))
    ponte_musica = midia.iniciar_ponte()
    if avisos is not None and verboso:
        print(f"  MCP voz: ouvindo avisos em 127.0.0.1:{avisos.porta}")
    if ponte_musica is not None and verboso:
        print(f"  Mídia: ponte da extensão em 127.0.0.1:{ponte_musica.porta}")
    if armado:
        print(f"Escutando… diga 'Jarvis' ou bata duas palmas (limiar {det.limiar:.2f}). Ctrl+C para sair.")
    else:
        print(f"Escutando… bata duas palmas (limiar {det.limiar:.2f}). Ctrl+C para sair.")

    def falar_sem_trava(texto: str) -> bool:
        """Para atender_permissao fora da sessão: quem chama já segura TRAVA_FALA. Voz de
        voz_permissao (local; a normal, Fish, com voz_nuvem). False se a voz falhou."""
        try:
            voz_permissao(voz, pcfg).falar(texto)
        except Exception as e:  # nunca o texto: a frase do pedido tem o comando
            print(f"  ⚠ Voz falhou ({type(e).__name__}).")
            return False
        return True

    def liberar_avisos() -> None:
        if sessao_ativa.is_set():
            sessao_ativa.clear()
            if avisos is not None:
                avisos.drenar_fila()
            if entregador_lemb is not None:
                entregador_lemb.drenar_fila()

    try:
        while True:
            pedido_despertar: str | None = None
            ativou_por_voz = False
            mic_sessao = None  # o microfone da escuta, passado aberto à sessão
            try:
                # O mesmo Microfone serve para escutar as palmas, tocar o bipe e gravar a
                # fala; só é fechado antes das requisições HTTP (que levam segundos e
                # encheriam o pipe). `espera` (>= transitório de abertura) é descartado.
                with Microfone(cfg) as mic:
                    sem_fone = getattr(mic, "sem_fone", "")
                    det.limiar = limiar_palmas(cfg, mic)
                    if sem_fone:
                        print(f"  🎙  microfone: {'interno (sem fone)' if mic.alvo else 'padrão'}"
                              f", limiar das palmas {det.limiar:.2f}")
                    mic.descartar(espera)
                    det.reiniciar()
                    captura = CapturaFala(
                        cfg, mic.taxa, mic.amostras_bloco,
                        silencio_rms=limiar_despertar,
                        silencio_s=silencio_despertar_s,
                        max_fala_s=max_fala_s,
                        descartar_longa=True,
                    )
                    proximo_medidor = 0.0
                    proxima_checagem = mic.tempo + 3.0
                    proxima_tentativa = 0.0
                    pos_aviso_ate = 0.0
                    trocou = False
                    pedido_perm = False
                    while True:
                        t = mic.tempo
                        # Fone conectado/desconectado: reabre no microfone certo.
                        if sem_fone and t >= proxima_checagem:
                            proxima_checagem = t + 3.0
                            if mic.escolher_alvo() != mic.alvo:
                                trocou = True
                                break
                        if perm_ativa and avisos.tem_pedido.is_set():
                            pedido_perm = True
                            break
                        bloco = mic.ler_bloco()
                        pico, rms = medir(bloco)
                        if verboso and t >= proximo_medidor:
                            barra = "#" * int(min(pico, 1.0) * 40)
                            print(f"\r  pico {pico:4.2f} |{barra:<40}|", end="", flush=True)
                            proximo_medidor = t + 0.2
                        if det.processar(pico, t):
                            break
                        if armado:
                            if _stt_em_cpu():
                                if not aviso_cpu_dado:
                                    print("  ⚠ despertar por voz desligado: STT na CPU")
                                    aviso_cpu_dado = True
                                armado = False
                                captura.reiniciar()
                                continue
                            if mcp_voz.TRAVA_FALA.locked():
                                captura.reiniciar()
                                pos_aviso_ate = max(pos_aviso_ate, t + eco_s)
                                continue
                            if t < pos_aviso_ate or t < proxima_tentativa:
                                continue
                            wav_d = captura.processar(bloco, t, rms=rms)
                            if wav_d is not None:
                                # Inclui os blocos iniciais de confirmação na duração real da palavra.
                                dur = captura.fala_s + captura.n_inicio * captura.bloco_s
                                captura.reiniciar()
                                if min_fala_s <= dur <= max_fala_s:
                                    t0_stt = time.monotonic()
                                    try:
                                        r_d = transcrever(cfg, wav_d)
                                    except (RuntimeError, OSError) as e:
                                        if verboso:
                                            print(f"\n  despertar: erro STT ({e})")
                                        r_d = None
                                    decorrido = time.monotonic() - t0_stt
                                    if _stt_em_cpu():
                                        if not aviso_cpu_dado:
                                            print("  ⚠ despertar por voz desligado: STT na CPU")
                                            aviso_cpu_dado = True
                                        armado = False
                                    resto_d = None
                                    motivo_ign = "erro"
                                    if r_d is not None:
                                        if filtro_despertar.avaliar(r_d):
                                            motivo_ign = "filtrado"
                                        elif filtro_despertar.incerta(r_d):
                                            motivo_ign = "incerto"
                                        else:
                                            resto_d = eh_despertar(
                                                cfg, (r_d.get("text") or "").strip())
                                            if resto_d is None:
                                                motivo_ign = "sem palavra"
                                    if resto_d is not None:
                                        pedido_despertar = resto_d
                                        ativou_por_voz = True
                                        break
                                    if verboso:
                                        print(f"\n  despertar: ignorado ({motivo_ign})")
                                    # Drena o atraso no pipe durante o STT (ou reabre se passou de bipe_max_s).
                                    if decorrido > bipe_max_s:
                                        mic.fechar()
                                        mic.abrir()
                                        mic.descartar(espera)
                                        proxima_checagem = mic.tempo + 3.0
                                        pos_aviso_ate = 0.0
                                    elif decorrido > 0:
                                        mic.descartar(decorrido)
                                    det.reiniciar()
                                    proxima_tentativa = mic.tempo + intervalo_min_s
                                else:
                                    if verboso:
                                        print(f"\n  despertar: ignorado (curto {dur:.2f}s)")
                                    proxima_tentativa = t + intervalo_min_s
                    if trocou:
                        continue  # reabre o Microfone com o novo alvo
                    if pedido_perm:
                        # Sem sessão: fala o pedido e ouve a janela curta sob TRAVA_FALA (avisos
                        # esperam). Depois reabre o Microfone: palmas e despertar recomeçam do
                        # zero, sem a própria fala nem a resposta do senhor.
                        if verboso:
                            print()
                        sessao_ativa.set()
                        try:
                            with mcp_voz.TRAVA_FALA:
                                atender_permissao(cfg, avisos, mic, voz, pcfg,
                                                  falar_sem_trava, verboso)
                        finally:
                            liberar_avisos()
                        continue
                    if verboso:
                        print()
                    if ativou_por_voz:
                        print("🎙  Despertado por voz!")
                    else:  # só números: calibra o limiar pelos disparos reais
                        picos = getattr(det, "picos", None)
                        print("👏👏 Ativado!" + (f" (picos {picos[0]:.2f} / {picos[1]:.2f}, "
                                                f"limiar {det.limiar:.2f})" if picos else ""))
                    # Nos dois modos: avisos novos esperam o fim do atendimento.
                    sessao_ativa.set()
                    if not em_sessao:  # modo antigo: duas palmas = uma pergunta
                        if mcp_voz.TRAVA_FALA.locked():
                            with mcp_voz.TRAVA_FALA:  # aviso em curso: não gravar por cima
                                pass
                            mic.fechar()  # o áudio acumulado no pipe tem o aviso
                            mic.abrir()
                            mic.descartar(espera)
                        posicionar_apos_bipe(cfg, mic)
                        print("🎙  Fale agora (para sozinho após o silêncio)...")
                        wav = gravar_fala(cfg, mic, verboso)
                    else:
                        mic_sessao = mic.transferir()  # sem reabrir: a sessão ouve na hora
            except (RuntimeError, OSError) as e:
                liberar_avisos()
                print(f"\n  Falha no microfone: {e}. Tentando de novo em 3 s (Ctrl+C para sair)...")
                time.sleep(3)
                continue
            if em_sessao:
                # A sessão herda o microfone da escuta já aberto e o fecha ao terminar.
                desarmou = False
                try:
                    desarmou = bool(executar_sessao(
                        cfg, voz, tela, verboso, salvar_audio,
                        pedido_inicial=pedido_despertar,
                        repo_lembretes=repo_lemb,
                        lembretes_disparador_ativo=(disparador_lemb is not None),
                        avisos=avisos if perm_ativa else None,
                        pcfg=pcfg if perm_ativa else None,
                        mic_aberto=mic_sessao,
                    ))
                except (RuntimeError, OSError) as e:
                    print(f"  Erro na sessão: {e}")
                else:
                    if desarmou:
                        armado = False
                    elif despertar_cfg:
                        if _stt_em_cpu():
                            if not aviso_cpu_dado:
                                print("  ⚠ despertar por voz desligado: STT na CPU")
                                aviso_cpu_dado = True
                            armado = False
                        else:
                            armado = True
                finally:
                    if mic_sessao is not None:
                        mic_sessao.fechar()  # se a sessão falhou antes de assumi-lo
                    liberar_avisos()
                if armado:
                    print("Escutando… diga 'Jarvis' ou bata duas palmas (Ctrl+C para sair)")
                else:
                    print("Escutando… bata duas palmas (Ctrl+C para sair)")
                continue
            if salvar_audio and wav is not None:
                try:
                    caminho = salvar_wav_debug(wav)
                    print(f"  💾 áudio salvo: {caminho.relative_to(PASTA)}")
                except OSError as e:
                    print(f"  ⚠ não consegui salvar o áudio: {e}")
            try:
                responder(cfg, wav, voz)
            except (RuntimeError, OSError) as e:
                print(f"  Erro: {e}")
            finally:
                liberar_avisos()
            print("Escutando… (Ctrl+C para sair)")
    finally:
        if monitor_notif is not None:
            monitor_notif.parar()
        if disparador_lemb is not None:
            disparador_lemb.parar()
        if entregador_lemb is not None:
            entregador_lemb.parar()
        if repo_lemb is not None:
            repo_lemb.fechar()
        if avisos is not None:
            if perm_ativa:
                avisos.registrar_consumidor(False)  # libera um pendente com ask
            avisos.parar()
        midia.parar_ponte()

