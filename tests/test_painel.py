"""Testes do painel do celular (painel.py e as rotas /painel da tela), sem rede externa."""

import json
import socket
import sys
import unittest
import urllib.error
import urllib.request
from datetime import datetime, time, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

PASTA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.integracoes import painel  # noqa: E402
from jarvis_claps.integracoes import tempo  # noqa: E402
from jarvis_claps.acoes.agenda import Aula  # noqa: E402
from jarvis_claps.acoes.lembretes import Lembrete  # noqa: E402
from jarvis_claps.integracoes.tela import Tela  # noqa: E402

FUSO = ZoneInfo("America/Manaus")
AGORA = datetime(2026, 12, 15, 9, 30, tzinfo=FUSO)  # terça
OPEN_METEO = {"current": {"temperature_2m": 30.6, "weather_code": 3},
              "daily": {"temperature_2m_max": [33.2], "temperature_2m_min": [24.0],
                        "precipitation_probability_max": [60]}}
ROTINA = {"commitments": [{"start": "08:00", "end": "09:00", "title": "já passou"},
                          {"start": "14:00", "end": "15:00", "title": "Reunião"}],
          "blocks": [{"start": "10:00", "end": "11:00", "title": "Estudar", "done": False}]}


def cfg(**painel_cfg):
    return {"tempo": {"ativo": True}, "servidor": {"fuso": "America/Manaus"},
            "painel": painel_cfg}


class Repo:
    def __init__(self, itens):
        self.itens = itens

    def listar_pendentes(self):
        return list(self.itens)


class Cliente:
    def em_cache(self, dia, max_idade_s=None):
        return ROTINA


def lemb(i, **delta):
    return Lembrete(i, (AGORA + timedelta(**delta)).timestamp(), f"texto {i}")


class TestDados(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(tempo, "consultar", return_value=OPEN_METEO)
        p.start()
        self.addCleanup(p.stop)

    def test_tudo_com_textos(self):
        repo = Repo([lemb(1, hours=-1), lemb(2, hours=5), lemb(3, days=1), lemb(4, days=3)])
        aulas = [Aula(nome="Cálculo", dia=1, inicio=time(16, 0), fim=time(18, 0))]
        d = painel.dados(cfg(mostrar_textos=True), AGORA, repo_lembretes=repo,
                         cliente_routinely=Cliente(), aulas=aulas)
        self.assertEqual((d["hora"], d["data"]), ("09:30", "terça, 15 de dezembro"))
        self.assertEqual(d["tempo"], {"agora": 31, "descricao": tempo.WMO[3], "maxima": 33,
                                      "minima": 24, "chuva": 60})
        self.assertEqual([a["titulo"] for a in d["agenda"]], ["Estudar", "Reunião", "Cálculo"])
        self.assertEqual(d["agenda"][0], {"inicio": "10:00", "fim": "11:00", "titulo": "Estudar"})
        self.assertEqual(d["lembretes"], [
            {"hora": "14:30", "amanha": False, "texto": "texto 2"},
            {"hora": "09:30", "amanha": True, "texto": "texto 3"}])

    def test_sem_textos_por_padrao(self):
        d = painel.dados(cfg(), AGORA, repo_lembretes=Repo([lemb(1, hours=1)]),
                         cliente_routinely=Cliente())
        self.assertFalse(d["textos"])
        self.assertTrue(all(a["titulo"] is None for a in d["agenda"]))
        self.assertIsNone(d["lembretes"][0]["texto"])
        self.assertNotIn("Reunião", json.dumps(d, ensure_ascii=False))

    def test_fontes_fora_do_ar_viram_null(self):
        quebrado = mock.Mock()
        quebrado.listar_pendentes.side_effect = OSError("disco")
        with mock.patch.object(tempo, "consultar", side_effect=tempo.ErroTempo("x")):
            d = painel.dados(cfg(), AGORA, repo_lembretes=quebrado)
        self.assertIsNone(d["tempo"])
        self.assertEqual(d["agenda"], [])
        self.assertIsNone(d["lembretes"])

    def test_tempo_desligado_e_max_itens(self):
        repo = Repo([lemb(i, minutes=10 * i) for i in range(1, 9)])
        c = cfg(max_itens=3)
        c["tempo"]["ativo"] = False
        d = painel.dados(c, AGORA, repo_lembretes=repo)
        self.assertIsNone(d["tempo"])
        self.assertEqual(len(d["lembretes"]), 3)


def porta_livre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestRotas(unittest.TestCase):
    def setUp(self):
        self.tela = Tela(porta_livre(), PASTA)
        self.tela.iniciar()
        self.addCleanup(self.tela.parar)
        self.base = self.tela.url

    def get(self, caminho, host=None):
        req = urllib.request.Request(self.base + caminho)
        if host:
            req.add_header("Host", host)
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status, r.headers, r.read()

    def test_painel_html_com_csp(self):
        status, headers, corpo = self.get("painel")
        self.assertEqual(status, 200)
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertIn(b"/painel.json", corpo)

    def test_json_sem_fornecedor_e_404(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("painel.json")
        self.assertEqual(e.exception.code, 404)

    def test_json_com_fornecedor(self):
        self.tela.definir_painel(lambda: {"hora": "09:30", "data": "terça"})
        status, headers, corpo = self.get("painel.json")
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("application/json"))
        self.assertEqual(json.loads(corpo)["hora"], "09:30")

    def test_fornecedor_com_erro_e_500(self):
        def falha():
            raise RuntimeError("segredo")
        self.tela.definir_painel(falha)
        with mock.patch("builtins.print"), self.assertRaises(urllib.error.HTTPError) as e:
            self.get("painel.json")
        self.assertEqual(e.exception.code, 500)
        self.assertNotIn(b"segredo", e.exception.read())

    def test_host_estranho_e_bloqueado(self):
        self.tela.definir_painel(lambda: {})
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("painel.json", host="evil.example:80")
        self.assertEqual(e.exception.code, 403)


if __name__ == "__main__":
    unittest.main()
