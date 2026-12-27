"""Fluxo da sessão (executar_sessao) com o microfone falso: despacho de comando,
recusa por negação e encerramento. Sem pw-record, pw-play, Chrome, STT nem LLM:
transcrever e conversar são substituídos; o comando é ["true"] de verdade.

Rodar: .venv/bin/python -I -m unittest discover -s tests -v
"""

import contextlib
import copy
import io
import os
import re
import sys
import time
import tomllib
import unittest
import warnings
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps import cli as claps  # noqa: E402
from jarvis_claps.sessao import sessao_voz  # noqa: E402
from microfone_falso import MicrofoneFalso, trocar  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))


def rodar_sessao(cfg: dict, falas: list[str], ritmo: float = 0.05,
                 verboso: bool = False, resposta_llm=None,
                 registro_kw: list | None = None,
                 mic_aberto=None) -> tuple[str, list, list]:
    """Roda uma sessão; cada gravação aceita vira a próxima frase de `falas` (texto, ou
    dict com o resultado do STT, como {"text": ..., "logprob": -1.2}).

    Retorna (saída impressa, comandos executados, textos enviados ao LLM). `ritmo`:
    o microfone falso dorme ritmo x 20 ms por bloco (a escuta lê numa thread).
    """
    cfg = copy.deepcopy(cfg)
    cfg["servidor"]["streaming"] = False  # não depende do config.toml; o falso é o conversar
    if mic_aberto is None:
        cfg["gravacao"]["descartar_abertura_s"] = 0.1  # transitório real não existe aqui
    restantes = list(falas)
    executados: list = []
    ao_llm: list = []
    executar_real = claps.executar_comando

    def transcrever(_cfg, _wav):
        fala = restantes.pop(0) if restantes else "tchau"
        if isinstance(fala, dict):  # {"text": ..., "logprob": ...}: resultado completo do STT
            return {"language": "pt", "confidence": 1.0, **fala}
        return {"text": fala, "language": "pt", "confidence": 1.0}

    def conversar(_cfg, texto, _mensagens=None, ferramentas=None, **kw):
        ao_llm.append(texto)
        if registro_kw is not None:
            registro_kw.append(kw)
        if resposta_llm is not None:  # callable(ferramentas) -> resposta, para os testes de tools
            return resposta_llm(ferramentas)
        return "Resposta do modelo."

    def executar(cmd):
        executados.append(cmd)
        executar_real(cmd)  # Popen de verdade com ["true"]

    saida = io.StringIO()
    with trocar("Microfone", lambda c: MicrofoneFalso(c, ritmo=ritmo)), \
            trocar("tocar_bipe", lambda c: None), \
            trocar("transcrever", transcrever), \
            trocar("conversar", conversar), \
            trocar("executar_comando", executar), \
            trocar("fone_conectado", lambda: False), \
            mock.patch.dict(os.environ, {}, clear=False), \
            contextlib.redirect_stdout(saida):
        os.environ.pop("INVOCATION_ID", None)  # sem systemd-run no teste
        claps.executar_sessao(cfg, voz=None, tela=None, verboso=verboso, mic_aberto=mic_aberto)
    return saida.getvalue(), executados, ao_llm


class TestFluxoSessao(unittest.TestCase):
    def setUp(self):
        # O comando roda solto de propósito (start_new_session, sem wait): o "true"
        # ainda pode estar rodando quando o Popen é coletado.
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["comandos"] = {"teste": {"frases": ["abre o teste"], "cmd": ["true"],
                                          "resposta": "Pronto."}}

    def test_despacho_de_comando(self):
        saida, executados, ao_llm = rodar_sessao(
            self.cfg, ["Jarvis, abre o teste pra mim", "não abre o teste", "beleza, tchau"])
        self.assertEqual([c.nome for c in executados], ["teste"])
        self.assertEqual(executados[0].argv, ("true",))
        self.assertEqual(ao_llm, ["não abre o teste"])  # negação: vai ao LLM, não executa
        self.assertIn("Sessão encerrada (pedido)", saida)
        categorias = [l.strip() for l in saida.splitlines() if l.strip().startswith("turno:")]
        self.assertEqual(categorias, ["turno: comando teste", "turno: LLM", "turno: encerra"])

    def test_filtrado(self):
        saida, executados, ao_llm = rodar_sessao(self.cfg, ["a", "tchau"])
        self.assertIn("turno: filtrado", saida)
        self.assertEqual((executados, ao_llm), ([], []))

    def test_motivo_agenda_dura_turnos_agenda(self):
        registro: list[dict] = []
        _, _, ao_llm = rodar_sessao(
            self.cfg,
            ["quais são as aulas de hoje", "e a outra?", "conta uma piada",
             "me explica DNS", "tchau"],
            registro_kw=registro,
        )
        self.assertEqual(ao_llm, ["e a outra?", "conta uma piada", "me explica DNS"])
        self.assertEqual(len(registro), 3)
        self.assertIn("agenda", registro[0]["motivos"])
        self.assertIn("agenda", registro[1]["motivos"])
        self.assertNotIn("agenda", registro[2]["motivos"])



    def test_sem_llm_avisa_e_segue_a_sessao(self):
        chamadas = []

        def llm(_ferramentas):
            chamadas.append(1)
            if len(chamadas) == 1:
                raise sessao_voz.cliente_llm.SemLLM("nenhum LLM respondeu (local: HTTP 500)")
            return "Agora respondi."

        saida, _, ao_llm = rodar_sessao(self.cfg, ["pergunta um", "pergunta dois", "tchau"],
                                        resposta_llm=llm)
        self.assertEqual(ao_llm, ["pergunta um", "pergunta dois"])
        self.assertIn(sessao_voz.SEM_LLM, saida)
        self.assertIn("Agora respondi.", saida)
        self.assertIn("turno: encerra", saida)

class TestAbertura(unittest.TestCase):
    def test_rapida_nao_fala_saudacao(self):
        cfg = copy.deepcopy(CFG)
        cfg["sessao"]["abertura"] = "rapida"
        saida, _, _ = rodar_sessao(cfg, ["tchau"])
        for chave in ("saudacao_manha", "saudacao_tarde", "saudacao_noite"):
            self.assertNotIn(cfg["sessao"][chave], saida)

    def test_completa_fala_saudacao(self):
        cfg = copy.deepcopy(CFG)
        cfg["sessao"]["abertura"] = "completa"
        saida, _, _ = rodar_sessao(cfg, ["tchau"])
        self.assertTrue(any(cfg["sessao"][k] in saida
                            for k in ("saudacao_manha", "saudacao_tarde", "saudacao_noite")))


class TestEscutaContinua(unittest.TestCase):
    def test_microfone_aberto_uma_vez_e_volta_rapido(self):
        cfg = copy.deepcopy(CFG)
        antes = MicrofoneFalso.abertos
        saida, _, _ = rodar_sessao(cfg, ["pergunta um", "pergunta dois", "tchau"], verboso=True)
        self.assertEqual(MicrofoneFalso.abertos - antes, 1)  # sem reabrir a cada turno
        ouvir = [float(m) for m in re.findall(r"voltou a ouvir em ([\d.]+)s", saida)]
        self.assertEqual(len(ouvir), 2)  # turnos com LLM (o de "tchau" encerra antes)
        eco = cfg["sessao"]["eco_s"]
        for v in ouvir:
            self.assertGreaterEqual(v, eco - 0.01)
            self.assertLess(v, eco + 0.3)

    def test_mic_aberto_nao_reabre_nem_espera_transitorio(self):
        cfg = copy.deepcopy(CFG)
        cfg["gravacao"]["descartar_abertura_s"] = 30.0  # se fosse respeitado, nunca ouviria
        cfg["sessao"]["abertura"] = "rapida"
        herdado = MicrofoneFalso(cfg, ritmo=0.05)
        herdado.abrir()
        antes = MicrofoneFalso.abertos
        t0 = time.monotonic()
        saida, _, ao_llm = rodar_sessao(cfg, ["pergunta um", "tchau"], mic_aberto=herdado,
                                        verboso=True)
        self.assertEqual(MicrofoneFalso.abertos - antes, 0)
        abertura = [float(m) for m in re.findall(r"abertura: ativou→ouvindo ([\d.]+)s", saida)]
        self.assertEqual(len(abertura), 1)
        self.assertLess(abertura[0], 1.0)  # sem saudação nem transitório: só eco/bipe
        self.assertEqual(ao_llm, ["pergunta um"])
        self.assertLess(time.monotonic() - t0, 20)
        self.assertFalse(herdado.aberto)  # a sessão fecha o que herdou

    def test_audio_mudo_e_descartado(self):
        falso = MicrofoneFalso(CFG, silencio_s=0.0, fala_s=1.0, ritmo=0.05)  # só "fala"
        with claps.EscutaContinua(falso, fila_max_s=0.2) as esc:
            time.sleep(0.1)
            self.assertEqual(len(esc._fila), 0)  # mudo desde a abertura
            t0 = time.monotonic()
            esc.ouvir(t0 + 0.15)
            esc.ler_bloco()
            self.assertGreaterEqual(time.monotonic() - t0, 0.15)  # nada antes do eco
            esc.silenciar()
            time.sleep(0.05)
            self.assertEqual(len(esc._fila), 0)
            esc.ouvir(time.monotonic())
            time.sleep(0.2)  # ninguém consome: a fila fica no limite e perde os antigos
            self.assertEqual(len(esc._fila), esc._fila.maxlen)
            self.assertGreater(esc.perdidos_fila, 0)
        self.assertFalse(falso.aberto)


class TestTravaDeMentira(unittest.TestCase):
    """F3: resposta de ação do LLM sem tool_calls é trocada e fica fora da memória."""
    TROCA = "Não consegui fazer isso, senhor. Tente pedir de outro jeito."

    def test_mentira_trocada_e_fora_da_memoria(self):
        respostas = iter(["Modo não perturbe ativado, senhor.", "Boa tarde, senhor."])
        registradas: list = []
        real = claps.Memoria.registrar

        def registrar(self_, pergunta, resposta):
            registradas.append(resposta)
            return real(self_, pergunta, resposta)

        with mock.patch.object(claps.Memoria, "registrar", registrar):
            saida, _, ao_llm = rodar_sessao(CFG, ["ative o modo", "e agora", "tchau"],
                                            resposta_llm=lambda f: next(respostas))
        self.assertEqual(len(ao_llm), 2)
        self.assertIn(self.TROCA, saida)
        self.assertIn("turno: LLM sem ferramenta", saida)
        self.assertNotIn("Jarvis: Modo não perturbe ativado", saida)
        self.assertEqual(registradas, ["Boa tarde, senhor."])  # a mentira não entrou

    def test_conversa_normal_passa_intacta(self):
        saida, _, _ = rodar_sessao(CFG, ["o que é github", "tchau"],
                                   resposta_llm=lambda f: "O GitHub é uma plataforma.")
        self.assertIn("Jarvis: O GitHub é uma plataforma.", saida)
        self.assertNotIn("LLM sem ferramenta", saida)

    def test_com_tool_calls_nao_e_afetada(self):
        chamada = {"id": "1", "type": "function", "function": {
            "name": "estado_do_pc", "arguments": "{}"}}

        def llm(f):
            return {"content": "Modo não perturbe ativado, senhor.", "tool_calls": [chamada]}

        with mock.patch.object(claps.ferramentas, "executar",
                               return_value=[("estado_do_pc", "CPU em 10%, senhor.")]):
            saida, _, _ = rodar_sessao(CFG, ["como está o pc", "tchau"], resposta_llm=llm)
        self.assertIn("turno: ferramenta estado_do_pc", saida)
        self.assertNotIn("LLM sem ferramenta", saida)
        self.assertNotIn(self.TROCA, saida)


class _VozStreamingFalsa:
    """Voz falsa para testar ordem de fala, contagem de chamadas e interrupção no streaming."""

    def __init__(self, eventos: list | None = None, interromper_em: str = "", dur: float = 3.0,
                 atrasar_em: str = "", atraso_s: float = 0.0):
        self.falas: list[str] = []
        self.eventos = eventos if eventos is not None else []
        self.interromper_em = interromper_em
        self.dur = dur
        self.atrasar_em = atrasar_em
        self.atraso_s = atraso_s
        self.interrompidas = 0
        self.ultima_medida = None

    def falar(self, texto: str, ao_nivel=None, parar=None) -> bool:
        self.falas.append(texto)
        self.eventos.append(("voz", texto))
        if self.atrasar_em and texto == self.atrasar_em and self.atraso_s > 0:
            time.sleep(self.atraso_s)
        if parar is not None and self.interromper_em and texto.startswith(self.interromper_em):
            if parar.wait(self.dur):
                self.interrompidas += 1
                self.eventos.append(("voz_fim", texto))
                return True
        self.eventos.append(("voz_fim", texto))
        return False


class _TelaFalsa:
    """Tela falsa para testar estado e legenda durante o streaming sem abrir HTTP/Chrome."""

    def __init__(self, eventos: list):
        self.eventos = eventos
        self.legendas: list[str] = []

    def estado(self, est: str, info: str = "") -> None:
        self.eventos.append(("tela_estado", est))

    def mensagem(self, quem: str, texto: str) -> None:
        self.eventos.append(("tela_msg", quem, texto))
        if quem == "jarvis":
            self.legendas.append(texto)

    def nivel(self, _fonte: str, _valor: float) -> None:
        pass

    def limpar(self) -> None:
        pass

    def cpu_janela_s(self):
        return None

    def fechar_janela(self) -> None:
        pass


class TestSessaoStreaming(unittest.TestCase):
    RECUSA = "Não consegui fazer isso, senhor. Tente pedir de outro jeito."

    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["gravacao"]["descartar_abertura_s"] = 0.1
        self.cfg["sessao"]["abertura"] = "rapida"
        self.cfg["servidor"]["streaming"] = True
        self.cfg["servidor"]["max_frases"] = 2

    def _rodar(self, cfg, falas, voz, stream_fn=None, conversar_fn=None,
               fone=False, verboso=False, silencio_s=1.0, fala_s=0.6, tela=None):
        restantes = list(falas)

        def transcrever(_c, _w):
            return {"text": restantes.pop(0) if restantes else "tchau",
                    "language": "pt", "confidence": 1.0}

        saida = io.StringIO()
        with trocar("Microfone", lambda c: MicrofoneFalso(c, silencio_s=silencio_s,
                                                          fala_s=fala_s, ritmo=0.05)), \
                trocar("tocar_bipe", lambda c: None), \
                trocar("transcrever", transcrever), \
                trocar("conversar", conversar_fn or (lambda *_a, **_k: "Resposta inteira.")), \
                trocar("conversar_stream", stream_fn or (lambda *_a, **_k: iter(()))), \
                trocar("fone_conectado", lambda: fone), \
                contextlib.redirect_stdout(saida):
            claps.executar_sessao(cfg, voz=voz, tela=tela, verboso=verboso)
        return saida.getvalue()

    def test_fala_primeira_frase_antes_do_fim_do_llm_e_repetir_usa_texto_completo(self):
        eventos: list = []
        registradas: list[str] = []
        medidas_vistas: list[dict] = []
        real_reg = claps.Memoria.registrar
        real_mostrar = sessao_voz.mostrar_turno

        def registrar(self_, pergunta, resposta):
            registradas.append(resposta)
            return real_reg(self_, pergunta, resposta)

        def mostrar(medidas, v):
            medidas_vistas.append(dict(medidas))
            return real_mostrar(medidas, v)

        def stream(_cfg, _texto, _msgs=None, **_kw):
            eventos.append(("llm", 1))
            yield "Primeira frase."
            time.sleep(0.15)
            eventos.append(("llm", 2))
            yield "Segunda frase."
            time.sleep(0.15)
            eventos.append(("llm", 3))
            yield "Terceira frase."
            eventos.append(("llm_fim",))

        voz = _VozStreamingFalsa(eventos=eventos)
        with mock.patch.object(claps.Memoria, "registrar", registrar), \
                mock.patch.object(sessao_voz, "mostrar_turno", mostrar):
            self._rodar(self.cfg, ["me explica o que é DNS", "pode repetir", "tchau"],
                        voz, stream_fn=stream, verboso=True)

        self.assertLess(eventos.index(("voz", "Primeira frase.")), eventos.index(("llm", 2)))
        self.assertNotIn("Terceira frase.", voz.falas)
        self.assertEqual(voz.falas[:3],
                         ["Primeira frase.", "Segunda frase.", "Primeira frase. Segunda frase."])
        self.assertEqual(registradas, ["Primeira frase. Segunda frase."])
        self.assertTrue(medidas_vistas and "llm_1a_frase_s" in medidas_vistas[0])

    def test_max_frases_2_nao_fala_terceira(self):
        def stream(_cfg, _texto, _msgs=None, **_kw):
            yield "Frase um."
            yield "Frase dois."
            yield "Frase tres."

        voz = _VozStreamingFalsa()
        saida = self._rodar(self.cfg, ["o que é linux", "tchau"], voz, stream_fn=stream)
        self.assertEqual(voz.falas[:2], ["Frase um.", "Frase dois."])
        self.assertNotIn("Frase tres.", voz.falas)
        self.assertNotIn("Frase tres.", saida)

    def test_afirma_acao_fala_so_recusa_e_nao_registra_memoria(self):
        registradas: list[str] = []
        real_reg = claps.Memoria.registrar

        def registrar(self_, pergunta, resposta):
            registradas.append(resposta)
            return real_reg(self_, pergunta, resposta)

        def stream(_cfg, _texto, _msgs=None, **_kw):
            yield "Abri o navegador, senhor."
            yield "Tudo pronto."

        voz = _VozStreamingFalsa()
        with mock.patch.object(claps.Memoria, "registrar", registrar):
            saida = self._rodar(self.cfg, ["o que você faz", "tchau"], voz, stream_fn=stream)

        self.assertIn("turno: LLM sem ferramenta", saida)
        self.assertEqual(voz.falas[0], self.RECUSA)
        self.assertNotIn("Abri o navegador, senhor.", voz.falas)
        self.assertNotIn("Tudo pronto.", voz.falas)
        self.assertEqual(registradas, [])

    def test_interrupcao_na_primeira_frase_descarta_segunda_e_nao_registra(self):
        registradas: list[str] = []
        real_reg = claps.Memoria.registrar

        def registrar(self_, pergunta, resposta):
            registradas.append((pergunta, resposta))
            return real_reg(self_, pergunta, resposta)

        def stream(_cfg, _texto, _msgs=None, **_kw):
            yield "Primeira frase longa."
            yield "Segunda frase."

        voz = _VozStreamingFalsa(interromper_em="Primeira frase longa.")
        with mock.patch.object(claps.Memoria, "registrar", registrar):
            saida = self._rodar(self.cfg,
                                ["me explica a história do Brasil", "quanto é 2 mais 2", "tchau"],
                                voz, stream_fn=stream, fone=True, silencio_s=1.0, fala_s=0.8)

        self.assertEqual(voz.interrompidas, 1)
        self.assertIn("✋ interrompido (voz, falando)", saida)
        self.assertNotIn("Segunda frase.", voz.falas)
        self.assertIn("turno: conta", saida)
        perguntas_mem = [p for p, _ in registradas]
        self.assertNotIn("me explica a história do Brasil", perguntas_mem)

    def test_streaming_false_mantem_um_unico_dizer(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["servidor"]["streaming"] = False
        stream_mock = mock.Mock()
        voz = _VozStreamingFalsa()
        self._rodar(cfg, ["o que é python", "tchau"], voz,
                    stream_fn=stream_mock,
                    conversar_fn=lambda *_a, **_k: "Primeira frase. Segunda frase.")

        stream_mock.assert_not_called()
        self.assertEqual(voz.falas[0], "Primeira frase. Segunda frase.")
        self.assertNotIn("Primeira frase.", voz.falas)
        self.assertNotIn("Segunda frase.", voz.falas)

    def test_llm_inicia_antes_do_fim_da_fala_de_respostas_prontas(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["comandos"] = {"teste": {"frases": ["abre o teste"], "cmd": ["true"],
                                     "resposta": "Pronto."}}
        eventos: list = []

        def stream(_cfg, _texto, _msgs=None, **_kw):
            eventos.append(("llm_ini",))
            yield "DNS traduz nomes."

        voz = _VozStreamingFalsa(eventos=eventos, atrasar_em="Pronto.", atraso_s=0.15)
        with trocar("executar_comando", lambda cmd: None):
            self._rodar(cfg, ["me explica o que é DNS e abre o teste", "tchau"],
                        voz, stream_fn=stream)

        self.assertLess(eventos.index(("llm_ini",)), eventos.index(("voz_fim", "Pronto.")))
        self.assertEqual(voz.falas[:2], ["Pronto.", "DNS traduz nomes."])

    def test_tela_estado_falando_e_legenda_na_primeira_frase(self):
        eventos: list = []
        tela = _TelaFalsa(eventos)

        def stream(_cfg, _texto, _msgs=None, **_kw):
            eventos.append(("llm", 1))
            yield "Primeira frase."
            time.sleep(0.15)
            eventos.append(("llm", 2))
            yield "Segunda frase."
            eventos.append(("llm_fim",))

        voz = _VozStreamingFalsa(eventos=eventos)
        self._rodar(self.cfg, ["o que é tcp", "tchau"], voz, stream_fn=stream, tela=tela)

        idx_falando = eventos.index(("tela_estado", "falando"))
        idx_leg1 = eventos.index(("tela_msg", "jarvis", "Primeira frase."))
        idx_llm2 = eventos.index(("llm", 2))
        idx_fim = eventos.index(("llm_fim",))
        self.assertLess(idx_leg1, idx_llm2)
        self.assertLess(idx_falando, idx_llm2)
        self.assertLess(idx_falando, idx_fim)
        self.assertEqual(tela.legendas[:2], ["Primeira frase.", "Segunda frase."])

    def test_mostrar_turno_imprime_llm_1a_frase_no_streaming(self):
        voz = mock.Mock(ultima_medida={"primeiro_audio_s": 0.90, "t_som": 15.0})
        medidas_stream = {
            "silencio_s": 1.5, "stt_s": 0.20, "llm_1a_frase_s": 0.45, "llm_s": 1.30,
            "t_parou": 10.0, "fala_1a": {"primeiro_audio_s": 0.15, "t_som": 12.3},
        }
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            sessao_voz.mostrar_turno(medidas_stream, voz)
        linha = buf.getvalue()
        self.assertIn("LLM 1ª frase 0.45s", linha)
        self.assertIn("LLM 1.30s", linha)
        self.assertIn("Piper 1º áudio 0.15s", linha)  # usa a 1ª frase, não a última
        self.assertIn("total parou→falou 2.30s", linha)

        # Sem streaming (sem llm_1a_frase_s): formato antigo intacto
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            sessao_voz.mostrar_turno({"silencio_s": 1.5, "stt_s": 0.2, "llm_s": 1.1}, None)
        self.assertNotIn("LLM 1ª frase", buf2.getvalue())
        self.assertIn("LLM 1.10s", buf2.getvalue())


class TestSessaoProvedor(unittest.TestCase):
    """Passo 3 do plano provedor-claude: troca por voz e ciclo de reserva na sessão."""

    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["gravacao"]["descartar_abertura_s"] = 0.1
        self.cfg["sessao"]["abertura"] = "rapida"
        self.cfg["servidor"]["streaming"] = False

    def test_troca_por_voz_nao_chama_llm(self):
        eventos: list = []
        registradas: list = []
        claude = mock.Mock(modelo="sonnet")
        claude.disponivel.return_value = True
        claude.aquecer.side_effect = lambda: eventos.append(("aquecer",))
        nuvem = mock.Mock(modelo="gemini-teste")
        voz = _VozStreamingFalsa(eventos=eventos)
        falas = [
            "usa o Claude",
            "qual modelo você está usando?",
            "usa o Gemini",
            "usa o modelo local",
            "qual modelo você está usando?",
            "tchau",
        ]
        restantes = list(falas)
        real_reg = claps.Memoria.registrar

        def registrar(self_, pergunta, resposta):
            registradas.append((pergunta, resposta))
            return real_reg(self_, pergunta, resposta)

        conv = mock.Mock(side_effect=AssertionError("conversar não deveria ser chamado"))
        conv_stream = mock.Mock(side_effect=AssertionError("conversar_stream não deveria ser chamado"))
        saida = io.StringIO()
        with mock.patch.multiple(
            sessao_voz.cliente_llm, _PROVEDOR="gemini", _CLAUDE=claude,
            _NUVEM=nuvem, _SO_NUVEM=False,
        ), mock.patch.object(claps.Memoria, "registrar", registrar), \
                trocar("Microfone", lambda c: MicrofoneFalso(c, ritmo=0.05)), \
                trocar("tocar_bipe", lambda c: None), \
                trocar("transcrever", lambda _c, _w: {"text": restantes.pop(0) if restantes else "tchau",
                                                      "language": "pt", "confidence": 1.0}), \
                trocar("conversar", conv), \
                trocar("conversar_stream", conv_stream), \
                trocar("fone_conectado", lambda: False), \
                contextlib.redirect_stdout(saida):
            claps.executar_sessao(self.cfg, voz=voz, tela=None)
            self.assertEqual(sessao_voz.cliente_llm._PROVEDOR, "local")

        conv.assert_not_called()
        conv_stream.assert_not_called()
        self.assertEqual(registradas, [])
        self.assertIn("turno: provedor", saida.getvalue())
        self.assertEqual(voz.falas[:5], [
            "Certo, senhor, agora converso pelo Claude.",
            "Estou usando o Claude, senhor.",
            "Certo, senhor, agora converso pelo Gemini.",
            "Certo, senhor, agora uso só o modelo local.",
            "Estou usando o modelo local, senhor.",
        ])
        self.assertLess(
            eventos.index(("aquecer",)),
            eventos.index(("voz", "Certo, senhor, agora converso pelo Claude.")),
        )

    def test_troca_recusada_mantem_o_provedor(self):
        nuvem = mock.Mock(modelo="gemini-teste")
        voz = _VozStreamingFalsa()
        restantes = ["usa o Claude", "qual modelo você está usando?", "tchau"]
        conv = mock.Mock(side_effect=AssertionError("conversar não deveria ser chamado"))
        conv_stream = mock.Mock(side_effect=AssertionError("conversar_stream não deveria ser chamado"))
        saida = io.StringIO()
        with mock.patch.multiple(
            sessao_voz.cliente_llm, _PROVEDOR="gemini", _CLAUDE=None,
            _NUVEM=nuvem, _SO_NUVEM=False,
        ), trocar("Microfone", lambda c: MicrofoneFalso(c, ritmo=0.05)), \
                trocar("tocar_bipe", lambda c: None), \
                trocar("transcrever", lambda _c, _w: {"text": restantes.pop(0) if restantes else "tchau",
                                                      "language": "pt", "confidence": 1.0}), \
                trocar("conversar", conv), \
                trocar("conversar_stream", conv_stream), \
                trocar("fone_conectado", lambda: False), \
                contextlib.redirect_stdout(saida):
            claps.executar_sessao(self.cfg, voz=voz, tela=None)
            self.assertEqual(sessao_voz.cliente_llm._PROVEDOR, "gemini")

        conv.assert_not_called()
        conv_stream.assert_not_called()
        self.assertEqual(voz.falas[:2], [
            "Esse modelo não está disponível agora, senhor.",
            "Estou usando o Gemini, senhor.",
        ])

    def test_sessao_aquece_e_encerra(self):
        eventos: list[str] = []
        claude = mock.Mock(modelo="sonnet")
        claude.disponivel.return_value = True

        def criar_mic(c):
            m = MicrofoneFalso(c, ritmo=0.05)
            fechar_real = m.fechar

            def fechar_com_log():
                fechar_real()
                eventos.append("mic_fechar")

            m.fechar = fechar_com_log
            return m

        # 1) Sessão normal: aquece no início, encerra no fim depois de fechar o microfone
        with mock.patch.multiple(
            sessao_voz.cliente_llm, _PROVEDOR="claude", _CLAUDE=claude,
            _NUVEM=None, _SO_NUVEM=False,
        ), mock.patch.object(
            sessao_voz.cliente_llm, "aquecer_claude", side_effect=lambda: eventos.append("aquecer")
        ) as aq, mock.patch.object(
            sessao_voz.cliente_llm, "encerrar_claude", side_effect=lambda: eventos.append("encerrar")
        ) as enc, trocar("Microfone", criar_mic), \
                trocar("tocar_bipe", lambda c: None), \
                trocar("transcrever", lambda _c, _w: (eventos.append("stt"),
                                                      {"text": "tchau", "language": "pt", "confidence": 1.0})[1]), \
                trocar("fone_conectado", lambda: False), \
                contextlib.redirect_stdout(io.StringIO()):
            claps.executar_sessao(self.cfg, voz=None, tela=None)

        aq.assert_called_once()
        enc.assert_called_once()
        self.assertEqual(eventos, ["aquecer", "stt", "mic_fechar", "encerrar"])

        # 2) Exceção no meio da sessão: ainda encerra depois de fechar o microfone
        eventos.clear()
        with mock.patch.multiple(
            sessao_voz.cliente_llm, _PROVEDOR="claude", _CLAUDE=claude,
            _NUVEM=None, _SO_NUVEM=False,
        ), mock.patch.object(
            sessao_voz.cliente_llm, "aquecer_claude", side_effect=lambda: eventos.append("aquecer")
        ) as aq2, mock.patch.object(
            sessao_voz.cliente_llm, "encerrar_claude", side_effect=lambda: eventos.append("encerrar")
        ) as enc2, trocar("Microfone", criar_mic), \
                trocar("tocar_bipe", lambda c: None), \
                trocar("transcrever", mock.Mock(side_effect=RuntimeError("falha no meio"))), \
                trocar("fone_conectado", lambda: False), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "falha no meio"):
                claps.executar_sessao(self.cfg, voz=None, tela=None)

        aq2.assert_called_once()
        enc2.assert_called_once()
        self.assertEqual(eventos, ["aquecer", "mic_fechar", "encerrar"])

    def test_qual_modelo_com_claude_em_pausa(self):
        claude = mock.Mock(modelo="sonnet")
        claude.disponivel.return_value = False
        nuvem = mock.Mock(modelo="gemini-teste")
        casos = [
            (nuvem, "O Claude está em pausa, senhor. Por enquanto respondo pelo Gemini."),
            (None, "O Claude está em pausa, senhor. Por enquanto respondo pelo modelo local."),
        ]
        for n, esperado in casos:
            with self.subTest(com_nuvem=n is not None):
                voz = _VozStreamingFalsa()
                restantes = ["qual modelo você está usando?", "tchau"]
                conv = mock.Mock(side_effect=AssertionError("conversar não deveria ser chamado"))
                conv_stream = mock.Mock(side_effect=AssertionError("conversar_stream não deveria ser chamado"))
                with mock.patch.multiple(
                    sessao_voz.cliente_llm, _PROVEDOR="claude", _CLAUDE=claude,
                    _NUVEM=n, _SO_NUVEM=False,
                ), trocar("Microfone", lambda c: MicrofoneFalso(c, ritmo=0.05)), \
                        trocar("tocar_bipe", lambda c: None), \
                        trocar("transcrever", lambda _c, _w: {"text": restantes.pop(0) if restantes else "tchau",
                                                              "language": "pt", "confidence": 1.0}), \
                        trocar("conversar", conv), \
                        trocar("conversar_stream", conv_stream), \
                        trocar("fone_conectado", lambda: False), \
                        contextlib.redirect_stdout(io.StringIO()):
                    claps.executar_sessao(self.cfg, voz=voz, tela=None)
                conv.assert_not_called()
                conv_stream.assert_not_called()
                self.assertEqual(voz.falas[0], esperado)


if __name__ == "__main__":
    unittest.main()
