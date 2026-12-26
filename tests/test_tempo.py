"""Previsão do tempo via Open-Meteo (tempo.py), 100% offline nos testes (JSON de exemplo).

Rodar: .venv/bin/python -I -m unittest discover -s tests -p "test_tempo.py" -v
"""

import copy
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import warnings
from datetime import datetime
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps.acoes import acoes  # noqa: E402
from jarvis_claps.integracoes import tempo  # noqa: E402
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402

# Resposta de exemplo da API Open-Meteo (sem acesso à rede nos testes).
JSON_EXEMPLO = {
    "latitude": -3.125,
    "longitude": -60.0,
    "timezone": "America/Manaus",
    "current": {
        "time": "2026-11-26T14:00",
        "temperature_2m": 31.2,
        "weather_code": 3,
    },
    "daily": {
        "time": ["2026-11-26", "2026-11-27"],
        "weather_code": [3, 80],
        "temperature_2m_max": [33.4, 32.1],
        "temperature_2m_min": [24.2, 23.8],
        "precipitation_probability_max": [60, 80],
    },
}


JSON_AR_EXEMPLO = {
    "latitude": -3.125,
    "longitude": -60.0,
    "timezone": "America/Manaus",
    "current": {
        "time": "2026-11-26T18:00",
        "pm2_5": 82.4,
        "pm10": 95.1,
        "us_aqi": 165,
    },
}


JSON_GOOGLE_AR_EXEMPLO = {
    "dateTime": "2026-11-26T22:00:00Z",
    "regionCode": "br",
    "indexes": [
        {
            "code": "uaqi",
            "displayName": "Universal AQI",
            "aqi": 28,
            "category": "Qualidade do ar ruim",
            "dominantPollutant": "pm25",
        },
        {
            "code": "bra_saopaulo",
            "displayName": "Índice de Qualidade do Ar",
            "aqi": 175,
            "category": "Qualidade do ar muito ruim",
            "dominantPollutant": "pm25",
        },
    ],
    "pollutants": [
        {
            "code": "pm25",
            "displayName": "PM2.5",
            "concentration": {"value": 92.4, "units": "MICROGRAMS_PER_CUBIC_METER"},
        }
    ],
}


class _RespFalsa:
    def __init__(self, dados: dict | str):
        texto = json.dumps(dados) if isinstance(dados, dict) else dados
        self._buf = io.BytesIO(texto.encode("utf-8"))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestIntencaoTempo(unittest.TestCase):
    def test_intencoes_reconhecidas(self):
        casos = {
            "Como está o tempo?": "agora",
            "Jarvis, como é que está o tempo?": "agora",
            "como é que tá o tempo": "agora",
            "como é que tá a temperatura?": "agora",
            "Jarvis, como tá o tempo agora em Manaus?": "agora",
            "Qual a temperatura?": "agora",
            "Quantos graus está fazendo na rua?": "agora",
            "Tá calor hoje?": "hoje",
            "Vai chover hoje?": "hoje",
            "Vai chover?": "hoje",
            "Qual a previsão do tempo?": "hoje",
            "Qual a máxima de hoje?": "hoje",
            "Vai chover amanhã?": "amanha",
            "Como vai ficar o tempo amanhã?": "amanha",
            "Qual a temperatura amanhã em Manaus?": "amanha",
            "Como é que está a fumaça aqui?": "ar",
            "Qual a qualidade do ar?": "ar",
            "Como está a qualidade do ar em Manaus?": "ar",
            "Tem muita fumaça hoje?": "ar",
            "Como tá o ar lá fora?": "ar",
        }
        for frase, esperado in casos.items():
            self.assertEqual(tempo.intencao(frase), esperado, frase)

    def test_nao_confunde_com_hora_hardware_outra_cidade_ou_outro_dia(self):
        for frase in (
            "Que horas são?",
            "Qual a temperatura da placa de vídeo?",
            "Qual a temperatura da GPU?",
            "Qual a temperatura do processador?",
            "Quanto tempo falta para a aula?",
            "Não tenho tempo hoje",
            "Como está o tempo em São Paulo?",
            "Qual a qualidade do ar em São Paulo?",
            "Vai chover no Rio amanhã?",
            "Vai chover na sexta?",
            "Previsão do tempo para a semana",
            "Não anota que eu gosto de chuva",
            "O que eu tenho hoje?",
        ):
            self.assertIsNone(tempo.intencao(frase), frase)


class TestConsultaCacheEResposta(unittest.TestCase):
    def setUp(self):
        tempo.limpar_cache()
        self.cfg = copy.deepcopy(CFG)

    def tearDown(self):
        tempo.limpar_cache()

    def test_responder_agora_hoje_e_amanha(self):
        self.assertEqual(
            tempo.responder(JSON_EXEMPLO, "agora", cidade="Manaus"),
            "Agora faz 31 graus em Manaus, com céu nublado; hoje máxima de 33 e 60% de chance de chuva.",
        )
        self.assertEqual(
            tempo.responder(JSON_EXEMPLO, "hoje", cidade="Manaus"),
            "Hoje em Manaus, céu nublado, máxima de 33 e mínima de 24 graus, 60% de chance de chuva; agora faz 31 graus.",
        )
        self.assertEqual(
            tempo.responder(JSON_EXEMPLO, "amanha", cidade="Manaus"),
            "Amanhã em Manaus, pancadas de chuva, máxima de 32 e mínima de 24 graus, 80% de chance de chuva.",
        )

    def test_codigo_wmo_desconhecido_nao_quebra(self):
        dados = copy.deepcopy(JSON_EXEMPLO)
        dados["current"]["weather_code"] = 999
        dados["daily"]["weather_code"] = [999, 777]
        fala_agora = tempo.responder(dados, "agora", cidade="Manaus")
        self.assertEqual(
            fala_agora,
            "Agora faz 31 graus em Manaus; hoje máxima de 33 e 60% de chance de chuva.",
        )
        fala_amanha = tempo.responder(dados, "amanha", cidade="Manaus")
        self.assertEqual(
            fala_amanha,
            "Amanhã em Manaus, máxima de 32 e mínima de 24 graus, 80% de chance de chuva.",
        )

    def test_consultar_usa_so_coordenadas_e_faz_cache(self):
        urls = []
        relogio = [100.0]

        def abrir_falso(req, timeout=None):
            urls.append((req.full_url, timeout))
            return _RespFalsa(JSON_EXEMPLO)

        d1 = tempo.consultar(self.cfg, agora=lambda: relogio[0], abrir_url=abrir_falso)
        d2 = tempo.consultar(self.cfg, agora=lambda: relogio[0] + 60.0, abrir_url=abrir_falso)
        self.assertEqual(len(urls), 1)  # 2ª chamada veio do cache
        self.assertEqual(d1, d2)
        url, timeout = urls[0]
        self.assertTrue(url.startswith("https://api.open-meteo.com/v1/forecast?"))
        self.assertIn("latitude=-3.1190", url)
        self.assertIn("longitude=-60.0220", url)
        self.assertIn("timezone=America%2FManaus", url)
        self.assertEqual(timeout, 5.0)

        # Após 15 min (900 s), o cache expira e consulta de novo
        relogio[0] += 901.0
        tempo.consultar(self.cfg, agora=lambda: relogio[0], abrir_url=abrir_falso)
        self.assertEqual(len(urls), 2)

    def test_timeout_e_erro_retornam_mensagem_amigavel(self):
        def timeout_falso(_req, timeout=None):
            raise TimeoutError("timed out")

        with self.assertRaises(tempo.ErroTempo):
            tempo.consultar(self.cfg, abrir_url=timeout_falso)

        with mock.patch.object(tempo, "consultar", side_effect=tempo.ErroTempo("falha rede")):
            self.assertEqual(tempo.atender(self.cfg, "agora"), tempo.ERRO_FALADO)

        def url_error(_req, timeout=None):
            raise urllib.error.URLError("sem rede")

        with self.assertRaises(tempo.ErroTempo):
            tempo.consultar(self.cfg, abrir_url=url_error)

    def test_qualidade_do_ar_resposta_cache_e_erro(self):
        self.assertEqual(
            tempo.responder_ar(JSON_AR_EXEMPLO, cidade="Manaus"),
            "A qualidade do ar em Manaus está ruim, índice 165, com PM 2,5 em 82 microgramas por metro cúbico.",
        )
        for aqi, rotulo in ((30, "boa"), (75, "moderada"), (120, "ruim para grupos sensíveis"),
                            (180, "ruim"), (250, "muito ruim"), (350, "perigosa")):
            fala = tempo.responder_ar({"current": {"us_aqi": aqi, "pm2_5": 10.0}}, cidade="Manaus")
            self.assertIn(f"está {rotulo}, índice {aqi}", fala)

        urls = []
        relogio = [10.0]

        def abrir_falso(req, timeout=None):
            urls.append((req.full_url, timeout))
            return _RespFalsa(JSON_AR_EXEMPLO)

        d1 = tempo.consultar_ar(self.cfg, agora=lambda: relogio[0], abrir_url=abrir_falso)
        d2 = tempo.consultar_ar(self.cfg, agora=lambda: relogio[0] + 30.0, abrir_url=abrir_falso)
        self.assertEqual(len(urls), 1)
        self.assertEqual(d1, d2)
        self.assertTrue(urls[0][0].startswith("https://air-quality-api.open-meteo.com/v1/air-quality?"))
        self.assertIn("latitude=-3.1190", urls[0][0])
        self.assertIn("current=pm2_5%2Cpm10%2Cus_aqi", urls[0][0])

        with (mock.patch.object(tempo, "chave_google_ar", return_value=""),
              mock.patch.object(tempo, "consultar_ar", side_effect=tempo.ErroTempo("timeout"))):
            self.assertEqual(tempo.atender(self.cfg, "ar"), tempo.ERRO_AR)

    def test_google_ar_header_resposta_cota_mensal_virada_mes_e_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            cfg = copy.deepcopy(self.cfg)
            cfg["tempo"]["cache_min"] = 0  # força checar cota a cada chamada
            cfg["tempo"]["google_max_por_mes"] = 2

            reqs = []
            mes = [datetime(2026, 11, 26, 18, 0)]

            def abrir_google(req, timeout=None):
                reqs.append(req)
                return _RespFalsa(JSON_GOOGLE_AR_EXEMPLO)

            # 1ª e 2ª chamadas dentro da cota mensal
            d1 = tempo.consultar_ar_google(cfg, "chave-secreta", pasta=pasta,
                                           agora_dt=lambda: mes[0], abrir_url=abrir_google)
            tempo.consultar_ar_google(cfg, "chave-secreta", pasta=pasta,
                                      agora_dt=lambda: mes[0], abrir_url=abrir_google)
            self.assertEqual(len(reqs), 2)
            # Chave vai no header X-Goog-Api-Key, nunca na URL
            self.assertEqual(reqs[0].get_header("X-goog-api-key"), "chave-secreta")
            self.assertNotIn("chave-secreta", reqs[0].full_url)
            self.assertEqual(reqs[0].get_method(), "POST")
            # Prefere índice local (175) e converte UTC 22:00 -> 18h Manaus
            self.assertEqual(
                tempo.responder_ar_google(d1, cidade="Manaus", fuso="America/Manaus"),
                "Em Manaus: Qualidade do ar muito ruim, índice 175, com PM 2,5 em 92 microgramas por metro cúbico, atualizado às 18h.",
            )
            # Quando só há Universal AQI (100=melhor), deixa explícito "de 100"
            so_uaqi = copy.deepcopy(JSON_GOOGLE_AR_EXEMPLO)
            so_uaqi["indexes"] = [so_uaqi["indexes"][0]]
            self.assertIn("índice universal 28 de 100",
                          tempo.responder_ar_google(so_uaqi, cidade="Manaus", fuso="America/Manaus"))

            # 3ª chamada no mesmo mês é bloqueada SEM disparar HTTP
            with self.assertRaisesRegex(tempo.ErroTempo, "cota"):
                tempo.consultar_ar_google(cfg, "chave-secreta", pasta=pasta,
                                          agora_dt=lambda: mes[0], abrir_url=abrir_google)
            self.assertEqual(len(reqs), 2)

            # Ao atingir a cota, atender("ar") cai automaticamente na Open-Meteo
            with (mock.patch.object(tempo, "chave_google_ar", return_value="chave-secreta"),
                  mock.patch.object(tempo, "consultar_ar", return_value=JSON_AR_EXEMPLO)):
                fala_fallback = tempo.atender(cfg, "ar", pasta=pasta)
            self.assertIn("índice 165", fala_fallback)

            # Virando o mês (2026-12), a cota zera e volta a consultar o Google
            mes[0] = datetime(2026, 12, 1, 9, 0)
            tempo.consultar_ar_google(cfg, "chave-secreta", pasta=pasta,
                                      agora_dt=lambda: mes[0], abrir_url=abrir_google)
            self.assertEqual(len(reqs), 3)

            # Erro de rede nunca vaza a chave na exceção
            def falha(_req, timeout=None):
                raise urllib.error.URLError("falha com chave-secreta")

            with self.assertRaises(tempo.ErroTempo) as ctx:
                tempo.consultar_ar_google(cfg, "chave-secreta", pasta=pasta,
                                          agora_dt=lambda: mes[0], abrir_url=falha)
            self.assertNotIn("chave-secreta", str(ctx.exception))


class TestTempoCompostoESessao(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        tempo.limpar_cache()
        self.cfg = copy.deepcopy(CFG)

    def tearDown(self):
        tempo.limpar_cache()

    def test_dividir_pedidos_com_tempo(self):
        self.assertEqual(
            acoes.dividir_pedidos("que horas são e vai chover hoje?"),
            ["que horas são", "vai chover hoje?"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("abre o terminal e como está o tempo"),
            ["abre o terminal", "como está o tempo"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("abre o terminal e qual a temperatura"),
            ["abre o terminal", "qual a temperatura"],
        )

    def test_tempo_na_sessao_sem_llm_e_entra_na_memoria(self):
        fala_tempo = "Agora faz 31 graus em Manaus, com céu nublado; hoje máxima de 33 e 60% de chance de chuva."
        with mock.patch.object(tempo, "atender", return_value=fala_tempo) as m_atender:
            saida, _, ao_llm = rodar_sessao(
                self.cfg, ["como está o tempo?", "que horas são?", "então levo guarda-chuva?", "tchau"]
            )
        self.assertEqual(m_atender.call_count, 1)
        self.assertEqual(m_atender.call_args.args[1], "agora")
        # "que horas são?" continua sendo hora; só a pergunta de acompanhamento vai ao LLM
        self.assertEqual(ao_llm, ["então levo guarda-chuva?"])
        categorias = [l.strip() for l in saida.splitlines() if l.strip().startswith("turno:")]
        self.assertEqual(categorias, ["turno: tempo", "turno: hora", "turno: LLM", "turno: encerra"])
        self.assertIn(f"Jarvis: {fala_tempo}", saida)

    def test_tempo_desligado_vai_para_llm(self):
        self.cfg["tempo"]["ativo"] = False
        _, _, ao_llm = rodar_sessao(self.cfg, ["como está o tempo?", "tchau"])
        self.assertEqual(ao_llm, ["como está o tempo?"])

    def test_qualidade_do_ar_na_sessao_sem_llm(self):
        fala_ar = "A qualidade do ar em Manaus está ruim, índice 165, com PM 2,5 em 82 microgramas por metro cúbico."
        with mock.patch.object(tempo, "atender", return_value=fala_ar) as m_atender:
            saida, _, ao_llm = rodar_sessao(
                self.cfg, ["como é que está a fumaça aqui?", "tchau"]
            )
        self.assertEqual(m_atender.call_count, 1)
        self.assertEqual(m_atender.call_args.args[1], "ar")
        self.assertEqual(ao_llm, [])
        self.assertIn("turno: tempo", saida)
        self.assertIn(f"Jarvis: {fala_ar}", saida)


if __name__ == "__main__":
    unittest.main()
