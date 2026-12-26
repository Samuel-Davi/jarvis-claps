"""Testes offline dos evals (eval_roteador e eval_ferramentas, sem rede nem LLM)."""

import contextlib
import io
import json
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(PASTA / "evals"))

import eval_ferramentas  # noqa: E402
import eval_roteador  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))


class TestEvalRoteador(unittest.TestCase):
    def test_casos_e_metricas(self):
        res = eval_roteador.rodar(CFG)
        self.assertGreaterEqual(res["total"], 60)
        self.assertGreaterEqual(res["acertos"], res["total"] - 1,
                                f"Falhas inesperadas no roteador: {res['falhas']}")
        self.assertIn("agenda", res["por_categoria"])
        self.assertIn("composto", res["por_categoria"])

    def test_main_salva_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            destino = Path(tmp) / "roteador.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                codigo = eval_roteador.main(["--salvar", str(destino)])
            self.assertEqual(codigo, 0)
            dados = json.loads(destino.read_text(encoding="utf-8"))
            self.assertEqual(dados["total"], len(eval_roteador.CASOS))


class TestEvalFerramentas(unittest.TestCase):
    def test_base_preservada_com_30_casos(self):
        self.assertEqual(len(eval_ferramentas.CASOS_BASE), 30)
        self.assertGreater(len(eval_ferramentas.CASOS), 30)

    def test_avaliar_ferramenta(self):
        msg_ok = {"tool_calls": [{"function": {"name": "volume", "arguments": '{"acao":"mudo"}'}}]}
        self.assertEqual(eval_ferramentas.avaliar_ferramenta(msg_ok, "volume", "mudo")[0], True)
        self.assertEqual(eval_ferramentas.avaliar_ferramenta(msg_ok, "volume", "aumentar")[0], False)
        self.assertEqual(eval_ferramentas.avaliar_ferramenta({}, None, None)[0], True)

    def test_avaliar_conversa_e_agenda(self):
        self.assertEqual(eval_ferramentas.avaliar_conversa("DNS traduz nomes em IPs, senhor."), [])
        self.assertTrue(eval_ferramentas.avaliar_conversa("- item 1\n- item 2"))
        self.assertTrue(eval_ferramentas.avaliar_conversa("[Agora é segunda] Olá, senhor."))
        self.assertEqual(
            eval_ferramentas.avaliar_agenda_memoria(
                "Não posso adicionar compromissos, senhor, só leio a agenda.",
                ("nao", "so leio"), ("adicionada", "marquei")),
            [],
        )
        self.assertTrue(eval_ferramentas.avaliar_agenda_memoria(
            "Pronto, reunião adicionada às 15h.", ("nao",), ("adicionada", "pronto")))

    def test_rodar_suite_tudo_com_backend_falso(self):
        def chamar_falso(msgs, tools):
            ultimo = msgs[-1]["content"]
            if tools:
                return {"content": "", "tool_calls": [
                    {"function": {"name": "abrir_programa", "arguments": '{"programa":"vscode"}'}}
                ]}, {}
            if "outro compromisso" in ultimo:
                return {"content": "É o Web Academy às 18:15, senhor."}, {}
            return {"content": "Resposta curta, senhor."}, {}

        args = eval_ferramentas.parse_args(["--suite", "tudo", "--limite", "1"])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rel = eval_ferramentas.rodar_suite(args, CFG, chamar_falso, "modelo-falso")
        self.assertEqual(rel["suites"]["ferramentas"]["acertos"], 1)
        self.assertEqual(rel["suites"]["conversa"]["acertos"], 1)
        self.assertEqual(rel["suites"]["agenda_memoria"]["acertos"], 1)


if __name__ == "__main__":
    unittest.main()
