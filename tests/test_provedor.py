"""Escolha do provedor em cliente_llm: Claude, Gemini e local, tudo com mocks."""

import contextlib
import io
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps import cli as claps  # noqa: E402
from jarvis_claps.acoes import acoes  # noqa: E402
from jarvis_claps.integracoes import routinely  # noqa: E402
from jarvis_claps.llm import claude_cli  # noqa: E402
from jarvis_claps.llm import cliente_llm  # noqa: E402
from jarvis_claps.llm import llm_nuvem  # noqa: E402
from jarvis_claps.llm import rag_fts  # noqa: E402
from microfone_falso import trocar  # noqa: E402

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

    def test_aquecer_em_pausa_marca_a_sessao(self):
        claude = _claude_mock(lambda p: iter(()), disponivel=False)
        with mock.patch.multiple(cliente_llm, _PROVEDOR="claude", _CLAUDE=claude):
            cliente_llm.aquecer_claude()
        claude.aquecer.assert_called_once()

    def test_provedor_local_pre_carrega_o_llm(self):
        cfg_stt = {
            **CFG,
            "stt": {"backend": "local", "device": "cuda"},
            "llm_nuvem": {"ativo": True, "pre_carregar_local": False},
        }
        nuvem = _nuvem_mock()
        stt_mod = types.SimpleNamespace(TranscritorLocal=mock.Mock(return_value=mock.Mock()))
        with mock.patch.dict(sys.modules, {"jarvis_claps.audio.stt_local": stt_mod}), \
                mock.patch.multiple(cliente_llm, _NUVEM=nuvem, _TRANSCRITOR=None,
                                    _PROVEDOR="local"), \
                mock.patch.object(cliente_llm, "conversar", return_value="ok") as conv:
            cliente_llm.carregar_stt(cfg_stt, verboso=False)
        conv.assert_called_once_with(cfg_stt, "Responda só: ok.", so_local=True)

        with mock.patch.dict(sys.modules, {"jarvis_claps.audio.stt_local": stt_mod}), \
                mock.patch.multiple(cliente_llm, _NUVEM=nuvem, _TRANSCRITOR=None,
                                    _PROVEDOR="gemini"), \
                mock.patch.object(cliente_llm, "conversar", return_value="ok") as conv:
            cliente_llm.carregar_stt(cfg_stt, verboso=False)
        conv.assert_not_called()

    def test_main_local_nao_anuncia_gemini(self):
        nuvem = mock.Mock(modelo="gemini-teste")
        cfg = {
            "servidor": {"fuso": "", "modelo": "qwen3.5:4b"},
            "sessao": {"ativo": False},
            "llm": {"provedor": "local"},
        }
        env = {k: v for k, v in os.environ.items() if k != "JARVIS_SO_NUVEM"}
        saida = io.StringIO()
        with mock.patch.multiple(
            cliente_llm, _NUVEM=None, _CLAUDE=None, _PROVEDOR="gemini",
            _ROUTINELY=None, _SO_NUVEM=False, _ULTIMO_LLM="",
        ), mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(sys, "argv", ["claps.py", "--sem-tela"]), \
                mock.patch.object(claps.signal, "signal"), \
                mock.patch.object(claps.shutil, "which", return_value="/usr/bin/x"), \
                mock.patch.object(llm_nuvem, "cliente", return_value=nuvem), \
                mock.patch.object(claude_cli, "cliente", return_value=None), \
                mock.patch.object(routinely, "cliente", return_value=None), \
                mock.patch.object(rag_fts, "iniciar_indexacao", return_value=None), \
                trocar("carregar_config", return_value=cfg), \
                trocar("testar_servidor", return_value=True), \
                trocar("carregar_stt", return_value=None), \
                trocar("carregar_voz", return_value=None), \
                trocar("modo_escuta", return_value=None), \
                contextlib.redirect_stdout(saida):
            claps.main()
            self.assertEqual(cliente_llm._PROVEDOR, "local")
        texto = saida.getvalue()
        self.assertIn("  LLM: qwen3.5:4b local (nada vai à nuvem)", texto)
        self.assertNotIn("Gemini", texto)


class TestPedidoLLM(unittest.TestCase):
    def test_pedido_llm_positivos(self):
        casos = [
            ("Jarvis, usa o Claude", "claude"),
            ("muda pro Gemini", "gemini"),
            ("volta para o Claude", "claude"),
            ("usa o modelo local", "local"),
            ("troca pro cloud", "claude"),
            ("qual modelo você está usando?", "qual"),
            ("troca pro qwen", "local"),
            ("usa o geminai", "gemini"),
            ("que IA você tá usando", "qual"),
        ]
        for frase, esperado in casos:
            self.assertEqual(acoes.pedido_llm(frase), esperado, frase)

    def test_pedido_llm_negativos(self):
        casos = [
            "não usa o Claude",
            "usa o Claude pra me explicar DNS",
            "uso do Claude",
            "quanto custa o Claude",
            "abre o Claude",
            "muda a música",
            "volta a música",
            "",
            None,
            3,
            b"usa o claude",
        ]
        for entrada in casos:
            self.assertIsNone(acoes.pedido_llm(entrada), repr(entrada))

    def test_frases_do_eval_do_roteador_nao_casam(self):
        sys.path.insert(0, str(PASTA / "evals"))
        import eval_roteador  # só leitura dos casos
        for _grupo, entrada, _esp in eval_roteador.CASOS:
            texto = entrada.get("text", "") if isinstance(entrada, dict) else entrada
            self.assertIsNone(acoes.pedido_llm(texto), texto)


if __name__ == "__main__":
    unittest.main()
