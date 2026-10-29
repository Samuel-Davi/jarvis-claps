"""Comandos e encerramento (sessao.py), sem áudio.

Rodar: .venv/bin/python -I -m unittest discover -s tests -v
"""

import os
import sys
import tomllib
import unittest
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))

from sessao import achar_comando, carregar_comandos, eh_encerramento, tokens  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))


class TestTokens(unittest.TestCase):
    def test_mesma_forma_para_config_e_fala(self):
        self.assertEqual(tokens("Abra o projeto de Jarvis!"), tokens("abrir o projeto do jarvis"))

    def test_para_pare_parar_nao_somem(self):
        for p in ("para", "pare", "parar"):
            self.assertIn(p, tokens(f"pode {p}"))


class TestComandos(unittest.TestCase):
    cmds = carregar_comandos(CFG)

    def nome(self, texto):
        c = achar_comando(self.cmds, texto)
        return c.nome if c else None

    def test_frase_exata_e_variacoes(self):
        self.assertEqual(self.nome("Abre o Chrome."), "chrome")
        self.assertEqual(self.nome("abra o chrome"), "chrome")
        self.assertEqual(self.nome("abre a calculadora"), "calculadora")

    def test_extras_da_lista_nas_pontas(self):
        self.assertEqual(self.nome("Jarvis, abre o chrome, por favor"), "chrome")
        self.assertEqual(self.nome("Pode abrir a calculadora também"), "calculadora")
        self.assertEqual(self.nome("Abre a calculadora pra mim"), "calculadora")
        self.assertEqual(self.nome("jarvis agora abre o terminal jarvis"), "terminal")

    def test_jarvis_dentro_da_frase_do_comando(self):
        # A frase do config termina em "jarvis": comparada inteira, sem tirar vocativos.
        self.assertEqual(self.nome("abrir o projeto do jarvis"), "projeto")
        self.assertEqual(self.nome("Jarvis, abra o projeto de Jarvis pra mim"), "projeto")
        self.assertIsNone(self.nome("abrir o projeto do"))

    def test_palavras_fora_da_lista_nao_disparam(self):
        self.assertIsNone(self.nome("eu queria abrir o chrome"))
        self.assertIsNone(self.nome("abre o chrome e o terminal"))
        self.assertIsNone(self.nome("como eu abro o chrome"))

    def test_negacao(self):
        self.assertIsNone(self.nome("não abre o chrome"))
        self.assertIsNone(self.nome("jarvis nunca abra o terminal"))

    def test_til_expandido_so_no_cmd(self):
        cfg = {"comandos": {"p": {"frases": ["abrir pasta ~"], "cmd": ["code", "~/x", "a~b"]}}}
        cmd = achar_comando(carregar_comandos(cfg), "abrir pasta ~")
        self.assertEqual(cmd.argv, ("code", os.path.expanduser("~/x"), "a~b"))
        projeto = carregar_comandos(CFG)[tokens("abrir o projeto do jarvis")]
        self.assertTrue(os.path.isabs(projeto.argv[1]))  # config usa "~/...", expandido

    def test_frase_so_com_extras_e_recusada(self):
        with self.assertRaises(ValueError):
            carregar_comandos({"comandos": {"x": {"frases": ["jarvis por favor"], "cmd": ["true"]}}})


class TestEncerramento(unittest.TestCase):
    def enc(self, texto):
        return eh_encerramento(CFG, texto)

    def test_formas(self):
        for t in ("Tchau", "tchau, Jarvis", "Encerra", "encerrar", "Pode encerrar.",
                  "Até logo", "até mais", "Valeu, Jarvis!", "Obrigado, Jarvis.", "Pode parar"):
            self.assertTrue(self.enc(t), t)

    def test_qualquer_coisa_antes(self):
        for t in ("Beleza, tchau!", "Certo, pode encerrar", "Vai encerrar",
                  "Eu disse que pode encerrar", "Pode fechar, Jarvis, até logo"):
            self.assertTrue(self.enc(t), t)

    def test_nao_encerra(self):
        for t in ("não encerra", "Nunca pode parar", "como encerrar a sessão",
                  "Posso dizer tchau?", "tchau é uma palavra italiana", "valeu",
                  "obrigado", "para", "Jarvis"):
            self.assertFalse(self.enc(t), t)


if __name__ == "__main__":
    unittest.main()
