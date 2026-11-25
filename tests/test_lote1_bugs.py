"""Reproduções dos bugs do lote 1 (revisão e9600ae..f988122). Sem microfone real, Chrome,
rede externa ou LLM: microfone falso, repositório e cota em pasta temporária."""

import argparse
import contextlib
import copy
import io
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import warnings
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))
sys.path.insert(0, str(PASTA / "evals"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import acoes  # noqa: E402
import claps  # noqa: E402
import eval_ferramentas  # noqa: E402
import eval_roteador  # noqa: E402
import llm_nuvem  # noqa: E402
import mcp_voz  # noqa: E402
import memoria_fatos  # noqa: E402
from microfone_falso import MicrofoneFalso  # noqa: E402
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402

COMPOSTA = "anota que amanhã eu preciso pesquisar o edital e abrir o relatório"
FATO = "amanhã eu preciso pesquisar o edital e abrir o relatório"


def cfg_memoria(tmp: str, confirmar: bool = True) -> dict:
    cfg = copy.deepcopy(CFG)
    cfg["memoria"] = {"ativo": True, "arquivo": str(Path(tmp) / "memoria.jsonl"),
                      "max_fatos": 100, "max_no_prompt": 10, "confirmar": confirmar}
    cfg["comandos"] = {"relatorio": {"frases": ["abrir o relatório"], "cmd": ["true"],
                                     "resposta": "Pronto."}}
    cfg["pesquisa"]["cmd"] = ["true"]  # nunca abrir o Chrome no teste
    return cfg


def fatos_em(tmp: str) -> list[str]:
    repo = memoria_fatos.RepositorioFatos(Path(tmp) / "memoria.jsonl")
    return [f.texto for f in repo.listar()]


class TestFatoCompostoNaoDivide(unittest.TestCase):  # 1
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)

    def test_sessao_guarda_um_fato_so_e_nao_executa_o_resto(self):
        with tempfile.TemporaryDirectory() as tmp:
            saida, executados, ao_llm = rodar_sessao(cfg_memoria(tmp), [COMPOSTA, "sim", "tchau"])
            self.assertEqual((executados, ao_llm), ([], []))
            self.assertEqual(fatos_em(tmp), [FATO])
            self.assertNotIn("pedidos na mesma fala", saida)

    def test_memoria_vem_antes_de_pesquisa_no_comeco_do_fato(self):
        with tempfile.TemporaryDirectory() as tmp:
            fala = "lembra que abrir o relatório e pesquisar o edital é na sexta"
            _, executados, ao_llm = rodar_sessao(cfg_memoria(tmp, False), [fala, "tchau"])
            self.assertEqual((executados, ao_llm), ([], []))
            self.assertEqual(fatos_em(tmp), ["abrir o relatório e pesquisar o edital é na sexta"])

    def test_listar_continua_dividindo(self):
        self.assertFalse(memoria_fatos.ocupa_fala_inteira("O que você lembra e que horas são?"))

    def test_eval_do_roteador_espelha_a_sessao(self):
        comandos = claps.carregar_comandos(CFG)
        rotas = eval_roteador.rotear_fala(CFG, comandos, claps.FiltroTranscricao(CFG), COMPOSTA)
        self.assertEqual(rotas, ["memoria:guardar"])


class TestBuscaSemStopword(unittest.TestCase):  # 2
    def _repo(self, tmp: str) -> memoria_fatos.RepositorioFatos:
        repo = memoria_fatos.RepositorioFatos(Path(tmp) / "memoria.jsonl")
        repo.adicionar("eu gosto de café sem açúcar")
        repo.adicionar("eu moro em Recife")
        return repo

    def test_nao_casa_stopword_nem_sobreposicao_fraca(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            for consulta in ("eu moro em Manaus", "eu estudo em Manaus", "o que eu", "de"):
                self.assertEqual(repo.buscar(consulta), [], consulta)
            self.assertIsNone(repo.remover("eu moro em manaus"))
            self.assertEqual(len(repo.listar()), 2)

    def test_casa_com_maioria_dos_termos(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            for consulta in ("cafe", "eu gosto de café", "que eu gosto muito de café"):
                self.assertEqual([f.texto for f in repo.buscar(consulta)],
                                 ["eu gosto de café sem açúcar"], consulta)

    def test_sessao_esquecer_fato_inexistente(self):
        warnings.simplefilter("ignore", ResourceWarning)
        with tempfile.TemporaryDirectory() as tmp:
            memoria_fatos.RepositorioFatos(Path(tmp) / "memoria.jsonl").adicionar(
                "eu gosto de café sem açúcar")
            saida, _, _ = rodar_sessao(cfg_memoria(tmp, False),
                                       ["esquece que eu moro em Manaus", "tchau"])
            self.assertIn("Não encontrei nada sobre isso na memória", saida)
            self.assertEqual(fatos_em(tmp), ["eu gosto de café sem açúcar"])


class TestFalarRecusaNavegador(unittest.TestCase):  # 3
    def setUp(self):
        self.voz = mock.Mock()
        self.srv = mcp_voz.ServidorAvisos(self.voz, porta=0)
        self.addCleanup(self.srv.parar)

    def _post(self, cabecalhos: dict) -> int:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.srv.porta}/falar", method="POST",
            data=json.dumps({"texto": "golpe"}).encode(), headers=cabecalhos)
        abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        try:
            with abrir(req, timeout=2) as r:
                return r.status
        except urllib.error.HTTPError as e:
            e.close()
            return e.code

    def test_recusa_content_type_e_origin(self):
        casos = [
            ({"Content-Type": "text/plain"}, 415),
            ({"Content-Type": "application/x-www-form-urlencoded"}, 415),
            ({"Content-Type": "application/jsonx"}, 415),
            ({"Content-Type": "text/plain", "Origin": "https://exemplo.test"}, 403),
            ({"Content-Type": "application/json", "Origin": "null"}, 403),
            ({"Content-Type": "application/json", "Origin": ""}, 403),
        ]
        for cabecalhos, codigo in casos:
            self.assertEqual(self._post(cabecalhos), codigo, cabecalhos)
        time.sleep(0.3)
        self.voz.falar.assert_not_called()

    def test_aceita_json_com_charset(self):
        self.assertEqual(self._post({"Content-Type": "Application/JSON; charset=utf-8"}), 200)


class _VozLenta:
    """Registra falas simultâneas; `liberar` segura a fala do aviso."""

    def __init__(self):
        self.trava = threading.Lock()
        self.ativas = self.maximo = 0
        self.falas: list[str] = []
        self.aviso_comecou = threading.Event()
        self.liberar = threading.Event()
        self.ultima_medida = None

    def falar(self, texto, ao_nivel=None, parar=None):
        with self.trava:
            self.ativas += 1
            self.maximo = max(self.maximo, self.ativas)
            self.falas.append(texto)
        if texto == "aviso":
            self.aviso_comecou.set()
            self.liberar.wait(5)
        else:
            time.sleep(0.05)
        with self.trava:
            self.ativas -= 1
        return False


def esperar(condicao, prazo: float = 3.0) -> bool:
    fim = time.monotonic() + prazo
    while time.monotonic() < fim:
        if condicao():
            return True
        time.sleep(0.01)
    return condicao()


class _MicEscuta(MicrofoneFalso):  # o que o modo_escuta consulta além da interface básica
    sem_fone = False


class TestFalaSerializada(unittest.TestCase):  # 4
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.voz = _VozLenta()
        self.addCleanup(self.voz.liberar.set)

    def _aviso_em_curso(self) -> mcp_voz.ServidorAvisos:
        srv = mcp_voz.ServidorAvisos(self.voz, porta=0)
        self.addCleanup(srv.parar)
        srv.receber("aviso")
        self.assertTrue(self.voz.aviso_comecou.wait(2))
        return srv

    def _em_thread(self, funcao) -> threading.Thread:
        t = threading.Thread(target=funcao, daemon=True)
        t.start()
        return t

    def test_sessao_espera_o_aviso_em_curso(self):
        self._aviso_em_curso()
        cfg = copy.deepcopy(CFG)
        cfg["gravacao"]["descartar_abertura_s"] = 0.1
        cfg["interrupcao"] = {"ativo": False}

        def sessao():
            with mock.patch.object(claps, "Microfone",
                                   lambda c: MicrofoneFalso(c, ritmo=0.05)), \
                    mock.patch.object(claps, "tocar_bipe", lambda c: None), \
                    mock.patch.object(claps, "transcrever",
                                      lambda c, w: {"text": "tchau", "language": "pt",
                                                    "confidence": 1.0}):
                claps.executar_sessao(cfg, voz=self.voz, tela=None)

        with contextlib.redirect_stdout(io.StringIO()):
            t = self._em_thread(sessao)
            time.sleep(0.4)
            self.assertEqual(self.voz.falas, ["aviso"])  # a saudação espera
            self.voz.liberar.set()
            t.join(10)
        self.assertFalse(t.is_alive())
        self.assertGreater(len(self.voz.falas), 1)
        self.assertEqual(self.voz.maximo, 1)

    def test_modo_antigo_espera_o_aviso(self):
        self._aviso_em_curso()
        with mock.patch.object(claps, "transcrever", lambda c, w: {"text": "oi"}), \
                mock.patch.object(claps, "conversar", lambda c, t: "resposta"), \
                contextlib.redirect_stdout(io.StringIO()):
            t = self._em_thread(lambda: claps.responder(CFG, b"wav", self.voz))
            time.sleep(0.2)
            self.assertEqual(self.voz.falas, ["aviso"])
            self.voz.liberar.set()
            t.join(5)
        self.assertEqual(self.voz.falas, ["aviso", "resposta"])
        self.assertEqual(self.voz.maximo, 1)

    def test_aviso_ja_na_fila_e_adiado_se_a_sessao_comecou(self):
        em_sessao = threading.Event()
        srv = mcp_voz.ServidorAvisos(self.voz, porta=0, em_sessao=em_sessao.is_set)
        self.addCleanup(srv.parar)
        srv.receber("aviso")
        self.assertTrue(self.voz.aviso_comecou.wait(2))
        srv.receber("segundo")  # na fila de fala antes de a sessão abrir
        em_sessao.set()
        self.voz.liberar.set()
        self.assertTrue(esperar(lambda: len(srv._adiados) == 1))
        self.assertEqual(self.voz.falas, ["aviso"])
        em_sessao.clear()
        self.assertEqual(srv.drenar_fila(), 1)
        self.assertTrue(esperar(lambda: self.voz.falas == ["aviso", "segundo"]))

    def _modo_escuta(self, em_sessao: bool, gravar, trabalho) -> list[bool]:
        """Uma ativação por palmas em modo_escuta; devolve o estado de sessao_ativa visto
        na gravação/sessão (`trabalho`) e depois dela."""
        cfg = copy.deepcopy(CFG)
        cfg["sessao"]["ativo"] = em_sessao
        estado, vistos = {}, []

        def iniciar(_cfg, _voz, em):
            estado["em"] = em
            return None

        class UmaPalma:
            limiar, vezes = 0.5, 0

            def __init__(self, _cfg):
                pass

            def reiniciar(self):
                pass

            def processar(self, pico, t):
                UmaPalma.vezes += 1
                if UmaPalma.vezes > 1:  # voltou a escutar: confere e sai
                    vistos.append(estado["em"]())
                    raise KeyboardInterrupt
                return True

        def marcar(*_a, **_kw):
            vistos.append(estado["em"]())
            return trabalho()

        with mock.patch.object(claps, "Microfone", _MicEscuta), \
                mock.patch.object(claps, "DetectorPalmas", UmaPalma), \
                mock.patch.object(claps.mcp_voz, "iniciar_servidor", iniciar), \
                mock.patch.object(claps, "posicionar_apos_bipe", lambda c, m: None), \
                mock.patch.object(claps, "gravar_fala", gravar or (lambda *a: b"wav")), \
                mock.patch.object(claps, "responder" if not em_sessao else "executar_sessao",
                                  marcar), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                claps.modo_escuta(cfg, False)
        return vistos

    def test_modo_antigo_marca_sessao_ativa_na_gravacao_e_na_resposta(self):
        na_gravacao = []

        def gravar(*_a):
            na_gravacao.append(True)
            return b"wav"

        self.assertEqual(self._modo_escuta(False, gravar, lambda: None), [True, False])
        self.assertEqual(na_gravacao, [True])

    def test_modo_antigo_so_grava_depois_do_aviso(self):
        self._aviso_em_curso()
        gravou = threading.Event()

        def gravar(*_a):
            gravou.set()
            return b"wav"

        def rodar():
            self.vistos = self._modo_escuta(False, gravar, lambda: None)

        t = self._em_thread(rodar)
        self.assertFalse(gravou.wait(0.3))
        self.voz.liberar.set()
        self.assertTrue(gravou.wait(3))
        t.join(5)

    def test_falha_do_microfone_apos_ativar_libera_sessao_ativa(self):
        def gravar(*_a):
            raise RuntimeError("microfone falhou")

        with mock.patch.object(claps.time, "sleep", lambda s: None):
            self.assertEqual(self._modo_escuta(False, gravar, lambda: None), [False])


class TestEvalContaNaCota(unittest.TestCase):  # 5
    def test_eval_usa_o_arquivo_de_cota_do_servico(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "cota_nuvem.json"
            cfg = copy.deepcopy(CFG)
            cfg["llm_nuvem"]["arquivo_cota"] = str(arq)
            args = argparse.Namespace(backend="gemini", modelo=None, timeout=5)
            reais = llm_nuvem.Gemini
            resposta = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()

            def sem_rede(*a, **kw):
                return reais(*a, abrir=lambda req, timeout: io.BytesIO(resposta), **kw)

            with mock.patch.object(llm_nuvem, "Gemini", sem_rede), \
                    mock.patch.object(llm_nuvem, "chave", lambda p: "chave-falsa"):
                _, chamar = eval_ferramentas.criar_chamador(args, cfg)
                chamar([{"role": "user", "content": "oi"}], None)
            self.assertEqual(json.loads(arq.read_text())["usados"], 1)

    def test_dois_processos_nao_apagam_a_contagem_um_do_outro(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "cota_nuvem.json"
            servico = llm_nuvem.ControladorCota(arquivo=arq)
            ev = llm_nuvem.ControladorCota(arquivo=arq)
            ev.registrar()
            ev.registrar()
            servico.registrar()
            self.assertEqual(json.loads(arq.read_text())["usados"], 3)


class TestConfirmacaoComNegacao(unittest.TestCase):  # 6
    def test_sim_com_negacao_nunca_confirma(self):
        for fala in ("sim não guarda", "sim nao apaga", "Sim, não salva", "pode não guardar",
                     "sim cancela", "sim nem pensar", "Jarvis, sim, não precisa"):
            self.assertIsNot(memoria_fatos.resposta_confirmacao(fala), True, fala)

    def test_sessao_nao_apaga(self):
        warnings.simplefilter("ignore", ResourceWarning)
        with tempfile.TemporaryDirectory() as tmp:
            memoria_fatos.RepositorioFatos(Path(tmp) / "memoria.jsonl").adicionar(
                "eu gosto de café")
            rodar_sessao(cfg_memoria(tmp), ["esquece sobre café", "sim nao apaga", "tchau"])
            self.assertEqual(fatos_em(tmp), ["eu gosto de café"])


class TestFalaMuleta(unittest.TestCase):  # 7
    def test_fala_jarvis_nao_vira_pedido(self):
        self.assertEqual(acoes.dividir_pedidos("Fala, Jarvis, que horas são?"),
                         ["Fala Jarvis, que horas são?"])  # muletas juntas ao pedido


if __name__ == "__main__":
    unittest.main()
