"""Testes do despertar por voz ("Jarvis") e desarme (volta para palmas), sem áudio real.

Rodar: .venv/bin/python -I -m unittest discover -s tests -v
"""

import contextlib
import copy
import io
import os
import sys
import tomllib
import unittest
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps import cli as claps  # noqa: E402
from jarvis_claps.integracoes import mcp_voz  # noqa: E402
from microfone_falso import MicrofoneFalso, trocar  # noqa: E402
from jarvis_claps.sessao.regras import eh_desarmar, eh_despertar  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))


class _MicFalaLimitada(MicrofoneFalso):
    """Microfone falso que emite blocos e encerra com KeyboardInterrupt após `max_blocos`."""

    sem_fone = ""

    def __init__(self, cfg: dict, *, silencio_s: float = 0.5, fala_s: float = 0.6,
                 max_blocos: int = 400):
        super().__init__(cfg, silencio_s=silencio_s, fala_s=fala_s, ritmo=0.0)
        self._restantes = max_blocos

    def ler_bloco(self):
        if self._restantes <= 0:
            raise KeyboardInterrupt
        self._restantes -= 1
        return super().ler_bloco()


class TestEhDespertar(unittest.TestCase):
    def test_so_palavra_devolve_vazio(self):
        for t in ("Jarvis", "Jarvis!", "Jarvis?", "Ei, Jarvis.", "Ok, Jarvis!", "Oi Jarvis"):
            self.assertEqual(eh_despertar(CFG, t), "", t)

    def test_palavra_com_pedido_preserva_texto(self):
        self.assertEqual(eh_despertar(CFG, "ei jarvis que horas são"), "que horas são")
        self.assertEqual(eh_despertar(CFG, "Jarvis, pesquisa pão de queijo"),
                         "pesquisa pão de queijo")
        self.assertEqual(eh_despertar(CFG, "jarves abre o chrome"), "abre o chrome")
        self.assertEqual(eh_despertar(CFG, "Ok, Djarvis: calcula 15% de 200."),
                         "calcula 15% de 200.")

    def test_fala_sobre_jarvis_nao_dispara(self):
        for t in ("o jarvis é legal", "eu falei com o jarvis", "não, jarvis",
                  "Jarbas, abre o chrome",
                  "ei, você conhece o jarvis?", "que horas são?", "", "..."):
            self.assertIsNone(eh_despertar(CFG, t), t)


class TestEhDesarmar(unittest.TestCase):
    def test_frases_positivas(self):
        for t in ("volta para palmas", "volta pra palmas",
                  "Jarvis, volta para palmas, por favor", "Jarvis, volta pra palmas",
                  "pode voltar para palmas", "pode voltar pra palmas",
                  "modo palmas", "modo espera",
                  "Beleza, modo palmas, obrigado"):
            self.assertTrue(eh_desarmar(CFG, t), t)

    def test_negacao_e_pergunta_nao_desarmam(self):
        for t in ("não volta para palmas", "não volta pra palmas", "nunca modo palmas",
                  "coloca o pc em modo espera", "ativa o modo palmas",
                  "como volta para palmas?", "modo espera?"):
            self.assertFalse(eh_desarmar(CFG, t), t)


class TestCapturaFala(unittest.TestCase):
    def test_descarta_fala_longa_e_espera_silencio(self):
        cfg = copy.deepcopy(CFG)
        cfg["gravacao"]["silencio_s"] = 0.4
        cap = claps.CapturaFala(cfg, 16000, 320, silencio_s=0.4, max_fala_s=0.5,
                                descartar_longa=True)
        with MicrofoneFalso(cfg, silencio_s=0.0, fala_s=2.0) as mic:
            wavs = []
            for _ in range(60):  # 1,2 s de fala contínua (> 0,5 s)
                bloco = mic.ler_bloco()
                w = cap.processar(bloco, mic.tempo)
                if w is not None:
                    wavs.append(w)
        self.assertEqual(wavs, [])
        self.assertTrue(cap._aguardando_silencio)


class TestExecutarSessaoDespertar(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["gravacao"]["descartar_abertura_s"] = 0.1
        self.cfg["routinely"]["ativo"] = False

    def _rodar(self, falas, *, pedido_inicial=None):
        restantes = list(falas)
        ao_llm = []
        falas_jarvis = []

        def transcrever(_cfg, _wav):
            fala = restantes.pop(0) if restantes else "tchau"
            return {"text": fala, "language": "pt", "confidence": 1.0}

        def conversar(_cfg, texto, *_a, **_kw):
            ao_llm.append(texto)
            return "Resposta do modelo."

        class VozFalsa:
            ultima_medida = None

            def falar(self, texto, **_kw):
                falas_jarvis.append(texto)
                return False

        saida = io.StringIO()
        with trocar("Microfone", lambda c: MicrofoneFalso(c, ritmo=0.05)), \
                trocar("tocar_bipe", lambda c: None), \
                trocar("transcrever", transcrever), \
                trocar("conversar", conversar), \
                trocar("fone_conectado", lambda: False), \
                mock.patch.dict(os.environ, {}, clear=False), \
                contextlib.redirect_stdout(saida):
            os.environ.pop("INVOCATION_ID", None)
            desarmou = claps.executar_sessao(
                self.cfg, voz=VozFalsa(), tela=None, pedido_inicial=pedido_inicial,
            )
        return desarmou, saida.getvalue(), falas_jarvis, ao_llm

    def test_pedido_inicial_pula_saudacao_e_responde_direto(self):
        desarmou, saida, falas, ao_llm = self._rodar(
            ["tchau"], pedido_inicial="que horas são?",
        )
        self.assertFalse(desarmou)
        self.assertEqual(ao_llm, [])
        self.assertIn("turno: hora", saida)
        self.assertFalse(any("Em que posso ajudar" in f for f in falas))
        self.assertTrue(any(f.endswith("senhor.") for f in falas))

    def test_pedido_inicial_vazio_faz_saudacao_normal(self):
        self.cfg["sessao"]["abertura"] = "completa"
        desarmou, _, falas, _ = self._rodar(["tchau"], pedido_inicial="")
        self.assertFalse(desarmou)
        self.assertTrue(any("Em que posso ajudar" in f for f in falas))

    def test_pedido_inicial_vazio_abertura_rapida_sem_saudacao(self):
        self.cfg["sessao"]["abertura"] = "rapida"
        _, _, falas, _ = self._rodar(["tchau"], pedido_inicial="")
        self.assertFalse(any("Em que posso ajudar" in f for f in falas))

    def test_desarmar_dentro_da_sessao_retorna_true(self):
        desarmou, saida, falas, ao_llm = self._rodar(["volta para palmas", "tchau"])
        self.assertTrue(desarmou)
        self.assertEqual(ao_llm, [])
        self.assertIn("turno: desarmar", saida)
        self.assertIn("Certo, senhor, só palmas.", falas)


class TestModoEscutaDespertar(unittest.TestCase):
    def _cfg_rapido(self, *, apos_palmas: bool = False):
        cfg = copy.deepcopy(CFG)
        cfg["palmas"]["espera_apos_ativar_s"] = 0.05
        cfg["gravacao"]["silencio_s"] = 0.25
        cfg["gravacao"]["descartar_abertura_s"] = 0.05
        cfg["despertar"]["ativo"] = True
        cfg["despertar"]["apos_palmas"] = apos_palmas
        cfg["despertar"]["silencio_s"] = 0.25
        cfg["despertar"]["min_fala_s"] = 0.12
        cfg["despertar"]["max_fala_s"] = 6.0
        cfg["despertar"]["intervalo_min_s"] = 0.2
        return cfg

    def test_desarmado_ignora_fala(self):
        cfg = self._cfg_rapido(apos_palmas=True)
        chamadas_stt = []
        sessoes = []

        def fake_stt(_cfg, _wav):
            chamadas_stt.append(True)
            return {"text": "jarvis que horas são", "language": "pt", "confidence": 1.0}

        with trocar("Microfone",
                               lambda c: _MicFalaLimitada(c, silencio_s=0.3, fala_s=0.5, max_blocos=120)), \
                mock.patch.object(claps.mcp_voz, "iniciar_servidor", lambda *a: None), \
                trocar("transcrever", fake_stt), \
                trocar("executar_sessao", lambda *a, **kw: sessoes.append(kw)), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                claps.modo_escuta(cfg, False)
        self.assertEqual(chamadas_stt, [])
        self.assertEqual(sessoes, [])

    def test_armado_com_jarvis_abre_sessao_com_pedido(self):
        cfg = self._cfg_rapido(apos_palmas=False)
        pedidos = []

        def fake_stt(_cfg, _wav):
            # Palavra curta pode vir com logprob ~ -1.0 (abaixo de [filtro] -0.8, mas >= [despertar] -1.3).
            return {"text": "Jarvis, que horas são?", "language": "pt",
                    "confidence": 1.0, "logprob": -1.05}

        mics = []

        def fake_sessao(*_a, **kw):
            pedidos.append(kw.get("pedido_inicial"))
            mics.append(kw.get("mic_aberto"))
            raise KeyboardInterrupt

        with trocar("Microfone",
                               lambda c: _MicFalaLimitada(c, silencio_s=0.3, fala_s=0.25, max_blocos=200)), \
                mock.patch.object(claps.mcp_voz, "iniciar_servidor", lambda *a: None), \
                trocar("transcrever", fake_stt), \
                trocar("executar_sessao", fake_sessao), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                claps.modo_escuta(cfg, False)
        self.assertEqual(pedidos, ["que horas são?"])
        # A sessão herda o microfone da escuta ainda aberto (sem reabrir nem transitório).
        self.assertIsNotNone(mics[0])
        self.assertFalse(mics[0].aberto)  # fechado pelo finally da escuta depois da sessão

    def test_armado_sem_jarvis_nao_abre_e_nao_loga_texto(self):
        cfg = self._cfg_rapido(apos_palmas=False)
        sessoes = []
        saida = io.StringIO()

        def fake_stt(_cfg, _wav):
            return {"text": "conversa secreta privada", "language": "pt", "confidence": 1.0}

        with trocar("Microfone",
                               lambda c: _MicFalaLimitada(c, silencio_s=0.3, fala_s=0.5, max_blocos=120)), \
                mock.patch.object(claps.mcp_voz, "iniciar_servidor", lambda *a: None), \
                trocar("transcrever", fake_stt), \
                trocar("executar_sessao", lambda *a, **kw: sessoes.append(kw)), \
                contextlib.redirect_stdout(saida):
            with self.assertRaises(KeyboardInterrupt):
                claps.modo_escuta(cfg, True)
        self.assertEqual(sessoes, [])
        self.assertIn("despertar: ignorado", saida.getvalue())
        self.assertNotIn("conversa secreta", saida.getvalue())

    def test_trava_fala_ativa_nao_transcreve(self):
        cfg = self._cfg_rapido(apos_palmas=False)
        chamadas_stt = []

        def fake_stt(_cfg, _wav):
            chamadas_stt.append(True)
            return {"text": "jarvis", "language": "pt", "confidence": 1.0}

        with mcp_voz.TRAVA_FALA, \
                trocar("Microfone",
                                  lambda c: _MicFalaLimitada(c, silencio_s=0.3, fala_s=0.5, max_blocos=120)), \
                mock.patch.object(claps.mcp_voz, "iniciar_servidor", lambda *a: None), \
                trocar("transcrever", fake_stt), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                claps.modo_escuta(cfg, False)
        self.assertEqual(chamadas_stt, [])

    def test_fala_curta_demais_nao_chama_stt(self):
        cfg = self._cfg_rapido(apos_palmas=False)
        cfg["despertar"]["min_fala_s"] = 0.8  # acima da fala de 0.3s do microfone falso
        chamadas_stt = []
        saida = io.StringIO()

        with trocar("Microfone",
                               lambda c: _MicFalaLimitada(c, silencio_s=0.3, fala_s=0.3, max_blocos=100)), \
                mock.patch.object(claps.mcp_voz, "iniciar_servidor", lambda *a: None), \
                trocar("transcrever", lambda *a: chamadas_stt.append(True)), \
                contextlib.redirect_stdout(saida):
            with self.assertRaises(KeyboardInterrupt):
                claps.modo_escuta(cfg, True)
        self.assertEqual(chamadas_stt, [])
        self.assertIn("despertar: ignorado (curto", saida.getvalue())

    def test_stt_em_cpu_desliga_despertar_e_avisa_uma_vez(self):
        cfg = self._cfg_rapido(apos_palmas=False)
        chamadas_stt = []
        saida = io.StringIO()
        fake_transcritor = SimpleNamespace(atual=("small", "cpu", "int8"))

        with trocar("_TRANSCRITOR", fake_transcritor), \
                trocar("Microfone",
                                  lambda c: _MicFalaLimitada(c, silencio_s=0.3, fala_s=0.5, max_blocos=120)), \
                mock.patch.object(claps.mcp_voz, "iniciar_servidor", lambda *a: None), \
                trocar("transcrever", lambda *a: chamadas_stt.append(True)), \
                contextlib.redirect_stdout(saida):
            with self.assertRaises(KeyboardInterrupt):
                claps.modo_escuta(cfg, False)
        self.assertEqual(chamadas_stt, [])
        self.assertEqual(saida.getvalue().count("despertar por voz desligado"), 1)

    def test_arma_apos_primeira_sessao_por_palmas_e_desarma_no_retorno(self):
        cfg = self._cfg_rapido(apos_palmas=True)
        chamadas_sessao = []

        class UmaPalmaDepoisNada:
            limiar = 0.25
            disparou = False

            def __init__(self, _cfg):
                pass

            def reiniciar(self):
                pass

            def processar(self, _pico, _t):
                if not UmaPalmaDepoisNada.disparou:
                    UmaPalmaDepoisNada.disparou = True
                    return True
                return False

        def fake_stt(_cfg, _wav):
            return {"text": "jarvis, volta para palmas", "language": "pt", "confidence": 1.0}

        def fake_sessao(*_a, **kw):
            chamadas_sessao.append(kw.get("pedido_inicial"))
            if len(chamadas_sessao) == 1:
                return False  # 1ª sessão por palmas -> arma despertar
            return True  # 2ª sessão por voz pediu desarmar

        with trocar("Microfone",
                               lambda c: _MicFalaLimitada(c, silencio_s=0.3, fala_s=0.5, max_blocos=150)), \
                trocar("DetectorPalmas", UmaPalmaDepoisNada), \
                mock.patch.object(claps.mcp_voz, "iniciar_servidor", lambda *a: None), \
                trocar("transcrever", fake_stt), \
                trocar("executar_sessao", fake_sessao), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                claps.modo_escuta(cfg, False)
        # 1ª por palmas (None), 2ª por voz ("volta para palmas"), depois desarmada (não reabre)
        self.assertEqual(chamadas_sessao, [None, "volta para palmas"])


if __name__ == "__main__":
    unittest.main()
