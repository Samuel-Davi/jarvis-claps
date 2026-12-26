"""Integração com o Routinely (routinely.py): credenciais, cliente HTTP com cache e a fala
do resumo. A API é um servidor falso em 127.0.0.1; nada sai da máquina."""

import copy
import http.server
import json
import os
import sys
import tempfile
import threading
import tomllib
import unittest
import warnings
from datetime import date, time
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps import cli as claps  # noqa: E402
from jarvis_claps.llm import cliente_llm  # noqa: E402
from jarvis_claps.integracoes import routinely  # noqa: E402
from jarvis_claps.acoes.agenda import Aula  # noqa: E402
from test_sessao_fluxo import rodar_sessao  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))
TOKEN = "rtly_teste_123"
DIA = date(2026, 11, 24)  # terça-feira
DADOS = {
    "date": "2026-11-24", "timezone": "America/Manaus",
    "blocks": [
        {"start": "09:00", "end": "10:00", "title": "Grafolão", "done": False},
        {"start": "10:15", "end": "11:00", "title": "Grafolão", "done": False},
        {"start": "07:00", "end": "08:00", "title": "Feito antes", "done": True},
        {"start": "23:00", "end": "24:00", "title": "Leitura", "done": False},
    ],
    "commitments": [{"start": "14:00", "end": "16:00", "title": "Ciência de Dados", "oneOff": False}],
    "tasksDue": [{"title": "Grafolão", "done": False}, {"title": "Entregar relatório", "done": False},
                 {"title": "Já entregue", "done": True}],
    "routineNotice": None,
}


class _Api(http.server.BaseHTTPRequestHandler):
    respostas: list = []  # (status, corpo) consumidos em ordem; o último se repete
    vistos: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        _Api.vistos.append((self.path, self.headers.get("Authorization")))
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            status, corpo = 401, {"code": "UNAUTHENTICATED"}
        else:
            status, corpo = _Api.respostas.pop(0) if len(_Api.respostas) > 1 else _Api.respostas[0]
        dados = json.dumps(corpo).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(dados)))
        self.end_headers()
        self.wfile.write(dados)


class ComServidor(unittest.TestCase):
    def setUp(self):
        _Api.respostas, _Api.vistos = [(200, DADOS)], []
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Api)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.api = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.dormir = mock.patch.object(routinely.relogio, "sleep", lambda s: None)
        self.dormir.start()

    def tearDown(self):
        self.dormir.stop()
        self.srv.shutdown()
        self.srv.server_close()


class TestCliente(ComServidor):
    def test_busca_com_bearer_e_data(self):
        c = routinely.ClienteRoutinely(self.api, TOKEN, timeout_s=5)
        self.assertEqual(c.buscar(DIA)["commitments"][0]["title"], "Ciência de Dados")
        self.assertEqual(_Api.vistos[0], ("/integrations/today?date=2026-11-24", f"Bearer {TOKEN}"))
        self.assertNotIn(TOKEN, repr(c))

    def test_401_desliga_e_nao_tenta_de_novo(self):
        c = routinely.ClienteRoutinely(self.api, "rtly_errado", timeout_s=5)
        with self.assertRaises(routinely.ErroRoutinely) as e:
            c.buscar(DIA)
        self.assertEqual((e.exception.codigo, c.desligado), ("token", "token"))
        with self.assertRaises(routinely.ErroRoutinely):
            c.buscar(DIA)
        self.assertEqual(len(_Api.vistos), 1)  # a 2ª nem chegou ao servidor

    def test_render_acordando_503_depois_200(self):
        _Api.respostas = [(503, {}), (200, DADOS)]
        c = routinely.ClienteRoutinely(self.api, TOKEN, timeout_s=5)
        self.assertEqual(c.buscar(DIA)["date"], "2026-11-24")
        self.assertEqual(len(_Api.vistos), 2)

    def test_429_e_formato_errado(self):
        _Api.respostas = [(429, {"code": "RATE_LIMITED"})]
        c = routinely.ClienteRoutinely(self.api, TOKEN, timeout_s=5)
        with self.assertRaises(routinely.ErroRoutinely) as e:
            c.buscar(DIA)
        self.assertEqual(e.exception.codigo, "limite")
        _Api.respostas = [(200, ["não", "é", "objeto"])]
        with self.assertRaises(routinely.ErroRoutinely):
            c.buscar(DIA)

    def test_obter_usa_cache(self):
        c = routinely.ClienteRoutinely(self.api, TOKEN, timeout_s=5)
        self.assertIsNotNone(c.obter(DIA, espera_s=5))
        self.assertIsNotNone(c.obter(DIA, espera_s=5))
        self.assertEqual(len(_Api.vistos), 1)


class TestCredenciais(unittest.TestCase):
    def test_env_e_ambiente(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {}, clear=True):
            env = Path(d) / ".env"
            self.assertIsNone(routinely.credenciais(Path(d)))
            env.write_text("# comentário\nROUTINELY_API=https://exemplo.com/\nROUTINELY_TOKEN='rtly_x'\n")
            env.chmod(0o600)
            self.assertEqual(routinely.credenciais(Path(d)), ("https://exemplo.com", "rtly_x"))
            os.environ["ROUTINELY_TOKEN"] = "rtly_do_ambiente"
            self.assertEqual(routinely.credenciais(Path(d))[1], "rtly_do_ambiente")

    def test_so_https(self):
        for api in ("http://exemplo.com", "ftp://x", "exemplo.com"):
            with self.assertRaises(ValueError, msg=api):
                routinely.ClienteRoutinely(api, TOKEN)
        routinely.ClienteRoutinely("http://127.0.0.1:9", TOKEN)  # local, só para testes


class TestResumo(unittest.TestCase):
    def test_linha_do_tempo(self):
        aulas = [Aula("Ciência de Dados", 1, time(14), time(16)),  # já está no Routinely
                 Aula("Cibersegurança", 1, time(16), time(18)),
                 Aula("Outro dia", 2, time(8), time(10))]
        itens = routinely.linha_do_tempo(DADOS, aulas, DIA)
        self.assertEqual(itens, [(540, 660, "Grafolão"), (840, 960, "Ciência de Dados"),
                                 (960, 1080, "Cibersegurança"), (1380, 1440, "Leitura")])
        self.assertEqual(routinely.linha_do_tempo(DADOS, aulas, DIA, a_partir_de=15 * 60)[0][2],
                         "Ciência de Dados")

    def test_frase(self):
        t = routinely.resumo(DADOS, None, DIA)
        self.assertEqual(t, "Hoje o senhor tem Grafolão das nove horas às onze horas, Ciência de Dados "
                            "das catorze horas às dezesseis horas e Leitura das vinte e três horas à "
                            "meia-noite. Prazo hoje: Entregar relatório.")
        self.assertIn("não consegui", routinely.resumo(None, None, DIA).lower())
        vazio = {"blocks": [], "commitments": [], "tasksDue": []}
        self.assertEqual(routinely.resumo(vazio, None, DIA, "Amanhã"),
                         "Amanhã o senhor não tem nada marcado.")

    def test_limite_de_itens(self):
        muitos = {"blocks": [{"start": f"{h:02d}:00", "end": f"{h:02d}:30", "title": f"T{h}"}
                             for h in range(8, 18)], "commitments": [], "tasksDue": []}
        self.assertTrue(routinely.resumo(muitos, None, DIA).endswith("e mais quatro compromissos."))

    def test_estado_so_guarda_a_data(self):
        with tempfile.TemporaryDirectory() as d:
            arq = Path(d) / "x" / "ultimo_resumo"
            self.assertFalse(routinely.ja_resumiu(DIA, arq))
            routinely.marcar_resumo(DIA, arq)
            self.assertTrue(routinely.ja_resumiu(DIA, arq))
            self.assertEqual(arq.read_text(), "2026-11-24\n")


class _Falso:
    def __init__(self, dados):
        self.dados, self.pedidos = dados, []

    def obter(self, dia, espera_s=8.0):
        self.pedidos.append(dia)
        return self.dados


class TestNaSessao(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.tmp = tempfile.TemporaryDirectory()
        self.estado = mock.patch.object(routinely, "arquivo_estado",
                                        lambda: Path(self.tmp.name) / "ultimo_resumo")
        self.estado.start()
        # Sem o agenda.toml real (as aulas dele entravam no resumo e mudavam a frase).
        self.sem_toml = mock.patch.object(claps.agenda, "carregar_agenda", lambda _c: None)
        self.sem_toml.start()
        self.cfg = copy.deepcopy(CFG)

    def tearDown(self):
        self.sem_toml.stop()
        self.estado.stop()
        self.tmp.cleanup()
        cliente_llm._ROUTINELY = None

    def test_resumo_so_na_primeira_sessao_do_dia(self):
        dados = {"blocks": [{"start": "23:58", "end": "23:59", "title": "Fim do dia"}],
                 "commitments": [], "tasksDue": []}
        cliente_llm._ROUTINELY = _Falso(dados)
        saida1, _, _ = rodar_sessao(self.cfg, ["tchau"])
        saida2, _, _ = rodar_sessao(self.cfg, ["tchau"])
        self.assertIn("turno: resumo do dia", saida1)
        self.assertIn("Jarvis: Hoje o senhor tem Fim do dia", saida1)
        self.assertNotIn("resumo do dia", saida2)

    def test_sem_resposta_tenta_na_proxima(self):
        cliente_llm._ROUTINELY = _Falso(None)
        saida, _, _ = rodar_sessao(self.cfg, ["tchau"])
        self.assertIn("resumo do dia adiado", saida)
        self.assertFalse(routinely.ja_resumiu(date.today()))

    def test_pergunta_de_amanha_usa_o_routinely(self):
        cliente_llm._ROUTINELY = _Falso({"blocks": [], "commitments": [
            {"start": "14:00", "end": "16:00", "title": "Ciência de Dados"}], "tasksDue": []})
        self.cfg["routinely"]["resumo_primeira_sessao"] = False
        saida, _, ao_llm = rodar_sessao(self.cfg, ["quais as aulas de amanhã"])
        self.assertIn("Jarvis: Amanhã o senhor tem Ciência de Dados das catorze horas", saida)
        self.assertEqual(ao_llm, [])
        self.assertEqual(len(cliente_llm._ROUTINELY.pedidos), 1)

    def test_sem_routinely_continua_o_agenda_toml(self):
        self.cfg["routinely"]["resumo_primeira_sessao"] = False
        saida, _, _ = rodar_sessao(self.cfg, ["quais as aulas de amanhã"])
        self.assertIn("turno: agenda", saida)
        self.assertNotIn("resumo do dia", saida)


if __name__ == "__main__":
    unittest.main()
