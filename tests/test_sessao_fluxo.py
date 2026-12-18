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
sys.path.insert(0, str(PASTA))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import claps  # noqa: E402
import sessao_voz  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
