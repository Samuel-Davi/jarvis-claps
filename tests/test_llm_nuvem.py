"""Gemini na frente do LLM local: HTTP falso nos dois lados, nada sai da máquina."""

import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))

import claps  # noqa: E402
import llm_nuvem  # noqa: E402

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


class TestConversar(unittest.TestCase):
    """claps.conversar: nuvem primeiro, local (OpenJarvis falso) quando ela falha."""

    def rodar(self, nuvem, **kw):
        locais = []

        def requisitar(req, timeout):
            locais.append(json.loads(req.data))
            return {"choices": [{"message": {"content": "local", "tool_calls": []}}]}

        with mock.patch.object(claps, "_NUVEM", nuvem), \
                mock.patch.object(claps, "_requisitar", requisitar), mock.patch("builtins.print"):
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

    def test_so_local_pula_a_nuvem(self):
        abrir = mock.Mock()
        r, _ = self.rodar(gemini(abrir), so_local=True)
        self.assertEqual(r, "local")
        abrir.assert_not_called()


if __name__ == "__main__":
    unittest.main()
