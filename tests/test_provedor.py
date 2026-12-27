"""Escolha do provedor em cliente_llm: Claude, Gemini e local, tudo com mocks."""

import sys
import unittest
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.llm import cliente_llm  # noqa: E402
from jarvis_claps.llm import llm_nuvem  # noqa: E402

CFG = {
    "servidor": {
        "porta": 8000,
        "modelo": "qwen3.5:4b",
        "max_tokens": 160,
        "timeout_chat_s": 30,
        "system_prompt": "Seja breve.",
        "fuso": "",
    }
}
TOOLS = [{"type": "function", "function": {"name": "volume", "parameters": {}}}]


def _claude_mock(side_effect, *, disponivel: bool = True):
    c = mock.Mock()
    c.modelo = "sonnet"
    c.disponivel.return_value = disponivel
    c.pedir_stream.side_effect = side_effect
    return c


def _nuvem_mock(stream_effect=None, pedir_return=None, *, deve_usar: bool = True):
    n = mock.Mock()
    n.modelo = "gemini-teste"
    n.deve_usar.return_value = deve_usar
    n.pode_retentar.return_value = False
    if stream_effect is not None:
        n.pedir_stream.side_effect = stream_effect
    if pedir_return is not None:
        n.pedir.return_value = pedir_return
    return n


def _local_ok(texto: str):
    def requisitar(req, timeout):
        return {"choices": [{"message": {"content": texto, "tool_calls": []}}]}
    return requisitar


class TestProvedor(unittest.TestCase):
    def test_claude_responde_a_conversa(self):
        claude = _claude_mock(lambda payload: iter(["Primeira frase. ", "Segunda frase."]))
        nuvem = _nuvem_mock(lambda payload: iter(["do gemini."]))
        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="claude", _CLAUDE=claude, _NUVEM=nuvem,
            _SO_NUVEM=False, _ULTIMO_LLM="",
        ), mock.patch.object(cliente_llm, "_requisitar") as local:
            frases = list(cliente_llm.conversar_stream(CFG, "olá"))
            self.assertEqual(cliente_llm._ULTIMO_LLM, "claude")
        self.assertEqual(frases, ["Primeira frase.", "Segunda frase."])
        nuvem.pedir_stream.assert_not_called()
        nuvem.pedir.assert_not_called()
        local.assert_not_called()

    def test_ferramentas_nunca_vao_ao_claude(self):
        claude = _claude_mock(lambda payload: iter(["não deveria"]))
        nuvem = _nuvem_mock(pedir_return={"content": "", "tool_calls": [{"id": "1"}]})
        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="claude", _CLAUDE=claude, _NUVEM=nuvem,
            _SO_NUVEM=False, _ULTIMO_LLM="",
        ), mock.patch.object(cliente_llm, "_requisitar") as local:
            resp = cliente_llm.conversar(CFG, "aumenta o volume", ferramentas=TOOLS)
            self.assertEqual(cliente_llm._ULTIMO_LLM, "nuvem")
        self.assertEqual(resp, {"content": "", "tool_calls": [{"id": "1"}]})
        claude.pedir_stream.assert_not_called()
        nuvem.pedir.assert_called_once()
        local.assert_not_called()

    def test_conversar_sem_ferramenta_usa_o_claude(self):
        claude = _claude_mock(lambda payload: iter(["Olá, senhor. ", "Tudo certo."]))
        nuvem = _nuvem_mock(pedir_return={"content": "do gemini"})
        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="claude", _CLAUDE=claude, _NUVEM=nuvem,
            _SO_NUVEM=False, _ULTIMO_LLM="",
        ), mock.patch.object(cliente_llm, "_requisitar") as local:
            resp = cliente_llm.conversar(CFG, "tudo bem?")
            self.assertEqual(cliente_llm._ULTIMO_LLM, "claude")
        self.assertEqual(resp, "Olá, senhor. Tudo certo.")
        nuvem.pedir.assert_not_called()
        local.assert_not_called()

    def test_claude_falha_cai_no_gemini(self):
        claude = _claude_mock(llm_nuvem.SemNuvem())
        nuvem = _nuvem_mock(lambda payload: iter(["Veio do Gemini. ", "Certo."]))
        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="claude", _CLAUDE=claude, _NUVEM=nuvem,
            _SO_NUVEM=False, _ULTIMO_LLM="",
        ), mock.patch.object(cliente_llm, "_requisitar") as local:
            frases = list(cliente_llm.conversar_stream(CFG, "oi"))
            self.assertEqual(cliente_llm._ULTIMO_LLM, "nuvem")
        self.assertEqual(frases, ["Veio do Gemini.", "Certo."])
        local.assert_not_called()

    def test_claude_e_gemini_falham_cai_no_local(self):
        claude = _claude_mock(llm_nuvem.SemNuvem())
        nuvem = _nuvem_mock(llm_nuvem.SemNuvem())
        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="claude", _CLAUDE=claude, _NUVEM=nuvem,
            _SO_NUVEM=False, _ULTIMO_LLM="",
        ), mock.patch.object(
            cliente_llm, "_requisitar", side_effect=_local_ok("Resposta local. Ok.")
        ):
            frases = list(cliente_llm.conversar_stream(CFG, "oi"))
            self.assertEqual(cliente_llm._ULTIMO_LLM, "local")
        self.assertEqual(frases, ["Resposta local.", "Ok."])
        # A chamada interna conversar(..., so_local=True) não volta ao Claude nem ao Gemini
        self.assertEqual(claude.pedir_stream.call_count, 1)
        self.assertEqual(nuvem.pedir_stream.call_count, 1)
        nuvem.pedir.assert_not_called()

    def test_claude_cortado_no_meio_nao_repete(self):
        def cortado(payload):
            yield "Primeira frase. "
            yield "Segunda incomp"
            raise llm_nuvem.SemNuvem

        claude = _claude_mock(cortado)
        nuvem = _nuvem_mock(lambda payload: iter(["não deveria"]))
        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="claude", _CLAUDE=claude, _NUVEM=nuvem,
            _SO_NUVEM=False, _ULTIMO_LLM="",
        ), mock.patch.object(cliente_llm, "_requisitar") as local:
            frases = list(cliente_llm.conversar_stream(CFG, "oi"))
            self.assertEqual(cliente_llm._ULTIMO_LLM, "claude")
        self.assertEqual(frases, ["Primeira frase."])
        nuvem.pedir_stream.assert_not_called()
        nuvem.pedir.assert_not_called()
        local.assert_not_called()

    def test_local_nao_chama_nuvem_nem_se_falhar(self):
        claude = _claude_mock(lambda payload: iter(["claude."]))
        nuvem = _nuvem_mock(lambda payload: iter(["gemini."]), pedir_return={"content": "gemini"})
        nuvem.pode_retentar.return_value = True

        def local_fora(req, timeout):
            raise RuntimeError("HTTP 500")

        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="local", _CLAUDE=claude, _NUVEM=nuvem,
            _SO_NUVEM=False, _ULTIMO_LLM="",
        ), mock.patch.object(cliente_llm, "_requisitar", side_effect=local_fora):
            with self.assertRaises(cliente_llm.SemLLM):
                list(cliente_llm.conversar_stream(CFG, "oi"))
            with self.assertRaises(cliente_llm.SemLLM):
                cliente_llm.conversar(CFG, "oi")
        claude.pedir_stream.assert_not_called()
        nuvem.pedir_stream.assert_not_called()
        nuvem.pedir.assert_not_called()

    def test_gemini_padrao_nao_toca_no_claude(self):
        claude = _claude_mock(lambda payload: iter(["claude."]))
        nuvem = _nuvem_mock(
            lambda payload: iter(["Gemini ok."]),
            pedir_return={"content": "Gemini ok."},
        )
        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="gemini", _CLAUDE=claude, _NUVEM=nuvem,
            _SO_NUVEM=False, _ULTIMO_LLM="",
        ), mock.patch.object(cliente_llm, "_requisitar") as local:
            self.assertEqual(list(cliente_llm.conversar_stream(CFG, "oi")), ["Gemini ok."])
            self.assertEqual(cliente_llm._ULTIMO_LLM, "nuvem")
            self.assertEqual(cliente_llm.conversar(CFG, "oi"), "Gemini ok.")
            self.assertEqual(cliente_llm._ULTIMO_LLM, "nuvem")
        claude.pedir_stream.assert_not_called()
        local.assert_not_called()

    def test_definir_provedor(self):
        claude_ok = _claude_mock(lambda p: iter(()), disponivel=True)
        claude_off = _claude_mock(lambda p: iter(()), disponivel=False)
        nuvem_ok = _nuvem_mock()

        # Nome inválido
        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="gemini", _CLAUDE=claude_ok, _NUVEM=nuvem_ok, _SO_NUVEM=False,
        ):
            self.assertFalse(cliente_llm.definir_provedor("outro"))
            self.assertEqual(cliente_llm._PROVEDOR, "gemini")

        # claude sem _CLAUDE ou indisponível
        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="gemini", _CLAUDE=None, _NUVEM=nuvem_ok, _SO_NUVEM=False,
        ):
            self.assertFalse(cliente_llm.definir_provedor("claude"))
            self.assertEqual(cliente_llm._PROVEDOR, "gemini")
            cliente_llm.encerrar_claude()  # seguro sem _CLAUDE
            cliente_llm.aquecer_claude()   # seguro sem _CLAUDE

        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="gemini", _CLAUDE=claude_off, _NUVEM=nuvem_ok, _SO_NUVEM=False,
        ):
            self.assertFalse(cliente_llm.definir_provedor("claude"))
            self.assertEqual(cliente_llm._PROVEDOR, "gemini")

        # gemini sem _NUVEM
        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="local", _CLAUDE=claude_ok, _NUVEM=None, _SO_NUVEM=False,
        ):
            self.assertFalse(cliente_llm.definir_provedor("gemini"))
            self.assertEqual(cliente_llm._PROVEDOR, "local")

        # local com _SO_NUVEM
        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="gemini", _CLAUDE=claude_ok, _NUVEM=nuvem_ok, _SO_NUVEM=True,
        ):
            self.assertFalse(cliente_llm.definir_provedor("local"))
            self.assertEqual(cliente_llm._PROVEDOR, "gemini")

        # Aceita claude, aquece só quando em claude + disponível, e sair do claude encerra a reserva
        with mock.patch.multiple(
            cliente_llm, _PROVEDOR="gemini", _CLAUDE=claude_ok, _NUVEM=nuvem_ok, _SO_NUVEM=False,
        ):
            cliente_llm.aquecer_claude()
            claude_ok.aquecer.assert_not_called()
            self.assertTrue(cliente_llm.definir_provedor("claude"))
            self.assertEqual(cliente_llm._PROVEDOR, "claude")
            cliente_llm.aquecer_claude()
            claude_ok.aquecer.assert_called_once()
            claude_ok.encerrar.assert_not_called()
            self.assertTrue(cliente_llm.definir_provedor("gemini"))
            self.assertEqual(cliente_llm._PROVEDOR, "gemini")
            claude_ok.encerrar.assert_called_once()


if __name__ == "__main__":
    unittest.main()
