"""Streaming de frases em cliente_llm.conversar_stream: HTTP/nuvem falsos, nada sai da máquina."""

import io
import json
import sys
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.llm import cliente_llm  # noqa: E402
from jarvis_claps.llm import llm_nuvem  # noqa: E402

CFG = {"servidor": {"porta": 8000, "modelo": "qwen3.5:4b", "max_tokens": 160,
                    "timeout_chat_s": 30, "system_prompt": "Seja breve.", "fuso": ""}}
CFG_N = {"modelo": "gemini-3.5-flash-lite", "timeout_s": 4,
         "pausa_falha_s": 60, "pausa_cota_s": 600}


class _Resposta(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _sse(*pedacos: str) -> bytes:
    linhas = [f"data: {json.dumps({'choices': [{'delta': {'content': p}}]})}\n".encode()
              for p in pedacos]
    linhas.append(b"data: [DONE]\n")
    return b"".join(linhas)


def _nuvem_mock(side_effect):
    nuvem = mock.Mock()
    nuvem.deve_usar.return_value = True
    nuvem.pode_retentar.return_value = False
    nuvem.pedir_stream.side_effect = side_effect
    return nuvem


class TestConversarStream(unittest.TestCase):
    def _local_ok(self, texto: str):
        def requisitar(req, timeout):
            return {"choices": [{"message": {"content": texto, "tool_calls": []}}]}
        return requisitar

    def test_primeira_frase_sai_antes_do_fim_do_stream(self):
        eventos = []

        def pedir_stream(payload):
            eventos.append("pedaco:1")
            yield "Primeira frase. "
            time.sleep(0.01)
            eventos.append("pedaco:2")
            yield "Segunda frase? "
            time.sleep(0.01)
            eventos.append("pedaco:3")
            yield "Terceira."
            eventos.append("fim_stream")

        nuvem = _nuvem_mock(pedir_stream)
        with mock.patch.multiple(cliente_llm, _NUVEM=nuvem, _SO_NUVEM=False, _ULTIMO_LLM=""), \
                mock.patch.object(cliente_llm, "_requisitar") as local:
            frases = []
            for f in cliente_llm.conversar_stream(CFG, "conte algo"):
                eventos.append(f"frase:{f}")
                frases.append(f)
            self.assertEqual(cliente_llm._ULTIMO_LLM, "nuvem")

        self.assertEqual(frases, ["Primeira frase.", "Segunda frase?", "Terceira."])
        self.assertLess(eventos.index("frase:Primeira frase."), eventos.index("pedaco:2"))
        self.assertLess(eventos.index("frase:Primeira frase."), eventos.index("fim_stream"))
        local.assert_not_called()

    def test_corte_aos_120_chars_sem_pontuacao(self):
        # 20 palavras de 8 chars ("palavra ") = 160 chars sem pontuação
        def pedir_stream(payload):
            yield "palavra " * 10
            yield "palavra " * 10

        nuvem = _nuvem_mock(pedir_stream)
        with mock.patch.multiple(cliente_llm, _NUVEM=nuvem, _SO_NUVEM=False, _ULTIMO_LLM=""):
            frases = list(cliente_llm.conversar_stream(CFG, "fale"))

        self.assertEqual(len(frases), 2)
        self.assertLessEqual(len(frases[0]), 120)
        self.assertTrue(frases[0].endswith("palavra"))  # não cortou palavra ao meio
        self.assertEqual(" ".join(frases), ("palavra " * 20).strip())

    def test_falha_antes_do_primeiro_pedaco_cai_no_local(self):
        nuvem = _nuvem_mock(llm_nuvem.SemNuvem())
        with mock.patch.multiple(cliente_llm, _NUVEM=nuvem, _SO_NUVEM=False, _ULTIMO_LLM=""), \
                mock.patch.object(cliente_llm, "_requisitar",
                                  side_effect=self._local_ok("Local um. Local dois!")):
            frases = list(cliente_llm.conversar_stream(CFG, "oi"))
            self.assertEqual(cliente_llm._ULTIMO_LLM, "local")
        self.assertEqual(frases, ["Local um.", "Local dois!"])

    def test_stream_vazio_cai_no_local_e_com_so_nuvem_levanta_sem_llm(self):
        nuvem = _nuvem_mock(lambda payload: iter(()))
        with mock.patch.multiple(cliente_llm, _NUVEM=nuvem, _SO_NUVEM=False, _ULTIMO_LLM=""), \
                mock.patch.object(cliente_llm, "_requisitar",
                                  side_effect=self._local_ok("Resposta local. Segunda.")):
            frases = list(cliente_llm.conversar_stream(CFG, "oi"))
            self.assertEqual(cliente_llm._ULTIMO_LLM, "local")
        self.assertEqual(frases, ["Resposta local.", "Segunda."])

        with mock.patch.multiple(cliente_llm, _NUVEM=nuvem, _SO_NUVEM=True, _ULTIMO_LLM=""), \
                mock.patch.object(cliente_llm, "_requisitar") as local:
            with self.assertRaises(cliente_llm.SemLLM):
                list(cliente_llm.conversar_stream(CFG, "oi"))
        local.assert_not_called()

    def test_falha_no_meio_retorna_so_frases_completas(self):
        def pedir_stream(payload):
            yield "Primeira completa. "
            yield "Segunda incomp"
            raise llm_nuvem.SemNuvem

        nuvem = _nuvem_mock(pedir_stream)
        with mock.patch.multiple(cliente_llm, _NUVEM=nuvem, _SO_NUVEM=False, _ULTIMO_LLM=""), \
                mock.patch.object(cliente_llm, "_requisitar") as local:
            frases = list(cliente_llm.conversar_stream(CFG, "oi"))
            self.assertEqual(cliente_llm._ULTIMO_LLM, "nuvem")
        self.assertEqual(frases, ["Primeira completa."])
        local.assert_not_called()

    def test_so_nuvem_com_falha_levanta_sem_llm(self):
        nuvem = _nuvem_mock(llm_nuvem.SemNuvem())
        with mock.patch.multiple(cliente_llm, _NUVEM=nuvem, _SO_NUVEM=True, _ULTIMO_LLM=""), \
                mock.patch.object(cliente_llm, "_requisitar") as local:
            with self.assertRaises(cliente_llm.SemLLM) as ctx:
                list(cliente_llm.conversar_stream(CFG, "oi"))
        self.assertIn("só nuvem", str(ctx.exception))
        local.assert_not_called()

    def test_so_local_nao_toca_na_nuvem(self):
        nuvem = _nuvem_mock(lambda payload: iter(["nuvem."]))
        with mock.patch.multiple(cliente_llm, _NUVEM=nuvem, _SO_NUVEM=False, _ULTIMO_LLM=""), \
                mock.patch.object(cliente_llm, "_requisitar",
                                  side_effect=self._local_ok("Só local. Ok!")):
            frases = list(cliente_llm.conversar_stream(CFG, "oi", so_local=True))
            self.assertEqual(cliente_llm._ULTIMO_LLM, "local")
        self.assertEqual(frases, ["Só local.", "Ok!"])
        nuvem.deve_usar.assert_not_called()
        nuvem.pedir_stream.assert_not_called()

    def test_descartar_gerador_fecha_stream_da_nuvem(self):
        estado = {"fechado": False}

        def pedir_stream(payload):
            try:
                yield "Primeira frase. "
                yield "Segunda frase. "
                yield "Terceira frase."
            finally:
                estado["fechado"] = True

        nuvem = _nuvem_mock(pedir_stream)
        with mock.patch.multiple(cliente_llm, _NUVEM=nuvem, _SO_NUVEM=False, _ULTIMO_LLM=""):
            gen = cliente_llm.conversar_stream(CFG, "oi")
            self.assertEqual(next(gen), "Primeira frase.")
            self.assertFalse(estado["fechado"])
            gen.close()
        self.assertTrue(estado["fechado"])

    def test_local_fora_retenta_nuvem_em_pausa_passageira(self):
        respostas = [TimeoutError(), _Resposta(_sse("Voltou. ", "Tudo certo."))]
        abrir = mock.Mock(side_effect=respostas)
        t = [1000.0]
        g = llm_nuvem.Gemini(CFG_N, "chave-falsa", abrir=abrir, relogio=lambda: t[0])

        def local_fora(req, timeout):
            raise RuntimeError("HTTP 500 em http://127.0.0.1:8000/v1/chat/completions")

        with mock.patch.multiple(cliente_llm, _NUVEM=g, _SO_NUVEM=False, _ULTIMO_LLM=""), \
                mock.patch.object(cliente_llm, "_requisitar", side_effect=local_fora), \
                mock.patch("builtins.print"):
            frases = list(cliente_llm.conversar_stream(CFG, "oi"))
            self.assertEqual(cliente_llm._ULTIMO_LLM, "nuvem")
        self.assertEqual(frases, ["Voltou.", "Tudo certo."])
        self.assertEqual(abrir.call_count, 2)

        # 429 não é pausa transitória: com local fora, levanta SemLLM sem retentar
        err_429 = urllib.error.HTTPError(llm_nuvem.URL, 429, "x", {}, io.BytesIO(b"{}"))
        abrir_429 = mock.Mock(side_effect=err_429)
        g_429 = llm_nuvem.Gemini(CFG_N, "chave-falsa", abrir=abrir_429, relogio=lambda: t[0])
        with mock.patch.multiple(cliente_llm, _NUVEM=g_429, _SO_NUVEM=False, _ULTIMO_LLM=""), \
                mock.patch.object(cliente_llm, "_requisitar", side_effect=local_fora), \
                mock.patch("builtins.print"), \
                self.assertRaises(cliente_llm.SemLLM):
            list(cliente_llm.conversar_stream(CFG, "oi"))
        self.assertEqual(abrir_429.call_count, 1)


if __name__ == "__main__":
    unittest.main()
