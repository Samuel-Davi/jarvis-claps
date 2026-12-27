"""Sessão de conversa por voz (executar_sessao) e o turno único de responder."""

from __future__ import annotations

import queue
import sqlite3
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from jarvis_claps.acoes import acoes
from jarvis_claps.acoes import agenda
from jarvis_claps.acoes import briefing
from jarvis_claps.llm import cliente_llm
from jarvis_claps.llm import ferramentas
from jarvis_claps.acoes import lembretes
from jarvis_claps.integracoes import mcp_voz
from jarvis_claps.llm import memoria_fatos
from jarvis_claps.acoes import midia
from jarvis_claps.acoes import pc
from jarvis_claps.llm import rag_fts
from jarvis_claps.integracoes import routinely
from jarvis_claps.sessao import skills
from jarvis_claps.integracoes import tempo
from jarvis_claps.integracoes import uso_claude
from jarvis_claps.llm.cliente_llm import conversar, conversar_stream, transcrever
from jarvis_claps.caminhos import RAIZ
from jarvis_claps.audio.microfone import (PALMAS, PEDIDO, EscutaContinua, Microfone, fone_conectado,
                                          gravar_fala, salvar_wav_debug, tocar_bipe)
from jarvis_claps.audio.palmas import DetectorPalmas, Interruptor, limiar_palmas
from jarvis_claps.sessao.permissao_voz import atender_permissao, voz_permissao
from jarvis_claps.sessao.regras import (_FIM_DE_FRASE, FiltroTranscricao, Memoria, achar_comando, afirma_acao,
                                        agora_no_fuso, carregar_comandos, com_data, eh_desarmar, eh_encerramento,
                                        eh_parar, eh_repetir, em_servico, encurtar_resposta, escopos_ativos,
                                        executar_comando, expandir_abrir, fechar_escopos, pedido_fechar,
                                        pedido_fechar_aba, rotulo_comando, saudacao, url_comando)

if TYPE_CHECKING:  # só para as anotações
    from jarvis_claps.audio.sintese import Voz
    from jarvis_claps.integracoes.tela import Tela


# Resposta local para texto que o Whisper transcreveu com confiança baixa ([filtro] min_logprob).
NAO_ENTENDI = "Não entendi, senhor. Pode repetir?"
# Gemini e LLM local fora do ar (cliente_llm.SemLLM): a sessão avisa e segue aberta.
SEM_LLM = "Nenhum modelo de linguagem está disponível agora, senhor. Tento de novo na próxima pergunta."
# Desligar/reiniciar junto com outra pergunta ("desliga o pc e cancela todos os lembretes"):
# um "sim" serviria às duas, então a de desligar é retirada e precisa vir sozinha.
PC_UM_DE_CADA_VEZ = ferramentas.ENERGIA_SOZINHA


# ---------------------------------------------------------------------------
# Modos
# ---------------------------------------------------------------------------

def responder(cfg: dict, wav: bytes | None, voz: "Voz | None" = None) -> None:
    """Transcreve, conversa e fala. Roda com o microfone já fechado."""
    if wav is None:
        print("  Nada ouvido. Voltando a escutar.")
        return
    t0 = time.monotonic()
    r = transcrever(cfg, wav)
    texto = (r.get("text") or "").strip()
    print(f"  Você ({r.get('language')}, {time.monotonic() - t0:.1f}s): {texto or '(vazio)'}")
    if not texto:
        return
    t0 = time.monotonic()
    resposta = conversar(cfg, texto)
    print(f"\nJarvis ({time.monotonic() - t0:.1f}s):\n{resposta.strip()}\n")
    if voz is not None:
        try:
            with mcp_voz.TRAVA_FALA:
                voz.falar(resposta)  # bloqueia até o fim: o microfone só reabre depois
        except Exception as e:
            print(f"  ⚠ Voz falhou: {e}. Seguindo só com texto.")


PENDENTES_DESLIGADO = "A confirmação por voz está desligada, senhor."


def executar_sessao(cfg: dict, voz: "Voz | None", tela: "Tela | None",
                    verboso: bool = False, salvar_audio: bool = False,
                    pedido_inicial: str | None = None,
                    repo_lembretes: "lembretes.RepositorioLembretes | None" = None,
                    lembretes_disparador_ativo: bool = True,
                    avisos: "mcp_voz.ServidorAvisos | None" = None,
                    pcfg: dict | None = None,
                    mic_aberto: "Microfone | None" = None) -> bool:
    """Sessão aberta por duas palmas ou despertar por voz: conversa até encerrar.

    Com `avisos` e `pcfg` (permissoes.ler_config) ativo, um pedido de permissão que
    chegue é atendido entre os turnos: a próxima fala do senhor é a resposta.

    Encerra com uma frase de [sessao] frases_encerrar, duas palmas enquanto ouve,
    ou `inatividade_s` sem fala aceita. O microfone fica aberto a sessão inteira
    (EscutaContinua); o que ele capta durante STT, LLM, fala do Jarvis e `eco_s`
    depois dela é descartado.

    Com `pedido_inicial` não vazio (ex.: "Jarvis, que horas são?"), pula saudação
    e resumo do dia e processa esse texto como 1º turno. Devolve True se o senhor
    pediu para desarmar o despertar por voz (voltar ao modo só palmas).

    Com `mic_aberto` (o microfone da escuta, Microfone.transferir), não reabre o pw-record
    nem espera `descartar_abertura_s`. Com [sessao] abertura = "rapida", não fala a saudação:
    só o bipe e a escuta (o resumo do dia continua na 1ª sessão do dia).
    """
    t_abriu = time.monotonic()  # para o "⏱ abertura" do -v
    s = cfg["sessao"]
    inatividade = float(s.get("inatividade_s", 20))
    aviso_fim = s.get("aviso_encerramento", "Encerrando a sessão, senhor.")
    filtro = FiltroTranscricao(cfg)
    ultima_fala = [""]  # para o "pode repetir?"
    ultima_privada = [False]
    comandos = carregar_comandos(cfg)
    pesquisa = bool(cfg.get("pesquisa", {}).get("ativo", False))
    tempo_ativo = bool(cfg.get("tempo", {}).get("ativo", False))
    lemb_local = repo_lembretes is None
    repo_lemb = repo_lembretes if repo_lembretes is not None else lembretes.abrir(cfg, RAIZ)
    # Ferramentas de lembrete só com o repositório e o disparador (sem ele o lembrete nunca avisa).
    repo_ferr = repo_lemb if lembretes_disparador_ativo else None
    tools = ferramentas.definicoes(cfg, repo_ferr) if ferramentas.ativas(cfg) else None
    # Com ferramentas, o prompt é o de [ferramentas] (o de [servidor] manda falar "abre ...").
    prompt_base = (cfg["ferramentas"].get("system_prompt") if tools else None) or \
        cfg["servidor"].get("system_prompt", "")
    fatos = memoria_fatos.carregar(cfg, RAIZ)
    try:
        indice_rag = rag_fts.carregar(cfg, RAIZ, indexar=False)  # a thread de main() indexa
    except (OSError, sqlite3.Error) as e:
        print(f"  ⚠ RAG ignorado: {e}")
        indice_rag = None
    max_trechos_rag = int(cfg.get("rag", {}).get("max_trechos", 4))
    max_chars_rag = int(cfg.get("rag", {}).get("max_chars", 1600))
    min_cobertura_rag = float(cfg.get("rag", {}).get("min_cobertura", 0.5))
    turnos_rag = int(cfg.get("rag", {}).get("turnos_continuacao", 2))
    max_fatos_prompt = int(cfg.get("memoria", {}).get("max_no_prompt", 30))
    confirmar_memoria = bool(cfg.get("memoria", {}).get("confirmar", True))
    confirmacao = memoria_fatos.Confirmacao()
    fechar_pendente: list[tuple[str, str, str, tuple[int, ...]] | None] = [None]  # (tipo, alvo, rotulo, tab_ids)
    _verbos_fechar = frozenset({"fechar", "fecha", "feche"})
    cancelar_lembretes_pendente: list[bool] = [False]
    cfg_pc = cfg.get("pc") if isinstance(cfg.get("pc"), dict) else {}
    pc_ativo = pc.ativo(cfg)  # a mesma checagem de ferramentas.py
    energia_pendente: list[str | None] = [None]  # "desligar"/"reiniciar" esperando o "sim"

    def limpar_pendencias() -> None:
        """Zera toda pergunta pendurada (memória, fechar, desligar, lembretes)."""
        if confirmacao.cancelar():
            print("  turno: memoria pendente descartada")
        if fechar_pendente[0] is not None:
            fechar_pendente[0] = None
            print("  turno: fechar pendente descartado")
        if energia_pendente[0] is not None:
            energia_pendente[0] = None
            print("  turno: pc pendente descartado")
        if cancelar_lembretes_pendente[0]:
            cancelar_lembretes_pendente[0] = False
            print("  turno: cancelar lembretes descartado")

    def cancelar_armado() -> bool:
        """Com desligar/reiniciar armado: desarma, zera as outras pendências e avisa."""
        acao_armada = pc.desligamento_pendente()
        if acao_armada is None or not pc.cancelar_desligamento():
            return False
        print("  turno: pc desligamento cancelado")
        limpar_pendencias()
        dizer(pc.CANCELADO_ENERGIA[acao_armada])
        ultimo[0] = time.monotonic()
        return True

    def fim_com_energia(aviso: str) -> str:
        # O timer armado NÃO é cancelado ao fim da sessão (silêncio ou "tchau"): o senhor
        # confirmou e ouviu o prazo. Só avisa; palmas, "cancela" ou "para" ainda desarmam.
        acao_armada = pc.desligamento_pendente()
        return f"{aviso} {pc.CONTINUA_ENERGIA[acao_armada]}" if acao_armada else aviso

    def pedir_energia(acao: str, fala: str) -> str:
        """`pedir_confirmacao` da ferramenta energia: só guarda a pendência e devolve a
        pergunta, como o parser; o agendamento continua só em resolver_energia (o "sim").
        `fala` é o que o senhor disse neste turno (a parte enviada ao LLM)."""
        armada = pc.desligamento_pendente()
        if armada is not None:  # já armado: o LLM não troca nem reagenda
            print("  turno: pc pedido do LLM ignorado (já armado)")
            return f"{pc.CONTINUA_ENERGIA[armada]} Diga cancelar para desarmar."
        if energia_pendente[0] is not None:  # o parser já perguntou nesta fala
            return ""
        if not pc.pede_energia(fala):  # o LLM pediu sem o senhor pedir: não pergunta
            print("  turno: pc pedido do LLM recusado (fala sem desligar/reiniciar o PC)")
            return ferramentas.NAO_CONSIGO
        if (fechar_pendente[0] is not None or cancelar_lembretes_pendente[0]
                or confirmacao.pendente is not None):  # uma pendência por vez
            print("  turno: pc pendente descartado (outra pergunta na mesma fala)")
            return PC_UM_DE_CADA_VEZ
        energia_pendente[0] = acao
        return pc.PERGUNTAS_ENERGIA[acao]

    def resolver_energia(texto: str) -> tuple[str, str, str | None] | None:
        """(categoria, fala, ação a agendar ou None). Só "sim"/verbo da ação confirmam;
        "não" cancela; outro assunto, ruído ou silêncio (None) também NÃO executa."""
        if energia_pendente[0] is None:
            return None
        acao_e = energia_pendente[0]
        energia_pendente[0] = None
        decisao = pc.confirmacao_energia(texto, acao_e)
        if decisao is True:
            return f"pc {acao_e} confirmado", pc.aviso_desligamento(acao_e, cfg_pc), acao_e
        if decisao is False:
            return f"pc {acao_e} cancelado", f"Certo, não vou {acao_e}, senhor.", None
        print(f"  turno: pc {acao_e} descartado")  # segue o fluxo normal com esse texto
        return None

    def resolver_cancelar_lembretes(texto: str) -> tuple[str, str] | None:
        if not cancelar_lembretes_pendente[0]:
            return None
        cancelar_lembretes_pendente[0] = False
        decisao = lembretes.resposta_confirmacao_cancelar(texto)
        if decisao is True and repo_lemb is not None:
            return "lembrete cancelar confirmado", lembretes.formatar_cancelamento(repo_lemb.cancelar_todos())
        if decisao is False:
            return "lembrete cancelar cancelado", "Certo, mantive seus lembretes, senhor."
        return None

    def resolver_fechar(texto: str) -> tuple[str, str] | None:
        if fechar_pendente[0] is None:
            return None
        tipo_f, nome_f, rotulo_f, ids_f = fechar_pendente[0]
        fechar_pendente[0] = None
        decisao = memoria_fatos.resposta_confirmacao(texto, verbos=_verbos_fechar)
        if decisao is True:
            if tipo_f == "aba":
                ponte = midia.ponte_ativa()
                if ponte is not None and ponte.fechar_abas_ids(ids_f):
                    return f"fechar aba {nome_f} confirmado", f"Fechando {rotulo_f}, senhor."
                return f"fechar aba {nome_f} falhou", f"Não consegui fechar {rotulo_f}, senhor."
            if fechar_escopos(nome_f):
                return f"fechar {nome_f} confirmado", f"Fechando {rotulo_f}, senhor."
            return f"fechar {nome_f} falhou", f"Não consegui fechar {rotulo_f}, senhor."
        if decisao is False:
            cat = f"fechar aba {nome_f} cancelado" if tipo_f == "aba" else f"fechar {nome_f} cancelado"
            return cat, "Certo, não fechei, senhor."
        return None
    turnos_agenda = int(cfg.get("llm_nuvem", {}).get("turnos_agenda", 2))
    turno_n = [0]            # turnos processados nesta sessão
    agenda_no_turno = [-99]  # último turno que pôs a agenda no histórico
    ultimo_rag: list = ["", -99]  # [bloco_rag, turno_n] para perguntas de acompanhamento

    def _prompt_atual() -> str:
        bloco = fatos.bloco_prompt(max_fatos_prompt) if fatos is not None else ""
        base = prompt_base.strip()
        return f"{base}\n\n{bloco}" if bloco else base

    memoria = Memoria(_prompt_atual(), int(s.get("max_trocas", 10)))
    try:  # relida a cada sessão: editar o agenda.toml não exige reiniciar o serviço
        aulas = agenda.carregar_agenda(RAIZ / cfg.get("agenda", {}).get("arquivo", "agenda.toml"))
    except (ValueError, OSError) as e:  # tomllib.TOMLDecodeError é ValueError
        print(f"  ⚠ agenda ignorada: {e}")
        aulas = None
    det = DetectorPalmas(cfg)
    lim = float(cfg["gravacao"]["silencio_rms"])
    nivel_mic = nivel_voz = None
    if tela is not None:
        def nivel_mic(rms: float) -> None:
            # 0 abaixo de metade do limiar de silêncio; 1 em ~3,5x o limiar.
            tela.nivel("mic", (rms - 0.5 * lim) / (3 * lim))

        def nivel_voz(valor: float) -> None:
            tela.nivel("voz", valor)

    fim_fala = [time.monotonic()]  # quando o Jarvis parou de falar (para a medida ouvir_s)
    it = cfg.get("interrupcao", {})
    interromper = bool(it.get("ativo", True))
    pre_fala_s = float(it.get("pre_fala_s", 0.6))
    interrupcao: list[str | None] = [None]  # "palmas"/"voz" da última fala ou espera do LLM

    def novo_interruptor() -> Interruptor:
        modo = it.get("voz", "fone")
        com_voz = modo == "sempre" or (modo == "fone" and fone_conectado() is True)
        return Interruptor(cfg, com_voz, mic.taxa, mic.amostras_bloco,
                           limiar_palmas=det.limiar)

    def avisar_interrupcao(motivo: str, quando: str) -> None:
        print(f"  ✋ interrompido ({motivo}, {quando})")
        if tela is not None:
            tela.estado("ouvindo")

    def dizer(texto: str, interrompivel: bool = True, privado: bool = False,
              permissao: bool = False, atualizar_fim: bool = True) -> bool:
        """Fala (e mostra) `texto`. False só se a voz falhou. `permissao`: frase de
        permissão, pela voz de voz_permissao (local, ou a normal com voz_nuvem)."""
        ok = True
        if texto != NAO_ENTENDI:  # "repete" depois do "não entendi" repete a resposta de antes
            ultima_fala[0] = texto
            ultima_privada[0] = privado
        print(f"\nJarvis: {'(resposta privada; fora do log)' if privado else texto}\n")
        if tela is not None:
            tela.mensagem("jarvis", texto)
            tela.estado("falando")
        if voz is not None:
            with mcp_voz.TRAVA_FALA:  # espera um aviso em curso, antes de armar a vigia
                vigia = novo_interruptor() if interrompivel and interromper else None
                if vigia is not None:
                    mic.vigiar(vigia, pre_fala_s)
                try:
                    (voz_permissao(voz, pcfg) if permissao else voz).falar(
                        texto, ao_nivel=nivel_voz,  # bloqueia; a escuta só vigia
                        parar=mic.interrompido if vigia is not None else None)
                except Exception as e:
                    ok = False
                    print(f"  ⚠ Voz falhou: {e}. Seguindo só com texto.")
                if vigia is not None:
                    motivo = mic.parar_vigia()
                    if verboso:
                        print(f"  (vigia: RMS máx {vigia.rms_max:.3f}, limiar "
                              f"{vigia.limiar:.3f}, voz {'sim' if vigia.voz else 'não'})")
                    if motivo:
                        interrupcao[0] = motivo
                        avisar_interrupcao(motivo, "falando")
        if atualizar_fim:
            fim_fala[0] = time.monotonic()
        return ok

    def pensar(funcao: Callable[[], str]) -> str | None:
        """Roda `funcao` (o LLM) vigiando o microfone; None se o senhor interromper (a
        resposta que chegar depois é descartada)."""
        if not interromper:
            return funcao()
        mic.vigiar(novo_interruptor(), pre_fala_s)
        caixa: dict = {}
        pronto = threading.Event()

        def rodar() -> None:
            try:
                caixa["r"] = funcao()
            except BaseException as e:  # repassado na thread da sessão
                caixa["e"] = e
            finally:
                pronto.set()

        threading.Thread(target=rodar, name="llm", daemon=True).start()
        while not pronto.wait(0.01) and not mic.interrompido.is_set():
            pass
        motivo = mic.parar_vigia()
        if motivo and not pronto.is_set():
            interrupcao[0] = motivo
            avisar_interrupcao(motivo, "pensando")
            return None
        # resposta pronta: vale ela (uma fala que começou junto é pega pela vigia da fala)
        mic.silenciar()
        if "e" in caixa:
            raise caixa["e"]
        return caixa["r"]

    def responder_streaming(pergunta: str, msgs_envio: list[dict],
                            motivos_f: frozenset[str], t0: float,
                            respostas: list[str], privada: bool,
                            medidas: dict) -> None:
        """Consome conversar_stream numa thread e fala frase a frase com trava e vigia."""
        fila: queue.Queue = queue.Queue()
        cancelar = threading.Event()
        t_fim_llm: list[float | None] = [None]

        def produtor() -> None:
            gen = None
            try:
                gen = conversar_stream(cfg, pergunta, msgs_envio, motivos=motivos_f)
                for f in gen:
                    if cancelar.is_set():
                        break
                    fila.put(("frase", f))
            except BaseException as e:
                fila.put(("erro", e))
            finally:
                t_fim_llm[0] = time.monotonic()
                if gen is not None and hasattr(gen, "close"):
                    try:
                        gen.close()
                    except BaseException:
                        pass
                fila.put(("fim", None))

        # Inicia o LLM antes de falar respostas já prontas (comandos) para sobrepor latência.
        threading.Thread(target=produtor, name="llm-stream", daemon=True).start()

        if respostas:
            dizer(" ".join(respostas), privado=privada, atualizar_fim=False)
            if "fala_1a" not in medidas and getattr(voz, "ultima_medida", None):
                medidas["fala_1a"] = dict(voz.ultima_medida)
            if interrupcao[0]:
                cancelar.set()
                fim_fala[0] = time.monotonic()
                return

        def proximo_evento() -> tuple[str, object]:
            try:
                return fila.get_nowait()
            except queue.Empty:
                pass
            if not interromper:
                return fila.get()
            mic.vigiar(novo_interruptor(), pre_fala_s)
            item: tuple[str, object] | None = None
            while not mic.interrompido.is_set():
                try:
                    item = fila.get(timeout=0.01)
                    break
                except queue.Empty:
                    pass
            motivo_it = mic.parar_vigia()
            if item is None and motivo_it:
                interrupcao[0] = motivo_it
                avisar_interrupcao(motivo_it, "pensando")
                return ("interrompido", None)
            mic.silenciar()
            return item if item is not None else fila.get()

        max_frases = int(cfg["servidor"].get("max_frases", 2))
        faladas: list[str] = []
        n_frases = 0
        reprovou = False
        interrompido_turno = False
        while True:
            tipo, dado = proximo_evento()
            if tipo == "interrompido":
                cancelar.set()
                interrompido_turno = True
                break
            if tipo == "fim":
                break
            if tipo == "erro":
                cancelar.set()
                if not faladas:
                    if isinstance(dado, cliente_llm.SemLLM):
                        print(f"  ⚠ {dado}")
                        respostas.append(SEM_LLM)
                        dizer(SEM_LLM if len(respostas) > 1 else " ".join(respostas),
                              privado=privada)
                        return
                    raise dado  # type: ignore[misc]
                if isinstance(dado, cliente_llm.SemLLM):
                    break
                raise dado  # type: ignore[misc]
            bruta_limpa = encurtar_resposta(str(dado), 0)
            if not bruta_limpa:
                continue
            if "llm_1a_frase_s" not in medidas:
                medidas["llm_1a_frase_s"] = time.monotonic() - t0
                medidas["t_resposta"] = time.monotonic()
            texto_antes = " ".join(faladas)
            candidato = f"{texto_antes} {bruta_limpa}" if texto_antes else bruta_limpa
            encurtado = encurtar_resposta(candidato, max_frases)
            if not encurtado or encurtado == texto_antes:
                cancelar.set()
                break
            frase = (encurtado[len(texto_antes):].lstrip()
                     if texto_antes and encurtado.startswith(texto_antes) else encurtado)
            if not frase:
                cancelar.set()
                break
            if afirma_acao(frase):
                cancelar.set()
                reprovou = True
                print("  turno: LLM sem ferramenta")
                recusa = "Não consegui fazer isso, senhor. Tente pedir de outro jeito."
                respostas.append(recusa)
                dizer(recusa, privado=privada, atualizar_fim=False)
                break
            privada_frase = privada or (fatos is not None and fatos.fato_reutilizado(frase) is not None)
            dizer(frase, privado=privada_frase, atualizar_fim=False)
            if "fala_1a" not in medidas and getattr(voz, "ultima_medida", None):
                medidas["fala_1a"] = dict(voz.ultima_medida)
            faladas.append(frase)
            n_frases = max(len(faladas), len(_FIM_DE_FRASE.split(encurtado)))
            if interrupcao[0]:
                cancelar.set()
                interrompido_turno = True
                break
            if max_frases > 0 and n_frases >= max_frases:
                cancelar.set()
                break

        if faladas or reprovou or respostas:
            fim_fala[0] = time.monotonic()
        if interrompido_turno:
            return
        medidas["llm_s"] = (t_fim_llm[0] or time.monotonic()) - t0
        if verboso:
            print(f"  (chat {cliente_llm._ULTIMO_LLM} {medidas['llm_s']:.1f}s; "
                  f"{len(memoria.trocas)} trocas na memória)")
        if reprovou:
            ultima_fala[0] = " ".join(respostas)
            ultima_privada[0] = privada
            if verboso:
                mostrar_turno(medidas, voz)
            return
        texto_completo = " ".join(faladas)
        memoria.registrar(pergunta, texto_completo)
        fato_usado = (fatos.fato_reutilizado(texto_completo)
                      if fatos is not None and texto_completo else None)
        if fato_usado is not None:
            privada = True
            print(f"  (resposta com fato da memória, categoria {fato_usado.categoria}; "
                  f"{len(texto_completo)} caracteres)")
        if not texto_completo:
            fallback = "Desculpe, senhor, não tenho resposta para isso."
            medidas["t_resposta"] = medidas.get("t_resposta") or time.monotonic()
            respostas.append(fallback)
            dizer(fallback, privado=privada)
        else:
            respostas.append(texto_completo)
        ultima_fala[0] = " ".join(respostas)
        ultima_privada[0] = privada
        if verboso:
            mostrar_turno(medidas, voz)

    def resumo_do_dia() -> None:
        """Primeira sessão do dia: o que falta hoje (Routinely + aulas). Só marca o dia
        como resumido se o Routinely respondeu; senão tenta de novo na próxima sessão."""
        r = cfg.get("routinely", {})
        if cliente_llm._ROUTINELY is None or not r.get("resumo_primeira_sessao", True):
            return
        agora = agora_no_fuso(cfg["servidor"].get("fuso") or "America/Manaus")
        if routinely.ja_resumiu(agora.date()):
            return
        dados = cliente_llm._ROUTINELY.obter(agora.date(), float(r.get("espera_s", 8)))
        if dados is None:
            print("  (resumo do dia adiado: Routinely sem resposta)")
            return
        print("  turno: resumo do dia")  # categoria; a rotina não vai para o log
        fala = routinely.resumo(dados, aulas, agora.date(), "Hoje",
                                a_partir_de=routinely.agora_minutos(agora))
        clima, lembs = extras_briefing(agora)
        dizer(briefing.montar([fala, clima, lembs]), privado=lembs is not None)  # lembrete fora do log
        memoria.registrar("O que eu tenho hoje?", briefing.montar(
            [fala + " " + routinely.lista_completa(dados, aulas, agora.date()), clima]))
        agenda_no_turno[0] = turno_n[0]
        routinely.marcar_resumo(agora.date())

    def extras_briefing(agora) -> tuple[str | None, str | None]:
        """(tempo de hoje, lembretes de hoje) para o briefing; None no que estiver
        desligado ou fora do ar."""
        b = cfg.get("briefing", {})
        clima = None
        if tempo_ativo and b.get("tempo", True):
            clima = tempo.atender(cfg, "hoje")
            if clima == tempo.ERRO_FALADO:
                clima = None
        lembs = None
        if repo_lemb is not None and b.get("lembretes", True):
            try:
                itens = repo_lemb.listar_pendentes()
            except (RuntimeError, OSError, sqlite3.Error) as e:
                print(f"  ⚠ briefing: lembretes falharam: {type(e).__name__}")
                itens = []
            lembs = briefing.lembretes_hoje([(i.quando, i.texto) for i in itens], agora)
        return clima, lembs

    def acao_memoria(acao: str, conteudo: str) -> tuple[str, str, bool]:
        """Pedido de memória já reconhecido; mesmo retorno de acao_local."""
        categoria, fala, mudou = memoria_fatos.despachar(acao, conteudo, fatos, confirmacao,
                                                         confirmar_memoria)
        if mudou:
            memoria.system = _prompt_atual()
        return categoria, fala, False

    def abrir_comando(cmd_alvo) -> None:
        url_alvo = url_comando(cmd_alvo)
        ponte = midia.ponte_ativa()
        if url_alvo is not None and ponte is not None:
            rot_alvo = "a pesquisa" if cmd_alvo.nome == "pesquisa" else rotulo_comando(cmd_alvo)
            try:
                if ponte.abrir_url(url_alvo, chave=cmd_alvo.nome, rotulo=rot_alvo):
                    return
            except ValueError:
                pass
        executar_comando(cmd_alvo)

    def acao_local(parte: str) -> tuple[str, str, bool | str] | None:
        """Executa uma parte da fala sem o LLM, se for ação local, e devolve (categoria
        para o log, resposta falada, guardar na memória: True guarda a resposta, um texto
        guarda esse texto no lugar dela); senão None. Mesma ordem de
        antes: comando, pesquisa, conta, hora (se não for agenda), agenda."""
        pedido_mem = memoria_fatos.intencao(parte) if fatos is not None else None
        if pedido_mem is not None and pedido_mem[0] != "listar":
            return acao_memoria(*pedido_mem)  # antes de tudo: o resto da frase é o fato
        cmd = achar_comando(comandos, parte)  # comandos fixos ANTES do LLM
        if cmd is not None:
            try:
                abrir_comando(cmd)
                return f"comando {cmd.nome}", cmd.resposta, False  # nome da tabela, não a fala
            except (RuntimeError, OSError, ValueError) as e:
                print(f"  ⚠ comando {cmd.nome} falhou: {e}")
                return f"comando {cmd.nome}", "Não consegui executar esse comando, senhor.", False
        cmd_fechar = pedido_fechar(comandos, parte)
        if cmd_fechar is not None:
            rotulo = rotulo_comando(cmd_fechar)
            if url_comando(cmd_fechar) is not None:
                ponte = midia.ponte_ativa()
                if ponte is None or not ponte.conectada():
                    return (f"fechar aba {cmd_fechar.nome} sem_extensao",
                            "A extensão do Chrome não está conectada para fechar abas, senhor.", False)
                ativos_aba = ponte.abas_ativas(cmd_fechar.nome)
                if not ativos_aba:
                    return (f"fechar aba {cmd_fechar.nome} inativo",
                            f"Não fui eu que abri {rotulo}, ou a aba já foi fechada, senhor.", False)
                ids_pin = tuple(tid for tid, _ in ativos_aba)
                fechar_pendente[0] = ("aba", cmd_fechar.nome, rotulo, ids_pin)
                return (f"fechar aba {cmd_fechar.nome} pendente",
                        f"Fecho {rotulo} no Chrome, senhor?", False)
            if not cmd_fechar.fechar:
                return f"fechar {cmd_fechar.nome} recusado", "Esse eu não fecho por voz, senhor.", False
            if not em_servico():
                return f"fechar {cmd_fechar.nome} fora_servico", "Só consigo fechar rodando como serviço, senhor.", False
            if not escopos_ativos(cmd_fechar.nome):
                return (f"fechar {cmd_fechar.nome} inativo",
                        f"Não fui eu que abri {rotulo}, ou ele já foi fechado, senhor.", False)
            fechar_pendente[0] = ("escopo", cmd_fechar.nome, rotulo, ())
            sufixo = "inteira" if rotulo.lower().startswith("a ") else "inteiro"
            return (f"fechar {cmd_fechar.nome} pendente",
                    f"Isso fecha {rotulo} {sufixo}, inclusive outras janelas. Confirma, senhor?", False)
        aba_gen = pedido_fechar_aba(parte)
        if aba_gen is not None:
            chave_aba, rotulo_aba = aba_gen
            ponte = midia.ponte_ativa()
            if ponte is None or not ponte.conectada():
                return (f"fechar aba {chave_aba} sem_extensao",
                        "A extensão do Chrome não está conectada para fechar abas, senhor.", False)
            ativos_aba = ponte.abas_ativas(chave_aba)
            if not ativos_aba:
                msg_inativo = (
                    "Não há nenhuma aba aberta por mim no Chrome, senhor."
                    if chave_aba in ("_ultima", "_todas")
                    else f"Não fui eu que abri {rotulo_aba}, ou a aba já foi fechada, senhor."
                )
                return f"fechar aba {chave_aba} inativo", msg_inativo, False
            ids_pin = tuple(tid for tid, _ in ativos_aba)
            if chave_aba == "_ultima" or (chave_aba == "_todas" and len(ativos_aba) == 1):
                rotulo_exib = ativos_aba[0][1]
            elif chave_aba == "_todas":
                rotulo_exib = f"as {len(ativos_aba)} abas que eu abri"
            else:
                rotulo_exib = rotulo_aba
            fechar_pendente[0] = ("aba", chave_aba, rotulo_exib, ids_pin)
            return (f"fechar aba {chave_aba} pendente",
                    f"Fecho {rotulo_exib} no Chrome, senhor?", False)
        consulta = acoes.consulta_pesquisa(parte) if pesquisa else None
        if consulta is not None:
            try:
                cmd_p = acoes.comando_pesquisa(cfg, consulta)
                abrir_comando(cmd_p)
                resposta = cmd_p.resposta
            except (RuntimeError, OSError, ValueError) as e:
                print(f"  ⚠ pesquisa falhou: {e}")
                resposta = "Não consegui abrir a pesquisa, senhor."
            # Fora da memória, como os comandos: com "Pesquisando X" no histórico, o LLM
            # passava a responder "Pesquisando..." sem abrir nada.
            return "pesquisa", resposta, False
        resultado_conta = acoes.conta(parte)
        if resultado_conta is not None:
            return "conta", resultado_conta, True
        acao_midia = midia.intencao(parte)
        if acao_midia is not None:
            return f"midia {acao_midia}", midia.executar(acao_midia), False
        vol_midia = midia.pedido_volume(parte)
        if vol_midia is not None:
            return f"midia volume {vol_midia[0]}", midia.executar_volume(*vol_midia), False
        musica = midia.pedido_tocar(parte)
        if musica is not None:
            return "midia tocar", midia.tocar_musica(cfg, musica, executar_comando), False
        acao_pc = pc.intencao(parte) if pc_ativo else None  # frase inteira: não pega "desliga a música"
        if acao_pc in ("desligar", "reiniciar"):
            energia_pendente[0] = acao_pc  # nunca executa direto: pergunta e espera o "sim"
            return f"pc {acao_pc} pendente", pc.PERGUNTAS_ENERGIA[acao_pc], False
        if acao_pc is not None:
            return f"pc {acao_pc}", pc.executar(acao_pc, cfg_pc), False
        if repo_lemb is not None:
            fuso_l = cfg["servidor"].get("fuso") or "America/Manaus"
            acao_l = lembretes.intencao_gerenciar(parte)
            if acao_l == "listar":
                agora_l = agora_no_fuso(fuso_l)
                return "lembrete listar", lembretes.formatar_lista(repo_lemb.listar_pendentes(), agora_l), False
            if acao_l in ("cancelar_um", "cancelar_timer"):
                removido = repo_lemb.cancelar_ultimo(preferir_timer=(acao_l == "cancelar_timer"))
                if removido is None:
                    return "lembrete cancelar", lembretes.formatar_cancelamento(0), False
                msg_c = "Timer cancelado, senhor." if removido.tipo == "timer" else "Lembrete cancelado, senhor."
                return "lembrete cancelar", msg_c, False
            if acao_l == "cancelar_todos":
                pendentes = repo_lemb.listar_pendentes()
                if len(pendentes) <= 1:
                    return "lembrete cancelar", lembretes.formatar_cancelamento(repo_lemb.cancelar_todos()), False
                cancelar_lembretes_pendente[0] = True
                return (
                    "lembrete cancelar pendente",
                    f"Você tem {len(pendentes)} lembretes pendentes. Cancela todos, senhor?",
                    False,
                )
            agora_l = agora_no_fuso(fuso_l)
            novo_l = lembretes.intencao_detalhada(parte, agora_l)
            if novo_l is not None:
                if not lembretes_disparador_ativo:
                    return "lembrete indisponivel", "Não consigo disparar lembretes sem voz ativa, senhor.", False
                quando_l, texto_l, tipo_l = novo_l
                try:
                    repo_lemb.adicionar(quando_l, texto_l, tipo=tipo_l)
                    return "lembrete criar", lembretes.formatar_confirmacao(quando_l, agora_l), False
                except lembretes.LimiteLembretesError:
                    return "lembrete criar", "Você já atingiu o limite de lembretes pendentes, senhor.", False
                except (RuntimeError, OSError, sqlite3.Error) as e:
                    print(f"  ⚠ lembrete falhou: {e}")
                    return "lembrete criar", "Não consegui salvar esse lembrete, senhor.", False
        if pedido_mem is not None:  # "listar": depois de comando, pesquisa e conta
            return acao_memoria(*pedido_mem)
        cidade_tempo = str(cfg.get("tempo", {}).get("cidade", "Manaus"))
        pergunta_tempo = tempo.intencao(parte, cidade=cidade_tempo) if tempo_ativo else None
        if pergunta_tempo is not None:
            return "tempo", tempo.atender(cfg, pergunta_tempo), True
        if briefing.intencao(parte):
            # "Bom dia, Jarvis" / "resumo do dia": rotina + tempo + lembretes de hoje, a
            # qualquer hora. A memória (vai ao LLM) leva rotina e tempo, nunca os lembretes.
            agora_b = agora_no_fuso(cfg["servidor"].get("fuso") or "America/Manaus")
            rotina = completa = None
            if cliente_llm._ROUTINELY is not None:
                dados_b = cliente_llm._ROUTINELY.obter(agora_b.date(), float(cfg["routinely"].get("espera_s", 8)))
                if dados_b is not None:
                    rotina = routinely.resumo(dados_b, aulas, agora_b.date(), "Hoje",
                                              a_partir_de=routinely.agora_minutos(agora_b))
                    completa = rotina + " " + routinely.lista_completa(dados_b, aulas, agora_b.date())
                    routinely.marcar_resumo(agora_b.date())  # não repete na próxima sessão
            clima, lembs = extras_briefing(agora_b)
            guardar = briefing.montar([completa, clima]) if (completa or clima) else False
            return "briefing", briefing.montar([rotina, clima, lembs]), guardar
        pergunta_agenda = agenda.intencao(parte)
        fuso = cfg["servidor"].get("fuso") or "America/Manaus"
        if pergunta_agenda is None and agenda.pergunta_hora(parte):
            return "hora", agenda.responder_hora(agora_no_fuso(fuso)), False
        if pergunta_agenda is not None:
            agora = agora_no_fuso(fuso)
            if cliente_llm._ROUTINELY is not None and pergunta_agenda in ("hoje", "amanha"):
                # Rotina do Routinely + aulas do agenda.toml numa linha do tempo; se a API
                # não responder a tempo, cai nas aulas do agenda.toml.
                dia = agora.date() if pergunta_agenda == "hoje" else routinely.amanha(agora.date())
                dados = cliente_llm._ROUTINELY.obter(dia, float(cfg["routinely"].get("espera_s", 8)))
                if dados is not None:
                    rotulo = "Hoje" if pergunta_agenda == "hoje" else "Amanhã"
                    # "à noite", "a partir das 4 da tarde": só esse pedaço do dia.
                    janela = agenda.periodo(parte, routinely.agora_minutos(agora))
                    fala = routinely.resumo(dados, aulas, dia, rotulo, janela=janela)
                    # A memória leva a agenda inteira: sem ela o LLM inventava o
                    # "mais um compromisso" que a fala não detalhou.
                    return ("agenda", fala,
                            fala + " " + routinely.lista_completa(dados, aulas, dia, rotulo))
            if aulas is None:
                return "agenda", ("Não encontrei a agenda, senhor. Crie o agenda.toml a partir "
                                  "do agenda.exemplo.toml."), True
            return "agenda", agenda.responder(pergunta_agenda, aulas, agora), True
        return None

    if tela is not None:
        tela.limpar()
        tela.estado("falando")
        if cfg.get("tela", {}).get("abrir_janela", True):
            tela.abrir_janela()
    print("🟢 Sessão aberta: encerre com 'encerrar', duas palmas ou silêncio.")
    motivo = ["interrompida"]
    desarmou = [False]
    ultimo = [time.monotonic()]
    cpu_ini: float | None = None  # CPU do Chrome medida a partir da 1ª escuta (sem a abertura)
    t_janela = 0.0
    g = cfg["gravacao"]
    eco = float(s.get("eco_s", 0.4))

    def fala_privada(texto: str) -> str | None:
        """Retorna rótulo mascarado se a fala (ou alguma parte composta) contém memória ou lembrete."""
        fuso_p = cfg["servidor"].get("fuso") or "America/Manaus"
        agora_p = agora_no_fuso(fuso_p)
        candidatos = [texto]
        partes_div = acoes.dividir_pedidos(texto)
        if len(partes_div) > 1:
            candidatos.extend(partes_div)
        for p in candidatos:
            if fatos is not None and memoria_fatos.intencao(p) is not None:
                return "(pedido de memória; fora do log)"
            if repo_lemb is not None and (
                lembretes.intencao(p, agora_p) is not None or lembretes.parece_lembrete(p)
                or lembretes.menciona_lembrete(p)
            ):
                return "(pedido de lembrete; fora do log)"
        return None

    def processar_texto(texto: str, medidas: dict) -> bool:
        """Processa um turno já transcrito e filtrado. Retorna True para encerrar a sessão."""
        fuso_p = cfg["servidor"].get("fuso") or "America/Manaus"
        mascara = fala_privada(texto)
        print(f"  Você: {mascara if mascara is not None else texto}")
        if tela is not None:
            tela.mensagem("voce", mascara if mascara is not None else texto)
        # Desligamento armado: "cancela"/"para"/"pode parar" desarmam ANTES de tudo (até do
        # encerramento e do eh_parar) e zeram as outras pendências.
        if pc.desligamento_pendente() is not None and pc.eh_cancelar_desligamento(texto):
            medidas["sem_llm"] = "pc"
            medidas["t_resposta"] = time.monotonic()
            if cancelar_armado():
                if verboso:
                    mostrar_turno(medidas, voz)
                return False
        if eh_encerramento(cfg, texto):
            print("  turno: encerra")
            motivo[0] = "pedido"
            dizer(fim_com_energia(s.get("despedida", "Até logo, senhor.")), interrompivel=False)
            return True
        if eh_desarmar(cfg, texto):
            print("  turno: desarmar")
            desarmou[0] = True
            medidas["sem_llm"] = "desarmar"
            medidas["t_resposta"] = time.monotonic()
            dizer("Certo, senhor, só palmas.")
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo[0] = time.monotonic()
            return False
        if eh_parar(texto):
            print("  turno: parar")  # "para", "chega", "espera": só volta a ouvir
            limpar_pendencias()
            ultimo[0] = time.monotonic()
            return False
        if eh_repetir(texto):
            print("  turno: repetir")
            ultimo[0] = time.monotonic()
            dizer(ultima_fala[0] or "Ainda não disse nada, senhor.", privado=ultima_privada[0])
            return False
        status = acoes.pergunta_status(texto)
        if status == "uso":  # C7: números do statusLine do Claude Code, sem LLM
            print("  turno: uso")
            medidas["sem_llm"] = "uso"
            medidas["t_resposta"] = time.monotonic()
            dizer(uso_claude.frase_uso(uso_claude.ler_uso(uso_claude.caminho_padrao()),
                                       agora_no_fuso(fuso_p)))
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo[0] = time.monotonic()
            return False
        if status == "pendentes":  # C6
            print("  turno: pendentes")
            medidas["sem_llm"] = "pendentes"
            medidas["t_resposta"] = time.monotonic()
            if not perm_ativa:
                dizer(PENDENTES_DESLIGADO)
            elif avisos.pedido_pendente() is not None:
                atender_pedido()  # repete a frase e escuta: mesmas regras de atender_permissao
            else:
                dizer(avisos.frase_pendentes())  # só contagens e agentes, nunca o comando
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo[0] = time.monotonic()
            return False
        llm_ped = acoes.pedido_llm(texto)
        if llm_ped is not None:
            print("  turno: provedor")
            limpar_pendencias()
            medidas["sem_llm"] = "provedor"
            medidas["t_resposta"] = time.monotonic()
            if llm_ped == "qual":
                if (
                    cliente_llm._PROVEDOR == "claude"
                    and (cliente_llm._CLAUDE is None or not cliente_llm._CLAUDE.disponivel())
                ):
                    reserva = "pelo Gemini" if cliente_llm._NUVEM is not None else "pelo modelo local"
                    fala_llm = f"O Claude está em pausa, senhor. Por enquanto respondo {reserva}."
                else:
                    rotulos = {"claude": "o Claude", "gemini": "o Gemini", "local": "o modelo local"}
                    rotulo = rotulos.get(cliente_llm._PROVEDOR, cliente_llm._PROVEDOR)
                    fala_llm = f"Estou usando {rotulo}, senhor."
            elif cliente_llm.definir_provedor(llm_ped):
                if llm_ped == "claude":
                    cliente_llm.aquecer_claude()
                falas_troca = {
                    "claude": "Certo, senhor, agora converso pelo Claude.",
                    "gemini": "Certo, senhor, agora converso pelo Gemini.",
                    "local": "Certo, senhor, agora uso só o modelo local.",
                }
                fala_llm = falas_troca[llm_ped]
            else:
                fala_llm = "Esse modelo não está disponível agora, senhor."
            dizer(fala_llm)
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo[0] = time.monotonic()
            return False
        resolvido_e = resolver_energia(texto)
        if resolvido_e is not None:
            categoria_e, fala_e, agendar_e = resolvido_e
            print(f"  turno: {categoria_e}")
            medidas["sem_llm"] = "pc"
            medidas["t_resposta"] = time.monotonic()
            dizer(fala_e)
            if agendar_e is not None:  # o prazo conta depois do aviso falado
                pc.agendar_desligamento(agendar_e, cfg_pc)
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo[0] = time.monotonic()
            return False
        resolvido_f = resolver_fechar(texto)
        if resolvido_f is not None:
            categoria_f, fala_f = resolvido_f
            print(f"  turno: {categoria_f}")
            medidas["sem_llm"] = "fechar"
            medidas["t_resposta"] = time.monotonic()
            dizer(fala_f)
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo[0] = time.monotonic()
            return False
        resolvido_l = resolver_cancelar_lembretes(texto)
        if resolvido_l is not None:
            categoria_l, fala_l = resolvido_l
            print(f"  turno: {categoria_l}")
            medidas["sem_llm"] = "lembrete"
            medidas["t_resposta"] = time.monotonic()
            dizer(fala_l)
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo[0] = time.monotonic()
            return False
        if fatos is not None:
            resolvido = confirmacao.resolver(texto, fatos)
            if resolvido is not None:
                categoria_m, fala_m, mudou = resolvido
                if mudou:
                    memoria.system = _prompt_atual()
                print(f"  turno: {categoria_m}")  # categoria, nunca o fato
                medidas["sem_llm"] = "memoria"
                medidas["t_resposta"] = time.monotonic()
                dizer(fala_m)
                if verboso:
                    mostrar_turno(medidas, voz)
                ultimo[0] = time.monotonic()
                return False
        turno_n[0] += 1
        # Uma fala pode ter vários pedidos ("pesquisa X e abre o GitHub"): cada parte vai
        # ao despacho local; as que não forem ações locais seguem juntas para o LLM.
        if ((fatos is not None and memoria_fatos.ocupa_fala_inteira(texto))
                or (repo_lemb is not None and lembretes.ocupa_fala_inteira(texto, agora_no_fuso(fuso_p)))):
            partes = [texto]
        else:
            partes = [p for parte in acoes.dividir_pedidos(texto)
                      for p in expandir_abrir(comandos, parte)]
        if len(partes) > 1:
            print(f"  ({len(partes)} pedidos na mesma fala)")
        respostas: list[str] = []
        resto: list[str] = []
        categorias: list[str] = []
        privada = False
        i_energia: int | None = None  # índice da pergunta de desligar em `respostas`
        for parte in partes:
            feito = acao_local(parte)
            if feito is None:
                resto.append(parte)
                continue
            categoria, resposta, guardar = feito
            if categoria in ("pc desligar pendente", "pc reiniciar pendente"):
                i_energia = len(respostas)
            privada = privada or categoria in (
                "memoria pendente", "memoria listar", "midia tocando", "midia tocar",
                "lembrete listar", "briefing",
            )
            print(f"  turno: {categoria}")  # categoria, nunca o texto
            categorias.append(categoria.split()[0])
            if guardar:  # o LLM vê a resposta (ou o texto dado) nos próximos turnos
                memoria.registrar(parte, guardar if isinstance(guardar, str) else resposta)
            respostas.append(resposta)
        # Uma pendência por vez: desligar/reiniciar junto com outra pergunta na mesma fala
        # (fechar, lembretes, memória) é retirado; a outra pergunta fica.
        if energia_pendente[0] is not None and (
                fechar_pendente[0] is not None or cancelar_lembretes_pendente[0]
                or confirmacao.pendente is not None):
            energia_pendente[0] = None
            print("  turno: pc pendente descartado (outra pergunta na mesma fala)")
            if i_energia is not None:
                respostas[i_energia] = PC_UM_DE_CADA_VEZ
        if "agenda" in categorias:
            agenda_no_turno[0] = turno_n[0]
        if resto:
            print("  turno: LLM")
            if tela is not None:
                tela.estado("pensando")
            pergunta = texto if not respostas else " e ".join(resto)
            t0 = time.monotonic()
            msgs = memoria.mensagens(pergunta, com_data(cfg, pergunta))
            rota = skills.rotear(cfg, pergunta, tools)
            extra_turno = rota.instrucao
            motivos: set[str] = set()
            if turno_n[0] - agenda_no_turno[0] <= turnos_agenda:
                motivos.add("agenda")
            bloco_rag = ""
            if indice_rag is not None and "notas" in rota.skills:
                trechos_rag = indice_rag.buscar(pergunta, limite=max_trechos_rag,
                                                min_cobertura=min_cobertura_rag)
                bloco_rag = rag_fts.formatar_contexto(trechos_rag, max_chars=max_chars_rag)
                if bloco_rag:
                    extra_turno = f"{extra_turno}\n\n{bloco_rag}".strip()
                    motivos.add("rag")
                    ultimo_rag[:] = [bloco_rag, turno_n[0]]
                    if verboso:
                        print(f"  (RAG FTS5: {len(trechos_rag)} trecho(s))")
            if not bloco_rag and indice_rag is not None:
                if (not rota.ferramentas and ultimo_rag[0]
                        and turno_n[0] - ultimo_rag[1] <= turnos_rag
                        and rag_fts.eh_continuacao(pergunta, ultimo_rag[0])):
                    extra_turno = f"{extra_turno}\n\n{ultimo_rag[0]}".strip()
                    if verboso:
                        print("  (RAG FTS5: continuação do turno anterior)")
                elif ultimo_rag[0]:
                    # Assunto mudou (ex.: "me conta uma piada"): descarta notas para não vazar depois.
                    ultimo_rag[:] = ["", -99]
            msgs_envio = skills.aplicar_instrucao(msgs, extra_turno)
            if verboso:
                print(f"  (skills: {', '.join(rota.skills)}; "
                      f"{len(rota.ferramentas)}/{len(tools or [])} tools)")
            ferr = rota.ferramentas or None
            motivos_f = frozenset(motivos)
            if bool(cfg["servidor"].get("streaming", False)) and ferr is None:
                responder_streaming(pergunta, msgs_envio, motivos_f, t0,
                                    respostas, privada, medidas)
                ultimo[0] = time.monotonic()
                return False
            try:
                resposta = pensar(lambda: conversar(cfg, pergunta, msgs_envio,
                                                    ferramentas=ferr, motivos=motivos_f))
            except cliente_llm.SemLLM as e:
                # Gemini e local fora: avisa e segue a sessão (a próxima pergunta tenta de novo).
                print(f"  ⚠ {e}")
                respostas.append(SEM_LLM)
                dizer(" ".join(respostas), privado=privada)
                ultimo[0] = time.monotonic()
                return False
            if resposta is None:  # interrompido pensando: nada na memória nem na fala
                ultimo[0] = time.monotonic()
                return False
            medidas["llm_s"] = time.monotonic() - t0
            if verboso:
                print(f"  (chat {cliente_llm._ULTIMO_LLM} {time.monotonic() - t0:.1f}s; "
                      f"{len(memoria.trocas)} trocas na memória)")
            chamadas = resposta.get("tool_calls", []) if isinstance(resposta, dict) else []
            if chamadas:
                # O modelo escolheu; o código valida e executa (lista fechada). Fora da
                # memória, como os comandos: o histórico com "Abrindo..." ensinava o
                # modelo a responder em texto em vez de chamar a ferramenta.
                for nome, fala in ferramentas.executar(cfg, chamadas, pergunta, abrir_comando,
                                                       pedir_confirmacao=lambda a: pedir_energia(a, pergunta),
                                                       repo_lembretes=repo_ferr):
                    print(f"  turno: ferramenta {nome}")  # o nome, nunca os argumentos
                    # título/artista e texto de lembrete fora do log, como no parser
                    privada = privada or nome == "midia" or nome in ferramentas.NOMES_LEMBRETE
                    if fala:  # "" = a pergunta de energia já foi feita nesta fala
                        respostas.append(fala)
            else:
                texto_llm = resposta.get("content", "") if isinstance(resposta, dict) else resposta
                texto_llm = encurtar_resposta(texto_llm,
                                              int(cfg["servidor"].get("max_frases", 2)))
                if afirma_acao(texto_llm):
                    # Mentira: afirma uma ação sem ter chamado ferramenta. Fala trocada e fora
                    # da memória (o histórico com a mentira ensinaria o modelo a repeti-la).
                    print("  turno: LLM sem ferramenta")
                    respostas.append("Não consegui fazer isso, senhor. Tente pedir de outro jeito.")
                else:
                    memoria.registrar(pergunta, texto_llm)
                    fato_usado = fatos.fato_reutilizado(texto_llm) if fatos is not None and texto_llm else None
                    if fato_usado is not None:
                        # a resposta repete um fato guardado: o log mostra só categoria e tamanho
                        privada = True
                        print(f"  (resposta com fato da memória, categoria {fato_usado.categoria}; "
                              f"{len(texto_llm)} caracteres)")
                    respostas.append(texto_llm or "Desculpe, senhor, não tenho resposta para isso.")
        else:
            medidas["sem_llm"] = "+".join(categorias)
        medidas["t_resposta"] = time.monotonic()
        dizer(" ".join(respostas), privado=privada)
        if verboso:
            mostrar_turno(medidas, voz)
        ultimo[0] = time.monotonic()
        return False

    # Aberto já mudo: o transitório de abertura do pw-record cai durante a saudação.
    perm_ativa = avisos is not None and bool(pcfg and pcfg.get("ativo"))

    def atender_pedido() -> None:
        """Pedido de permissão entre turnos: descarta perguntas da sessão (o "sim" de uma
        não vai para a outra), atende e renova a inatividade."""
        mic.silenciar()
        ao_ouvir = ((lambda: tela.estado("ouvindo", "aprovar ou negar"))
                    if tela is not None else None)
        atender_permissao(cfg, avisos, mic, voz, pcfg,
                          lambda t: dizer(t, interrompivel=False, privado=True,
                                          permissao=True),
                          verboso, antes=limpar_pendencias, ao_ouvir=ao_ouvir)
        ultimo[0] = time.monotonic()

    fila_max_s = float(s.get("fila_max_s", 2.0))
    if mic_aberto is not None:
        mic = EscutaContinua(mic_aberto, fila_max_s, aberto=True)
        fim_transitorio = time.monotonic()
    else:
        mic = EscutaContinua(Microfone(cfg), fila_max_s)
        fim_transitorio = time.monotonic() + float(g["descartar_abertura_s"])
    # Microfone interno (sem fone): limiar próprio para encerrar/interromper por palmas.
    det.limiar = limiar_palmas(cfg, getattr(mic, "mic", None))
    try:
        cliente_llm.aquecer_claude()
        encerrar = False
        if pedido_inicial:
            ultimo[0] = time.monotonic()
            encerrar = processar_texto(pedido_inicial, {"sem_llm": "despertar"})
        else:
            if s.get("abertura", "completa") != "rapida":
                dizer(saudacao(cfg), interrompivel=False)  # o transitório de abertura cai aqui
            resumo_do_dia()
            ultimo[0] = time.monotonic()
        while not encerrar:
            if verboso and tela is not None and cpu_ini is None:
                cpu_ini, t_janela = tela.cpu_janela_s(), time.monotonic()
            # Interrompido por voz: a escuta já grava o novo pedido; o de permissão espera.
            if perm_ativa and interrupcao[0] != "voz" and avisos.tem_pedido.is_set():
                atender_pedido()
            if inatividade - (time.monotonic() - ultimo[0]) <= 0:
                motivo[0] = f"{inatividade:.0f} s sem fala"
                dizer(fim_com_energia(aviso_fim), interrompivel=False)
                break
            # Volta a ouvir: depois do eco da fala, do bipe (tocado com a escuta muda,
            # só avisa que pode falar) e do transitório de abertura, o que vier por último.
            aceitar_em = max(fim_fala[0] + eco, fim_transitorio)
            if interrupcao[0] == "voz":
                # Interrompido falando: a escuta já está gravando o novo pedido (sem bipe).
                aceitar_em = time.monotonic()
            else:
                if s.get("bipe_ouvindo", True):
                    tocar_bipe(cfg)
                    aceitar_em = max(aceitar_em,
                                     time.monotonic() + float(g["descartar_apos_bipe_s"]))
                mic.ouvir(aceitar_em)
            interrupcao_antes, interrupcao[0] = interrupcao[0], None
            restante = max(0.5, inatividade - (time.monotonic() - ultimo[0]))
            if tela is not None:
                tela.estado("ouvindo", f"encerra em {restante:.0f} s sem fala")
            medidas: dict = {"ouvir_s": max(aceitar_em, time.monotonic()) - fim_fala[0]}
            if verboso and t_abriu is not None:
                print(f"  ⏱ abertura: ativou→ouvindo "
                      f"{max(aceitar_em, time.monotonic()) - t_abriu:.2f}s")
                t_abriu = None
            print("🎙  Ouvindo…")
            det.reiniciar()
            espera_pedido = (avisos.tem_pedido.is_set
                             if perm_ativa and interrupcao_antes != "voz" else None)
            wav = gravar_fala(cfg, mic, verboso, espera_fala_s=restante, detector=det,
                              ao_nivel=nivel_mic, medidas=medidas, interromper=espera_pedido)
            mic.silenciar()  # STT, LLM e a resposta falada não entram na próxima gravação
            if wav is PEDIDO:
                continue  # o começo do laço atende o pedido de permissão
            if wav is PALMAS:
                if cancelar_armado():  # palmas no prazo desarmam e a sessão continua
                    continue
                motivo[0] = "duas palmas"
                dizer(aviso_fim, interrompivel=False)
                break
            if wav is None:
                continue  # o começo do laço confere a inatividade
            if salvar_audio:
                try:
                    print(f"  💾 áudio salvo: {salvar_wav_debug(wav).relative_to(RAIZ)}")
                except OSError as e:
                    print(f"  ⚠ não consegui salvar o áudio: {e}")
            if tela is not None:
                tela.estado("transcrevendo")
            t_stt = time.monotonic()
            r = transcrever(cfg, wav)
            medidas["stt_s"] = time.monotonic() - t_stt
            texto = (r.get("text") or "").strip()
            recusa = filtro.avaliar(r)
            if recusa or filtro.incerta(r):
                # Ruído/STT incerto: nunca confirma desligar e, com o prazo correndo, cancela
                # (pode ter sido um "cancela" mal ouvido).
                if cancelar_armado():
                    continue
                if energia_pendente[0] is not None:
                    energia_pendente[0] = None
                    print("  turno: pc pendente descartado")
            if recusa:
                print("  turno: filtrado")  # categoria sem o texto; o motivo só no -v
                if verboso:
                    print(f"  (ignorado: {recusa}; STT {medidas['stt_s']:.2f}s)")
                continue  # transcrição recusada não renova a inatividade
            if filtro.incerta(r):
                mascara_inc = fala_privada(texto)
                print(f"  Você: {mascara_inc if mascara_inc is not None else texto}")
                if tela is not None:
                    tela.mensagem("voce", mascara_inc if mascara_inc is not None else texto)
                print("  turno: incerto")  # categoria; o valor só no -v
                if verboso:
                    print(f"  (logprob {r['logprob']:.2f} < {filtro.min_logprob:.2f})")
                ultimo[0] = time.monotonic()
                dizer(NAO_ENTENDI)
                continue
            encerrar = processar_texto(texto, medidas)
    finally:
        mic.fechar()
        cliente_llm.encerrar_claude()
        if lemb_local and repo_lemb is not None:
            repo_lemb.fechar()
        if verboso and mic.perdidos_fila:
            print(f"  ({mic.perdidos_fila} blocos de áudio perdidos por fila cheia)")
        print(f"🔴 Sessão encerrada ({motivo[0]}).")
        if tela is not None:
            tela.estado("encerrada", motivo[0])
            if cpu_ini is not None:
                cpu_fim, dur = tela.cpu_janela_s(), time.monotonic() - t_janela
                if cpu_fim is not None and dur > 1:
                    print(f"  (Chrome da tela: {100 * (cpu_fim - cpu_ini) / dur:.0f}% de um "
                          f"núcleo em média durante {dur:.0f} s)")
            time.sleep(1.5)  # deixa a página apagar suavemente antes de a janela fechar
            tela.fechar_janela()
    return desarmou[0]


def mostrar_turno(medidas: dict, voz: "Voz | None") -> None:
    """Uma linha por turno: onde foi o tempo entre você parar de falar e ele começar."""
    fala = medidas.get("fala_1a") or getattr(voz, "ultima_medida", None) or {}
    t_som = fala.get("t_som") or medidas.get("t_resposta")  # sem voz: quando o texto saiu
    partes = []
    if "ouvir_s" in medidas:  # do fim da fala anterior do Jarvis até voltar a ouvir
        partes.append(f"voltou a ouvir em {medidas['ouvir_s']:.2f}s")
    partes.append(f"silêncio {medidas.get('silencio_s', 0):.2f}s")
    if medidas.get("motivo") == "limite máximo":
        partes[-1] = "limite máximo (sem espera de silêncio)"
    partes.append(f"STT {medidas.get('stt_s', 0):.2f}s")
    if "llm_1a_frase_s" in medidas:
        partes.append(f"LLM 1ª frase {medidas['llm_1a_frase_s']:.2f}s")
    partes.append(f"LLM {medidas['llm_s']:.2f}s" if "llm_s" in medidas
                  else f"LLM — ({medidas.get('sem_llm', 'comando')})")
    if fala.get("primeiro_audio_s") is not None:
        partes.append(f"Piper 1º áudio {fala['primeiro_audio_s']:.2f}s")
    if t_som is not None and "t_parou" in medidas:
        partes.append(f"total parou→falou {t_som - medidas['t_parou']:.2f}s")
    print("  ⏱ turno: " + " | ".join(partes))

