"""Gemini na frente do LLM local: HTTP falso nos dois lados, nada sai da máquina."""

import io
import json
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import date, datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(PASTA / "tests"))

from jarvis_claps import cli as claps  # noqa: E402
from jarvis_claps.llm import cliente_llm  # noqa: E402
from microfone_falso import trocar  # noqa: E402
from jarvis_claps.llm import llm_nuvem  # noqa: E402

CFG_N = {"modelo": "gemini-3.5-flash-lite", "reasoning_effort": "minimal", "timeout_s": 4,
         "pausa_falha_s": 60, "pausa_cota_s": 600}
CFG = {"servidor": {"porta": 8000, "modelo": "qwen3.5:4b", "max_tokens": 160,
                    "timeout_chat_s": 30, "system_prompt": "Seja breve.", "fuso": ""}}
TOOLS = [{"type": "function", "function": {"name": "volume", "parameters": {}}}]


class Resposta(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def resposta(msg):
    return Resposta(json.dumps({"choices": [{"message": msg}]}).encode())


def erro_http(codigo):
    return urllib.error.HTTPError(llm_nuvem.URL, codigo, "x", {}, io.BytesIO(b"{}"))


def erro_http_corpo(codigo, corpo: bytes):
    return urllib.error.HTTPError(llm_nuvem.URL, codigo, "x", {}, io.BytesIO(corpo))


class Relogio:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def gemini(abrir, relogio=None):
    return llm_nuvem.Gemini(CFG_N, "chave-falsa", abrir=abrir, relogio=relogio or Relogio())


class TestGemini(unittest.TestCase):
    def test_pedido(self):
        pedidos = []

        def abrir(req, timeout):
            pedidos.append((req, timeout))
            return resposta({"content": "oi"})

        msg = gemini(abrir).pedir({"model": "qwen3.5:4b", "messages": [{"role": "user", "content": "a"}],
                                   "max_tokens": 160, "stream": False, "tools": TOOLS})
        self.assertEqual(msg, {"content": "oi"})
        req, timeout = pedidos[0]
        self.assertEqual(req.full_url, llm_nuvem.URL)
        self.assertEqual(req.get_header("Authorization"), "Bearer chave-falsa")
        corpo = json.loads(req.data)
        self.assertEqual(corpo["model"], "gemini-3.5-flash-lite")  # não manda o nome do qwen
        self.assertEqual(corpo["reasoning_effort"], "minimal")
        self.assertEqual(corpo["tools"], TOOLS)
        self.assertEqual(corpo["max_tokens"], 160)
        self.assertEqual(timeout, 4.0)

    def test_pausas(self):
        for erro, pausa in ((erro_http(503), 60), (erro_http(429), 600),
                            (urllib.error.URLError("sem rede"), 60), (TimeoutError(), 60)):
            rel = Relogio()
            g = gemini(mock.Mock(side_effect=erro), rel)
            with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
                g.pedir({"messages": []})
            self.assertFalse(g.disponivel())
            rel.t += pausa - 1
            self.assertFalse(g.disponivel())
            rel.t += 2
            self.assertTrue(g.disponivel(), erro)

    def test_erro_de_config_desliga(self):
        for codigo in (400, 401, 403, 404):
            g = gemini(mock.Mock(side_effect=erro_http(codigo)))
            with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
                g.pedir({"messages": []})
            self.assertTrue(g.desligado)

    def test_json_sem_choices_pausa(self):
        g = gemini(lambda req, timeout: Resposta(b'{"x": 1}'))
        with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
            g.pedir({"messages": []})
        self.assertFalse(g.disponivel())

    def test_cliente(self):
        with mock.patch.object(llm_nuvem, "chave", return_value="k"):
            self.assertIsNone(llm_nuvem.cliente({"llm_nuvem": {"ativo": False}}, PASTA))
            self.assertIsInstance(llm_nuvem.cliente({"llm_nuvem": {"ativo": True}}, PASTA),
                                  llm_nuvem.Gemini)
        with mock.patch.object(llm_nuvem, "chave", return_value=""), mock.patch("builtins.print"):
            self.assertIsNone(llm_nuvem.cliente({"llm_nuvem": {"ativo": True}}, PASTA))

    def test_pausa_429(self):
        agora = datetime(2026, 11, 24, 23, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
        self.assertEqual(
            llm_nuvem.pausa_429(
                '... "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier" ...',
                600, agora=agora,
            ),
            (3660.0, "cota diária esgotada (429)"),
        )
        self.assertEqual(
            llm_nuvem.pausa_429('{"retryDelay": "37s"}', 600),
            (38.0, "limite por minuto (429)"),
        )
        self.assertEqual(
            llm_nuvem.pausa_429('{"retryDelay": "900s"}', 600),
            (600, "limite por minuto (429)"),
        )
        self.assertEqual(
            llm_nuvem.pausa_429("", 600),
            (600, "limite de uso (429)"),
        )

    def test_429_com_retry_delay_pausa_tempo_certo(self):
        rel = Relogio()
        err = erro_http_corpo(429, b'{"error": {"details": [{"retryDelay": "37s"}]}}')
        g = gemini(mock.Mock(side_effect=err), rel)
        with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
            g.pedir({"messages": []})
        self.assertFalse(g.disponivel())
        rel.t += 37
        self.assertFalse(g.disponivel())
        rel.t += 2
        self.assertTrue(g.disponivel())

    def test_pausa_diaria_usa_wall_clock_e_recupera_apos_salto(self):
        self.assertIs(llm_nuvem.Gemini(CFG_N, "k")._relogio, time.time)
        rel = Relogio()
        err = erro_http_corpo(
            429, b'{"error": {"details": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel"}]}}'
        )
        meio_dia = datetime(2026, 11, 24, 12, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
        pausa_real = llm_nuvem.segundos_ate_reset(meio_dia)  # 12h + 1 min = 43260 s
        g = gemini(mock.Mock(side_effect=err), rel)
        with mock.patch("builtins.print"), \
                mock.patch.object(llm_nuvem, "segundos_ate_reset", return_value=pausa_real), \
                self.assertRaises(llm_nuvem.SemNuvem):
            g.pedir({"messages": []})
        self.assertFalse(g.disponivel())
        rel.t += 13 * 3600  # salto de 13 h (ex.: notebook suspenso)
        self.assertTrue(g.disponivel())


class TestRetentar(unittest.TestCase):
    """pode_retentar: com o local fora, volta à nuvem só em pausa passageira e sem estourar cota."""

    def test_pausa_por_falha_permite_uma_vez_a_cada_intervalo(self):
        rel = Relogio()
        g = gemini(mock.Mock(side_effect=TimeoutError()), rel)
        with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
            g.pedir({"messages": []})
        self.assertFalse(g.disponivel())
        self.assertTrue(g.pode_retentar())
        self.assertFalse(g.pode_retentar())  # logo em seguida: não martela a API
        rel.t += 10
        self.assertTrue(g.pode_retentar())

    def test_429_402_e_chave_invalida_nao_retentam(self):
        for erro in (erro_http(429), erro_http(402), erro_http(401)):
            g = gemini(mock.Mock(side_effect=erro))
            with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
                g.pedir({"messages": []})
            self.assertFalse(g.pode_retentar(), erro.code)

    def test_sem_cota_nao_retenta(self):
        g = gemini(mock.Mock())
        with mock.patch.object(g.cota, "tem_cota", return_value=False):
            self.assertFalse(g.pode_retentar())


class TestResetHorarioDeVerao(unittest.TestCase):
    """O reset é à meia-noite do Pacífico; em dia de virada o dia tem 23 h ou 25 h reais."""

    def test_dia_normal(self):
        agora = datetime(2026, 6, 10, 12, 0, tzinfo=llm_nuvem.FUSO_COTA)
        self.assertEqual(llm_nuvem.segundos_ate_reset(agora), 12 * 3600 + 60)

    def test_dia_de_inicio_do_horario_de_verao_tem_23h(self):
        # 2026-03-08: 02:00 vira 03:00; de 00:30 à meia-noite são 22h30 reais
        agora = datetime(2026, 3, 8, 0, 30, tzinfo=llm_nuvem.FUSO_COTA)
        self.assertEqual(llm_nuvem.segundos_ate_reset(agora), 22.5 * 3600 + 60)

    def test_dia_de_fim_do_horario_de_verao_tem_25h(self):
        # 2026-11-01: 02:00 volta a 01:00; de 00:30 à meia-noite são 24h30 reais
        agora = datetime(2026, 11, 1, 0, 30, tzinfo=llm_nuvem.FUSO_COTA)
        self.assertEqual(llm_nuvem.segundos_ate_reset(agora), 24.5 * 3600 + 60)

    def test_segunda_01h30_do_dia_de_25h(self):
        agora = datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=llm_nuvem.FUSO_COTA)
        self.assertEqual(llm_nuvem.segundos_ate_reset(agora), 22.5 * 3600 + 60)

    def test_meia_noite_exata_no_dia_de_23h(self):
        agora = datetime(2026, 3, 8, 0, 0, tzinfo=llm_nuvem.FUSO_COTA)
        self.assertEqual(llm_nuvem.segundos_ate_reset(agora), 23 * 3600 + 60)

    def test_instante_em_outro_fuso(self):
        # 2026-03-08 08:30 UTC = 00:30 PST no Pacífico
        agora = datetime(2026, 3, 8, 8, 30, tzinfo=ZoneInfo("UTC"))
        self.assertEqual(llm_nuvem.segundos_ate_reset(agora), 22.5 * 3600 + 60)


class TestCotaCompartilhada(unittest.TestCase):
    """Serviço e eval usam o mesmo cota_nuvem.json: cada um vê o que o outro gastou."""

    def test_tem_cota_rele_o_arquivo_de_outro_processo(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "cota_nuvem.json"
            dia = lambda: date(2026, 12, 2)  # noqa: E731
            servico = llm_nuvem.ControladorCota(max_por_minuto=0, max_por_dia=2,
                                                arquivo=arq, hoje=dia)
            evalp = llm_nuvem.ControladorCota(max_por_minuto=0, max_por_dia=2,
                                              arquivo=arq, hoje=dia)
            self.assertTrue(servico.tem_cota())
            evalp.registrar()
            evalp.registrar()  # o outro processo esgotou a cota do dia
            self.assertFalse(servico.tem_cota())
            self.assertEqual(servico.resumo()["usados_dia"], 2)

    def test_virada_de_dia_nao_apaga_o_gasto_do_outro_processo(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "cota_nuvem.json"
            dia = [date(2026, 12, 1)]
            servico = llm_nuvem.ControladorCota(max_por_minuto=0, max_por_dia=2,
                                                arquivo=arq, hoje=lambda: dia[0])
            dia[0] = date(2026, 12, 2)  # virou o dia; o eval já gastou a cota do dia novo
            evalp = llm_nuvem.ControladorCota(max_por_minuto=0, max_por_dia=2,
                                              arquivo=arq, hoje=lambda: dia[0])
            evalp.registrar()
            evalp.registrar()
            self.assertFalse(servico.tem_cota())
            self.assertEqual(json.loads(arq.read_text(encoding="utf-8"))["usados"], 2)

    def test_json_que_nao_e_objeto_nao_derruba(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "cota_nuvem.json"
            c = llm_nuvem.ControladorCota(max_por_minuto=0, max_por_dia=2, arquivo=arq,
                                          hoje=lambda: date(2026, 12, 2))
            arq.write_text("[]", encoding="utf-8")
            self.assertTrue(c.tem_cota())

    def test_arquivo_de_outro_dia_nao_conta(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "cota_nuvem.json"
            arq.write_text(json.dumps({"dia": "2026-12-01", "usados": 9}), encoding="utf-8")
            c = llm_nuvem.ControladorCota(max_por_minuto=0, max_por_dia=2, arquivo=arq,
                                          hoje=lambda: date(2026, 12, 2))
            self.assertTrue(c.tem_cota())


class TestConversar(unittest.TestCase):
    """claps.conversar: nuvem primeiro, local (OpenJarvis falso) quando ela falha."""

    def rodar(self, nuvem, **kw):
        locais = []

        def requisitar(req, timeout):
            locais.append(json.loads(req.data))
            return {"choices": [{"message": {"content": "local", "tool_calls": []}}]}

        with trocar("_NUVEM", nuvem), \
                trocar("_requisitar", requisitar), mock.patch("builtins.print"):
            return claps.conversar(CFG, "oi", **kw), locais

    def test_sem_nuvem_vai_ao_local(self):
        r, locais = self.rodar(None)
        self.assertEqual(r, "local")
        self.assertEqual(locais[0]["model"], "qwen3.5:4b")

    def test_nuvem_responde_texto_e_ferramenta(self):
        g = gemini(lambda req, timeout: resposta({"content": "nuvem"}))
        r, locais = self.rodar(g)
        self.assertEqual((r, locais), ("nuvem", []))
        self.assertEqual(claps._ULTIMO_LLM, "nuvem")
        chamada = {"id": "1", "type": "function",
                   "function": {"name": "volume", "arguments": '{"acao": "mudo"}'}}
        g = gemini(lambda req, timeout: resposta({"content": None, "tool_calls": [chamada]}))
        r, _ = self.rodar(g, ferramentas=TOOLS)
        self.assertEqual(r, {"content": "", "tool_calls": [chamada]})

    def test_falha_da_nuvem_cai_no_local_e_nao_insiste(self):
        abrir = mock.Mock(side_effect=erro_http(503))
        g = gemini(abrir)
        r, locais = self.rodar(g, ferramentas=TOOLS)
        self.assertEqual(r, {"content": "local", "tool_calls": []})
        self.assertEqual(locais[0]["tools"], TOOLS)  # o mesmo pedido, com as ferramentas
        self.assertEqual(claps._ULTIMO_LLM, "local")
        self.rodar(g)
        self.assertEqual(abrir.call_count, 1)  # na pausa, nem tenta a nuvem

    def rodar_local_fora(self, nuvem, **kw):
        def requisitar(req, timeout):
            raise RuntimeError("HTTP 500 em http://127.0.0.1:8000/v1/chat/completions")

        with trocar("_NUVEM", nuvem), \
                trocar("_requisitar", requisitar), mock.patch("builtins.print"):
            return claps.conversar(CFG, "oi", **kw)

    def test_local_fora_retenta_a_nuvem_em_pausa_passageira(self):
        rel = Relogio()
        respostas = [TimeoutError(), resposta({"content": "nuvem de novo"})]
        abrir = mock.Mock(side_effect=respostas)
        g = gemini(abrir, rel)
        self.assertEqual(self.rodar_local_fora(g), "nuvem de novo")
        self.assertEqual(abrir.call_count, 2)  # timeout, local 500, nova tentativa
        self.assertEqual(claps._ULTIMO_LLM, "nuvem")

    def test_nenhum_llm_levanta_sem_llm(self):
        abrir = mock.Mock(side_effect=erro_http(429))
        g = gemini(abrir)
        with self.assertRaises(cliente_llm.SemLLM) as ctx:
            self.rodar_local_fora(g)
        self.assertIsInstance(ctx.exception, RuntimeError)  # o modo_escuta ainda pega
        self.assertEqual(abrir.call_count, 1)  # 429: não insiste
        with self.assertRaises(cliente_llm.SemLLM):
            self.rodar_local_fora(None)
        with self.assertRaises(cliente_llm.SemLLM):  # pré-carga do local nunca vai à nuvem
            self.rodar_local_fora(gemini(mock.Mock()), so_local=True)

    def test_so_local_pula_a_nuvem(self):
        abrir = mock.Mock()
        r, _ = self.rodar(gemini(abrir), so_local=True)
        self.assertEqual(r, "local")
        abrir.assert_not_called()

    def test_cota_diaria_por_minuto_e_402(self):
        rel = Relogio()
        dia = [date(2026, 11, 24)]
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "cota.json"
            cfg_c = {**CFG_N, "max_por_minuto": 2, "max_por_dia": 3}
            g = llm_nuvem.Gemini(cfg_c, "k", abrir=lambda req, timeout: resposta({"content": "ok"}),
                                 relogio=rel, arquivo_cota=arq, hoje=lambda: dia[0])
            g.pedir({"messages": []})
            g.pedir({"messages": []})
            self.assertFalse(g.disponivel())  # bateu 2/min
            rel.t += 61
            self.assertTrue(g.disponivel())
            g.pedir({"messages": []})
            self.assertFalse(g.disponivel())  # bateu 3/dia

            # Novo cliente lê a cota persistida no disco
            g2 = llm_nuvem.Gemini(cfg_c, "k", abrir=lambda req, timeout: resposta({"content": "ok"}),
                                  relogio=rel, arquivo_cota=arq, hoje=lambda: dia[0])
            self.assertEqual(g2.cota.resumo()["usados_dia"], 3)
            self.assertFalse(g2.disponivel())

            # Virou o dia: zera automaticamente
            dia[0] = date(2026, 11, 25)
            self.assertTrue(g2.disponivel())

        # HTTP 402 pausa por pausa_saldo_s
        g402 = llm_nuvem.Gemini({**CFG_N, "pausa_saldo_s": 3600}, "k",
                                abrir=mock.Mock(side_effect=erro_http(402)), relogio=rel)
        with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
            g402.pedir({"messages": []})
        self.assertFalse(g402.disponivel())
        rel.t += 3599
        self.assertFalse(g402.disponivel())
        rel.t += 2
        self.assertTrue(g402.disponivel())

    def test_estrategia_economico(self):
        abrir = mock.Mock(side_effect=lambda req, timeout: resposta({"content": "nuvem"}))
        g = llm_nuvem.Gemini({**CFG_N, "estrategia": "economico"}, "k", abrir=abrir, relogio=Relogio())
        # Turno curto simples -> fica no local (economiza cota)
        r_curto, _ = self.rodar(g)
        self.assertEqual(r_curto, "local")
        abrir.assert_not_called()

        # Motivo explícito "rag" -> vai para a nuvem
        r_rag, _ = self.rodar(g, mensagens=[{"role": "user", "content": "como funciona?"}],
                              motivos=frozenset({"rag"}))
        self.assertEqual(r_rag, "nuvem")
        self.assertEqual(abrir.call_count, 1)

        # Motivo explícito "agenda" -> vai para a nuvem
        r_ag, _ = self.rodar(g, mensagens=[{"role": "user", "content": "qual o outro?"}],
                             motivos=frozenset({"agenda"}))
        self.assertEqual(r_ag, "nuvem")
        self.assertEqual(abrir.call_count, 2)

        # String mágica no system SEM motivo explícito -> fica no local
        msgs_magica = [
            {"role": "system", "content": "Base.\nTrechos encontrados nas notas e projetos"},
            {"role": "user", "content": "como funciona?"},
        ]
        r_sem_motivo, _ = self.rodar(g, mensagens=msgs_magica)
        self.assertEqual(r_sem_motivo, "local")
        self.assertEqual(abrir.call_count, 2)

        # Pergunta longa -> vai para a nuvem
        r_longa, _ = self.rodar(g, mensagens=[{"role": "user", "content": "x" * 200}])
        self.assertEqual(r_longa, "nuvem")
        self.assertEqual(abrir.call_count, 3)


def _linha_sse(texto: str) -> bytes:
    return f"data: {json.dumps({'choices': [{'delta': {'content': texto}}]})}\n".encode()


class _StreamComErro:
    """Resposta falsa que entrega algumas linhas e depois levanta um erro de rede/leitura."""

    def __init__(self, linhas: list[bytes], erro: Exception):
        self._linhas = linhas
        self._erro = erro

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        yield from self._linhas
        raise self._erro


class TestGeminiStream(unittest.TestCase):
    def test_tres_pedacos_na_ordem_e_done_encerra(self):
        pedidos = []
        corpo_sse = (
            _linha_sse("Olá, ")
            + _linha_sse("senhor.")
            + _linha_sse(" Tudo bem?")
            + b"data: [DONE]\n"
            + _linha_sse("ignorado após DONE")
        )

        def abrir(req, timeout):
            pedidos.append((req, timeout))
            return Resposta(corpo_sse)

        g = gemini(abrir)
        pedacos = list(g.pedir_stream({
            "model": "qwen3.5:4b",
            "messages": [{"role": "user", "content": "oi"}],
            "max_tokens": 160,
            "stream": False,
        }))
        self.assertEqual(pedacos, ["Olá, ", "senhor.", " Tudo bem?"])
        self.assertEqual(g.cota.resumo()["usados_dia"], 1)  # registrada uma vez ao 1º pedaço
        req, timeout = pedidos[0]
        self.assertEqual(req.full_url, llm_nuvem.URL)
        self.assertEqual(req.get_header("Authorization"), "Bearer chave-falsa")
        corpo = json.loads(req.data)
        self.assertEqual(corpo["model"], "gemini-3.5-flash-lite")
        self.assertTrue(corpo["stream"])
        self.assertEqual(corpo["reasoning_effort"], "minimal")
        self.assertEqual(corpo["max_tokens"], 160)
        self.assertNotIn("tools", corpo)
        self.assertEqual(timeout, 4.0)

    def test_http_429_antes_do_primeiro_pedaco_pausa_e_levanta_sem_nuvem(self):
        rel = Relogio()
        g = gemini(mock.Mock(side_effect=erro_http(429)), rel)
        with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
            list(g.pedir_stream({"messages": []}))
        self.assertFalse(g.disponivel())
        self.assertEqual(g.cota.resumo()["usados_dia"], 0)
        rel.t += 599
        self.assertFalse(g.disponivel())
        rel.t += 2
        self.assertTrue(g.disponivel())

    def test_corte_no_meio_levanta_sem_nuvem_sem_pausar(self):
        stream = _StreamComErro([_linha_sse("primeira "), _linha_sse("parte")], TimeoutError())
        g = gemini(lambda req, timeout: stream)
        recebidos = []
        with self.assertRaises(llm_nuvem.SemNuvem):
            for p in g.pedir_stream({"messages": []}):
                recebidos.append(p)
        self.assertEqual(recebidos, ["primeira ", "parte"])
        self.assertTrue(g.disponivel())  # erro depois do 1º pedaço não pausa a nuvem
        self.assertEqual(g.cota.resumo()["usados_dia"], 1)

    def test_tools_levanta_value_error(self):
        abrir = mock.Mock()
        g = gemini(abrir)
        with self.assertRaises(ValueError):
            g.pedir_stream({"messages": [], "tools": TOOLS})
        abrir.assert_not_called()

    def test_linhas_lixo_sao_ignoradas(self):
        corpo_sse = b"\n".join([
            b"",
            b": keep-alive",
            b"event: message",
            b"data: nao-e-json",
            b"data: 123",
            b"data: {}",
            b'data: {"choices": []}',
            b'data: {"choices": [{"delta": {}}]}',
            b'data: {"choices": [{"delta": {"content": ""}}]}',
            b'data: {"choices": [{"delta": {"content": null}}]}',
            _linha_sse("bom ").rstrip(b"\n"),
            b"data: {quebrado",
            _linha_sse("dia").rstrip(b"\n"),
            b"data: [DONE]",
        ]) + b"\n"
        g = gemini(lambda req, timeout: Resposta(corpo_sse))
        self.assertEqual(list(g.pedir_stream({"messages": []})), ["bom ", "dia"])
        self.assertEqual(g.cota.resumo()["usados_dia"], 1)

    def test_sem_cota_levanta_sem_nuvem_sem_abrir(self):
        abrir = mock.Mock()
        g = gemini(abrir)
        with mock.patch.object(g.cota, "tem_cota", return_value=False), \
                self.assertRaises(llm_nuvem.SemNuvem):
            g.pedir_stream({"messages": []})
        abrir.assert_not_called()


if __name__ == "__main__":
    unittest.main()
