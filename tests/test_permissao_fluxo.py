"""Consumidor dos pedidos de permissão no claps (Bloco C3), sem microfone real.

MicrofoneFalso no lugar do pw-record; transcrever e a voz são falsos; o ServidorAvisos é
o real, em 127.0.0.1 na porta 0, com timeout curto. O pedido entra por uma thread que
chama srv.solicitar(...), como a thread HTTP faria.

Rodar: JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest tests.test_permissao_fluxo -v
"""

import contextlib
import copy
import io
import os
import sys
import threading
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
from jarvis_claps.integracoes import mcp_voz  # noqa: E402
from jarvis_claps.integracoes import permissoes  # noqa: E402
from microfone_falso import MicrofoneFalso, trocar  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))
MARCADOR = "segredo-marcador-xyz"
FALA_MARCADA = "Aprova, Jarvis"  # o que o "senhor" diz; nunca pode ir ao log


def _pcfg(**kw) -> dict:
    sec = {"ativo": True, "timeout_hook": 20, "janela_escuta": 8, "logprob_min": -0.8}
    sec.update(kw)
    return permissoes.ler_config({"permissoes": sec})


def _cfg_rapido() -> dict:
    cfg = copy.deepcopy(CFG)
    cfg["gravacao"]["descartar_abertura_s"] = 0.05
    cfg["gravacao"]["silencio_s"] = 0.3
    cfg.pop("permissoes", None)
    return cfg


def _stt(texto: str, logprob: float | None = -0.3) -> dict:
    r = {"text": texto, "language": "pt", "confidence": 1.0}
    if logprob is not None:
        r["logprob"] = logprob
    return r


def esperar(condicao, limite: float = 5.0) -> bool:
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        if condicao():
            return True
        time.sleep(0.01)
    return condicao()


class _Cliente:
    """Um hook pedindo permissão (bloqueia em srv.solicitar numa thread)."""

    def __init__(self, srv: mcp_voz.ServidorAvisos, cmd: str = f"git status {MARCADOR}",
                 ferramenta: str = "Bash", atraso: float = 0.0):
        self.res: dict = {}

        def alvo():
            if atraso:
                time.sleep(atraso)
            self.res["v"] = srv.solicitar("claude", ferramenta, {"command": cmd},
                                          "/home/x/proj")

        self.t = threading.Thread(target=alvo, daemon=True)
        self.t.start()

    def decisao(self, limite: float = 10.0) -> str | None:
        self.t.join(limite)
        return self.res.get("v", {}).get("decisao")


class _VozFalsa:
    def __init__(self):
        self.falas: list[str] = []
        self.com_trava: list[bool] = []
        self.primeira = threading.Event()

    def falar(self, texto, ao_nivel=None, parar=None):
        self.falas.append(texto)
        self.com_trava.append(mcp_voz.TRAVA_FALA.locked())
        self.primeira.set()


class TestAtenderPermissao(unittest.TestCase):
    def setUp(self):
        self.saida = io.StringIO()
        self._redir = contextlib.redirect_stdout(self.saida)
        self._redir.__enter__()
        self.addCleanup(self._redir.__exit__, None, None, None)
        self.cfg = _cfg_rapido()
        self.pcfg = _pcfg()
        self.srv = mcp_voz.ServidorAvisos(None, porta=0, permissoes_cfg=self.pcfg,
                                          timeout_permissao=10)
        self.addCleanup(self.srv.parar)
        self.srv.registrar_consumidor(True)
        self.falas: list[str] = []
        self.chamadas_stt = 0
        self.bipes: list[float] = []
        pilha = contextlib.ExitStack()
        self.addCleanup(pilha.close)
        pilha.enter_context(trocar("tocar_bipe", lambda c: self.bipes.append(time.monotonic())))

    def _atender(self, stt, *, mic=None, ferramenta="Bash", cmd=f"git status {MARCADOR}",
                 falar=None, **kw):
        cliente = _Cliente(self.srv, cmd=cmd, ferramenta=ferramenta)
        self.assertTrue(self.srv.tem_pedido.wait(3))
        mic = mic or MicrofoneFalso(self.cfg, silencio_s=0.3, fala_s=0.5)
        mic.abrir()
        self.mic = mic

        def transcrever(_cfg, _wav):
            self.chamadas_stt += 1
            if isinstance(stt, BaseException):
                raise stt
            return stt

        with trocar("transcrever", transcrever):
            ret = claps.atender_permissao(self.cfg, self.srv, mic, None, self.pcfg,
                                          falar or self.falas.append, **kw)
        return ret, cliente.decisao()

    # ---- fix pass (revisão) ----

    def test_desligamento_armado_responde_ask_sem_falar(self):
        antes = []
        with trocar("desligamento_pendente", lambda: "desligar"):
            ret, dec = self._atender(_stt(FALA_MARCADA, -0.3), antes=lambda: antes.append(1))
        self.assertEqual((ret, dec), ("ask", "ask"))
        self.assertEqual(self.falas, [])
        self.assertEqual((self.chamadas_stt, self.bipes, antes), (0, [], []))
        self.assertEqual(self.mic.tempo, 0)  # nem abriu a janela

    def test_bipe_e_descarte_minimo_antes_da_janela(self):
        bipes = self.bipes

        class MicRegistro(MicrofoneFalso):
            def descartar(self, segundos):
                super().descartar(segundos)
                self.ultimo_descarte = (self.tempo, len(bipes))

        self._atender(_stt(FALA_MARCADA, -0.3), mic=MicRegistro(self.cfg, silencio_s=0.3, fala_s=0.5))
        self.assertEqual(len(self.bipes), 1)
        g = self.cfg["gravacao"]
        minimo = max(self.cfg["sessao"]["eco_s"], g["descartar_apos_bipe_s"], 0.8)
        # Microfone cru: reabre (tempo 0), descarta a abertura, toca o bipe e descarta o
        # mínimo depois dele; só então a janela começa.
        fim, n_bipes = self.mic.ultimo_descarte
        self.assertEqual(n_bipes, 1)  # o último descarte é o de depois do bipe
        self.assertGreaterEqual(fim, g["descartar_abertura_s"] + minimo - 1e-6)

    def test_bipe_e_instante_de_aceitar_na_escuta_continua(self):
        cfg = self.cfg
        registro = {}

        class EscutaFalsa(MicrofoneFalso):
            def silenciar(self):
                pass

            def ouvir(self, aceitar_em):
                registro["aceitar"] = aceitar_em
                registro["agora"] = time.monotonic()

        ret, _ = self._atender(_stt("Não.", -0.2), mic=EscutaFalsa(cfg, silencio_s=0.3, fala_s=0.5))
        self.assertEqual(ret, "deny")
        self.assertEqual(len(self.bipes), 1)
        self.assertLessEqual(self.bipes[0], registro["agora"])
        minimo = max(cfg["sessao"]["eco_s"], cfg["gravacao"]["descartar_apos_bipe_s"], 0.8)
        self.assertGreaterEqual(registro["aceitar"] - registro["agora"], minimo - 0.01)

    def test_antes_so_depois_de_confirmar_o_pedido(self):
        antes = []
        mic = MicrofoneFalso(self.cfg)
        mic.abrir()
        self.assertIsNone(claps.atender_permissao(self.cfg, self.srv, mic, None, self.pcfg,
                                                  self.falas.append, antes=lambda: antes.append(1)))
        self.assertEqual(antes, [])
        self._atender(_stt("Não.", -0.2), antes=lambda: antes.append(1))
        self.assertEqual(antes, [1])

    def test_ao_ouvir_chamado_antes_da_janela(self):
        marcas = []
        self._atender(_stt("Não.", -0.2), ao_ouvir=lambda: marcas.append(self.chamadas_stt))
        self.assertEqual(marcas, [0])

    def test_falar_falhou_responde_ask_sem_janela(self):
        def falar(t):
            raise RuntimeError("pw-play caiu")

        ret, dec = self._atender(_stt(FALA_MARCADA, -0.3), falar=falar)
        self.assertEqual((ret, dec), ("ask", "ask"))
        self.assertEqual((self.chamadas_stt, self.bipes, self.mic.tempo), (0, [], 0))

    def test_falar_devolve_false_responde_ask_sem_janela(self):
        falas = []

        def falar(t):
            falas.append(t)
            return False

        ret, dec = self._atender(_stt(FALA_MARCADA, -0.3), falar=falar)
        self.assertEqual((ret, dec), ("ask", "ask"))
        self.assertEqual((len(falas), self.chamadas_stt), (1, 0))

    def test_oserror_ao_reabrir_o_microfone_e_ask(self):
        class MicQueNaoReabre(MicrofoneFalso):
            vezes = 0

            def abrir(self):
                MicQueNaoReabre.vezes += 1
                if MicQueNaoReabre.vezes > 1:
                    raise OSError("pw-record sumiu")
                super().abrir()

        ret, dec = self._atender(_stt(FALA_MARCADA, -0.3),
                                 mic=MicQueNaoReabre(self.cfg, silencio_s=0.3, fala_s=0.5))
        self.assertEqual((ret, dec), ("ask", "ask"))
        self.assertEqual(self.chamadas_stt, 0)
        self.assertEqual(self.falas[-1], "Deixei para confirmar na tela, senhor.")

    def test_aprova_com_pedido_aprovavel(self):
        ret, dec = self._atender(_stt(FALA_MARCADA, -0.3))
        self.assertEqual((ret, dec), ("allow", "allow"))
        self.assertEqual(self.falas[-1], "Aprovado, senhor.")
        self.assertEqual(len(self.falas), 2)
        self.assertIn(MARCADOR, self.falas[0])  # fala a frase do pedido

    def test_aprova_com_pedido_nao_aprovavel_vira_ask(self):
        ret, dec = self._atender(_stt(FALA_MARCADA, -0.3), cmd="rm -rf /tmp/x | ls")
        self.assertEqual((ret, dec), ("ask", "ask"))
        self.assertEqual(self.falas[-1], "Deixei para confirmar na tela, senhor.")

    def test_nao_nega(self):
        ret, dec = self._atender(_stt("Não.", -0.3))
        self.assertEqual((ret, dec), ("deny", "deny"))
        self.assertEqual(self.falas[-1], "Negado, senhor.")

    def test_sim_sozinho_e_ask(self):
        self.assertEqual(self._atender(_stt("Sim.", -0.2)), ("ask", "ask"))

    def test_silencio_e_ask_sem_stt(self):
        mic = MicrofoneFalso(self.cfg, silencio_s=1.0, fala_s=0.0)
        pcfg = dict(self.pcfg, janela_escuta=3)
        self.pcfg = pcfg
        ret, dec = self._atender(_stt(FALA_MARCADA), mic=mic)
        self.assertEqual((ret, dec), ("ask", "ask"))
        self.assertEqual(self.chamadas_stt, 0)
        self.assertEqual(self.falas[-1], "Deixei para confirmar na tela, senhor.")

    def test_logprob_baixo_e_ask(self):
        self.assertEqual(self._atender(_stt(FALA_MARCADA, -2.0)), ("ask", "ask"))

    def test_erro_no_stt_e_ask(self):
        ret, dec = self._atender(RuntimeError("stt caiu"))
        self.assertEqual((ret, dec), ("ask", "ask"))
        self.assertEqual(self.falas[-1], "Deixei para confirmar na tela, senhor.")

    def test_alucinacao_filtrada_e_ask(self):
        ret, dec = self._atender(_stt("Legendas pela comunidade Amara.org", -0.1))
        self.assertEqual((ret, dec), ("ask", "ask"))

    def test_expirado_durante_a_gravacao_nao_responde_nem_confirma(self):
        srv = self.srv

        class MicQueExpira(MicrofoneFalso):
            def ler_bloco(self):
                if self.tempo > 0.1 and srv.tem_pedido.is_set():
                    srv.registrar_consumidor(False)  # libera o pendente com ask
                return super().ler_bloco()

        mic = MicQueExpira(self.cfg, silencio_s=1.0, fala_s=0.5)
        ret, dec = self._atender(_stt(FALA_MARCADA), mic=mic)
        self.assertEqual(ret, "expirado")
        self.assertEqual(dec, "ask")  # quem decidiu foi o servidor
        self.assertEqual(self.falas[1:], [claps.PERMISSAO_EXPIROU])  # sem "Aprovado"
        self.assertEqual(self.chamadas_stt, 0)

    def test_expirado_durante_o_stt_nao_responde(self):
        srv = self.srv
        resultado = _stt(FALA_MARCADA, -0.3)

        def stt_lento(_cfg, _wav):
            srv.registrar_consumidor(False)
            return resultado

        cliente = _Cliente(srv)
        self.assertTrue(srv.tem_pedido.wait(3))
        mic = MicrofoneFalso(self.cfg, silencio_s=0.3, fala_s=0.5)
        mic.abrir()
        with trocar("transcrever", stt_lento):
            ret = claps.atender_permissao(self.cfg, srv, mic, None, self.pcfg, self.falas.append)
        self.assertEqual(ret, "expirado")
        self.assertEqual(cliente.decisao(), "ask")
        self.assertEqual(self.falas[1:], [claps.PERMISSAO_EXPIROU])

    def test_sem_pedido_devolve_none(self):
        mic = MicrofoneFalso(self.cfg)
        mic.abrir()
        self.assertIsNone(claps.atender_permissao(self.cfg, self.srv, mic, None, self.pcfg,
                                                  self.falas.append))
        self.assertEqual(self.falas, [])

    def test_log_sem_comando_nem_fala(self):
        self._atender(_stt(FALA_MARCADA, -0.3))
        log = self.saida.getvalue()
        self.assertNotIn(MARCADOR, log)
        self.assertNotIn("git status", log)
        self.assertNotIn(FALA_MARCADA, log)
        self.assertIn("🔐 permissão comando: allow", log.lower())


class TestGravarFalaInterromper(unittest.TestCase):
    def setUp(self):
        self.cfg = _cfg_rapido()

    def test_interromper_antes_da_fala_devolve_pedido(self):
        mic = MicrofoneFalso(self.cfg, silencio_s=1.0, fala_s=0.5)
        mic.abrir()
        r = claps.gravar_fala(self.cfg, mic, espera_fala_s=5, interromper=lambda: mic.tempo > 0.2)
        self.assertIs(r, claps.PEDIDO)
        self.assertLess(mic.tempo, 0.5)

    def test_nao_interrompe_depois_que_a_fala_comecou(self):
        mic = MicrofoneFalso(self.cfg, silencio_s=0.2, fala_s=0.8)
        mic.abrir()
        r = claps.gravar_fala(self.cfg, mic, espera_fala_s=5, interromper=lambda: mic.tempo > 0.5)
        self.assertIsInstance(r, bytes)

    def test_sem_interromper_igual_ao_antigo(self):
        mic = MicrofoneFalso(self.cfg, silencio_s=0.2, fala_s=0.5)
        mic.abrir()
        self.assertIsInstance(claps.gravar_fala(self.cfg, mic, espera_fala_s=5), bytes)


class _Reserva:
    """Como VozComReserva: `falar` é a voz da nuvem (Fish); `local` é o Piper."""

    def __init__(self, local, falha: bool = False):
        self.local = local
        self.nuvem: list[str] = []
        self.falha = falha

    def falar(self, texto, ao_nivel=None, parar=None):
        self.nuvem.append(texto)
        return False


class TestVozPermissao(unittest.TestCase):
    def test_padrao_usa_a_voz_local(self):
        local = _VozFalsa()
        reserva = _Reserva(local)
        self.assertIs(claps.voz_permissao(reserva, _pcfg()), local)
        self.assertIs(claps.voz_permissao(reserva, None), local)

    def test_voz_nuvem_usa_a_voz_normal(self):
        reserva = _Reserva(_VozFalsa())
        self.assertIs(claps.voz_permissao(reserva, _pcfg(voz_nuvem=True)), reserva)

    def test_voz_sem_reserva_e_a_propria(self):
        voz = _VozFalsa()
        self.assertIs(claps.voz_permissao(voz, _pcfg()), voz)
        self.assertIs(claps.voz_permissao(voz, _pcfg(voz_nuvem=True)), voz)


class _VozQueFalha(_VozFalsa):
    def falar(self, texto, ao_nivel=None, parar=None):
        super().falar(texto, ao_nivel, parar)
        if MARCADOR in texto:
            raise RuntimeError("pw-play caiu")


class TestSessaoComPedido(unittest.TestCase):
    """O pedido entra de forma determinística: na 2ª (ou n-ésima) espera de fala da
    sessão, o hook pede e só então a espera começa; o `interromper` devolve PEDIDO."""

    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)

    def _rodar(self, falas_stt, voz, *, pedido_na_espera: int = 1, extra=(),
               voz_nuvem: bool = False):
        cfg = _cfg_rapido()
        cfg["interrupcao"] = {"ativo": False}
        pcfg = _pcfg(voz_nuvem=voz_nuvem)
        srv = mcp_voz.ServidorAvisos(None, porta=0, permissoes_cfg=pcfg, timeout_permissao=15)
        srv.registrar_consumidor(True)
        restantes = list(falas_stt)
        pendente_no_stt = []
        clientes = []
        esperas = [0]
        gravar_real = claps.gravar_fala

        def gravar(*a, **kw):
            if kw.get("detector") is not None:  # espera de fala da sessão (não a janela)
                esperas[0] += 1
                if esperas[0] == pedido_na_espera:
                    clientes.append(_Cliente(srv))
                    self.assertTrue(srv.tem_pedido.wait(3))
                    self.assertIsNotNone(kw.get("interromper"))
            return gravar_real(*a, **kw)

        def transcrever(_cfg, _wav):
            pendente_no_stt.append(srv.tem_pedido.is_set())
            return restantes.pop(0) if restantes else _stt("tchau", -0.1)

        saida = io.StringIO()
        try:
            with contextlib.ExitStack() as pilha:
                for cm in (trocar("Microfone", lambda c: MicrofoneFalso(c, silencio_s=0.4,
                                                                        fala_s=0.5, ritmo=0.2)),
                           trocar("tocar_bipe", lambda c: None),
                           trocar("transcrever", transcrever),
                           trocar("gravar_fala", gravar),
                           trocar("conversar", lambda *a, **k: "Resposta do modelo."),
                           trocar("fone_conectado", lambda: False),
                           *extra,
                           contextlib.redirect_stdout(saida)):
                    pilha.enter_context(cm)
                claps.executar_sessao(cfg, voz=voz, tela=None, avisos=srv, pcfg=pcfg)
        finally:
            srv.parar()
        self.assertEqual(len(clientes), 1)
        return saida.getvalue(), clientes[0].decisao(), pendente_no_stt

    def test_pedido_durante_a_espera_e_atendido_e_a_sessao_continua(self):
        voz = _VozFalsa()
        log, dec, pendente = self._rodar([_stt(FALA_MARCADA, -0.3), _stt("tchau", -0.1)], voz)
        self.assertEqual(dec, "allow")
        self.assertEqual(pendente[0], True)  # a 1ª fala foi a resposta ao pedido
        frases = [f for f in voz.falas if MARCADOR in f]
        self.assertEqual(len(frases), 1)
        i = voz.falas.index(frases[0])
        self.assertEqual(voz.falas[i + 1], "Aprovado, senhor.")
        self.assertIn("Sessão encerrada (pedido)", log)  # continuou e o "tchau" encerrou
        self.assertNotIn(MARCADOR, log)
        self.assertNotIn(FALA_MARCADA, log)
        self.assertIn("🔐 permissão comando: allow", log)

    def test_frases_de_permissao_usam_a_voz_local(self):
        local = _VozFalsa()
        reserva = _Reserva(local)
        _, dec, _ = self._rodar([_stt("Não.", -0.2), _stt("tchau", -0.1)], reserva)
        self.assertEqual(dec, "deny")
        self.assertEqual([f for f in local.falas if MARCADOR in f].__len__(), 1)
        self.assertIn("Negado, senhor.", local.falas)
        self.assertFalse(any(MARCADOR in f or f == "Negado, senhor." for f in reserva.nuvem))
        self.assertTrue(reserva.nuvem)  # saudação e despedida seguem pela voz normal

    def test_voz_nuvem_frases_de_permissao_usam_a_voz_normal(self):
        local = _VozFalsa()
        reserva = _Reserva(local)
        _, dec, _ = self._rodar([_stt("Não.", -0.2), _stt("tchau", -0.1)], reserva,
                                voz_nuvem=True)
        self.assertEqual(dec, "deny")
        self.assertEqual(len([f for f in reserva.nuvem if MARCADOR in f]), 1)
        self.assertIn("Negado, senhor.", reserva.nuvem)
        self.assertFalse(any(MARCADOR in f or f == "Negado, senhor." for f in local.falas))

    def test_voz_falha_na_frase_responde_ask_sem_janela(self):
        voz = _VozQueFalha()
        log, dec, pendente = self._rodar([_stt("tchau", -0.1)], voz)
        self.assertEqual(dec, "ask")
        self.assertEqual(pendente, [False])  # só o "tchau": a janela não abriu
        self.assertIn("Sessão encerrada (pedido)", log)
        self.assertNotIn(MARCADOR, log)

    def test_pendencia_de_energia_e_descartada_antes_do_pedido(self):
        timers = mock.MagicMock()
        voz = _VozFalsa()
        log, dec, _ = self._rodar(
            [_stt("desliga o notebook", -0.1), _stt(FALA_MARCADA, -0.3),
             _stt("sim", -0.1), _stt("tchau", -0.1)],
            voz, pedido_na_espera=2,
            extra=(mock.patch.object(claps.pc, "_criar_timer", timers),
                   mock.patch("jarvis_claps.acoes.pc.subprocess.run")))
        self.assertEqual(dec, "allow")
        self.assertIn("turno: pc pendente descartado", log)
        timers.assert_not_called()  # o "sim" depois não confirmou o desligamento
        self.assertIsNone(claps.pc.desligamento_pendente())

    def test_sem_servidor_sessao_igual(self):
        cfg = _cfg_rapido()
        cfg["interrupcao"] = {"ativo": False}
        with trocar("Microfone", lambda c: MicrofoneFalso(c, ritmo=0.05)), \
                trocar("tocar_bipe", lambda c: None), \
                trocar("transcrever", lambda c, w: _stt("tchau", -0.1)), \
                contextlib.redirect_stdout(io.StringIO()) as saida:
            claps.executar_sessao(cfg, voz=None, tela=None)
        self.assertIn("Sessão encerrada (pedido)", saida.getvalue())


class _MicEscuta(MicrofoneFalso):
    sem_fone = False

    def __init__(self, cfg):
        super().__init__(cfg, silencio_s=0.6, fala_s=0.5, ritmo=0.2)


class TestModoEscutaComPedido(unittest.TestCase):
    """Sem sessão: o laço de escuta para, fala o pedido sob TRAVA_FALA, abre a janela,
    responde e volta a escutar."""

    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)

    def _rodar(self, cfg, stt, voz, disparar=True):
        estado: dict = {"srv": None, "em": None}
        decidido = threading.Event()
        clientes = []
        lendo = threading.Event()  # o laço de escuta já lê blocos

        def iniciar(_cfg, _voz, em):
            pc = permissoes.ler_config(_cfg)
            srv = mcp_voz.ServidorAvisos(_voz, porta=0, em_sessao=em, permissoes_cfg=pc,
                                         timeout_permissao=15)
            estado["srv"], estado["em"] = srv, em
            if disparar:
                def pedir():
                    lendo.wait(5)
                    c = _Cliente(srv)
                    clientes.append(c)
                    c.t.join(15)
                    decidido.set()
                threading.Thread(target=pedir, daemon=True).start()
            return srv

        class SemPalmas:
            limiar = 0.5

            def __init__(self, _cfg):
                pass

            def reiniciar(self):
                pass

            def processar(self, _pico, _t):
                lendo.set()
                if decidido.is_set() or not disparar:
                    raise KeyboardInterrupt
                return False

        vistos_em_sessao = []
        alvo = getattr(voz, "local", voz)
        falar_original = alvo.falar

        def falar(texto, *a, **kw):
            vistos_em_sessao.append(estado["em"]())
            return falar_original(texto, *a, **kw)

        alvo.falar = falar
        saida = io.StringIO()
        with trocar("Microfone", _MicEscuta), \
                trocar("DetectorPalmas", SemPalmas), \
                trocar("tocar_bipe", lambda c: None), \
                mock.patch.object(claps.mcp_voz, "iniciar_servidor", iniciar), \
                trocar("transcrever", lambda c, w: stt), \
                trocar("executar_sessao", lambda *a, **k: self.fail("não abre sessão")), \
                contextlib.redirect_stdout(saida):
            with self.assertRaises(KeyboardInterrupt):
                claps.modo_escuta(cfg, False, voz=voz)
        return saida.getvalue(), clientes, vistos_em_sessao, estado

    def _cfg(self):
        cfg = _cfg_rapido()
        cfg["despertar"]["ativo"] = False
        cfg["permissoes"] = {"ativo": True, "janela_escuta": 8}
        return cfg

    def test_nega_por_voz_sem_sessao(self):
        voz = _VozFalsa()
        log, clientes, vistos, estado = self._rodar(self._cfg(), _stt("Não.", -0.2), voz)
        self.assertEqual(clientes[0].decisao(), "deny")
        self.assertEqual(len(voz.falas), 2)
        self.assertIn(MARCADOR, voz.falas[0])
        self.assertEqual(voz.falas[1], "Negado, senhor.")
        self.assertEqual(voz.com_trava, [True, True])  # fala e janela sob TRAVA_FALA
        self.assertEqual(vistos, [True, True])  # avisos esperam durante o atendimento
        self.assertFalse(estado["em"]())  # liberado no fim
        self.assertFalse(mcp_voz.TRAVA_FALA.locked())
        self.assertFalse(estado["srv"]._consumidor)  # desregistrado no finally
        self.assertNotIn(MARCADOR, log)
        self.assertIn("🔐 permissão comando: deny", log)

    def test_sem_sessao_usa_a_voz_local(self):
        local = _VozFalsa()
        reserva = _Reserva(local)
        _, clientes, _, _ = self._rodar(self._cfg(), _stt("Não.", -0.2), reserva)
        self.assertEqual(clientes[0].decisao(), "deny")
        self.assertEqual(len(local.falas), 2)
        self.assertEqual(reserva.nuvem, [])

    def test_voz_nuvem_sem_sessao_usa_a_voz_normal(self):
        local = _VozFalsa()
        reserva = _Reserva(local)
        cfg = self._cfg()
        cfg["permissoes"]["voz_nuvem"] = True
        _, clientes, _, _ = self._rodar(cfg, _stt("Não.", -0.2), reserva)
        self.assertEqual(clientes[0].decisao(), "deny")
        self.assertEqual(len(reserva.nuvem), 2)
        self.assertIn(MARCADOR, reserva.nuvem[0])
        self.assertEqual(reserva.nuvem[1], "Negado, senhor.")
        self.assertEqual(local.falas, [])

    def test_desligamento_armado_sem_sessao_nao_fala(self):
        voz = _VozFalsa()
        with trocar("desligamento_pendente", lambda: "desligar"):
            _, clientes, _, _ = self._rodar(self._cfg(), _stt(FALA_MARCADA, -0.3), voz)
        self.assertEqual(clientes[0].decisao(), "ask")
        self.assertEqual(voz.falas, [])

    def test_desativado_nao_registra_consumidor(self):
        cfg = _cfg_rapido()
        cfg["despertar"]["ativo"] = False
        voz = _VozFalsa()
        with mock.patch.object(mcp_voz.ServidorAvisos, "registrar_consumidor") as reg:
            log, _, _, estado = self._rodar(cfg, _stt("Não.", -0.2), voz, disparar=False)
        reg.assert_not_called()
        self.assertEqual(voz.falas, [])
        self.assertNotIn("🔐", log)


if __name__ == "__main__":
    unittest.main()
