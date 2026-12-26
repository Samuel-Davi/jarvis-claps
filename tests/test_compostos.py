"""Pedidos compostos: "pesquisa X e abre o meu GitHub" vira dois pedidos locais."""

import copy
import sys
import tomllib
import unittest
import warnings
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps.acoes import acoes  # noqa: E402
from jarvis_claps.sessao.regras import achar_comando, carregar_comandos, expandir_abrir  # noqa: E402
from test_sessao_fluxo import rodar_sessao  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))


class TestDividir(unittest.TestCase):
    def test_divide_antes_de_um_pedido(self):
        casos = {
            "Jarvis, pesquisa o atual campeão do brasileirão e abre o meu github, por favor":
                ["Jarvis, pesquisa o atual campeão do brasileirão", "abre o meu github, por favor"],
            "me explica o que é DNS e depois abre o terminal":
                ["me explica o que é DNS", "abre o terminal"],
            "quanto é 2 mais 2, que horas são e quais as aulas de amanhã":
                ["quanto é 2 mais 2", "que horas são", "quais as aulas de amanhã"],
        }
        for texto, esperado in casos.items():
            self.assertEqual(acoes.dividir_pedidos(texto), esperado, texto)

    def test_nao_divide(self):
        for texto in ("pesquisa arroz e feijão", "abre o chrome e o terminal",
                      "pesquisa como abrir uma empresa", "Tá, abre o Disney Plus",
                      "Jarvis, que horas são?"):
            self.assertEqual(acoes.dividir_pedidos(texto), [texto], texto)

    def test_limite_de_partes(self):
        texto = "abre o a, abre o b, abre o c, abre o d, abre o e, abre o f"
        partes = acoes.dividir_pedidos(texto)
        self.assertEqual(len(partes), acoes.MAX_PARTES)
        self.assertEqual(partes[-1], "abre o d, abre o e, abre o f")


class TestExpandirAbrir(unittest.TestCase):
    def setUp(self):
        self.cmds = carregar_comandos(CFG)

    def test_um_verbo_varios_programas(self):
        self.assertEqual(expandir_abrir(self.cmds, "Abre o Chrome e o terminal"),
                         ["abre o chrome", "abre o terminal"])
        self.assertEqual(expandir_abrir(self.cmds, "Jarvis, abre o github, o terminal e a calculadora"),
                         ["abre o github", "abre o terminal", "abre a calculadora"])

    def test_item_desconhecido_nao_expande(self):
        for t in ("abre o chrome e o spotify", "abre o terminal", "pesquisa x e y"):
            self.assertEqual(expandir_abrir(self.cmds, t), [t], t)

    def test_muleta_antes_do_comando(self):
        for t in ("Tá, abre o terminal", "Beleza, abre o terminal", "então abre o terminal"):
            self.assertEqual(getattr(achar_comando(self.cmds, t), "nome", None), "terminal", t)
        self.assertIsNone(achar_comando(self.cmds, "tá, não abre o terminal"))


class TestCompostoNaSessao(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["pesquisa"]["cmd"] = ["true"]  # nunca abre o navegador no teste
        self.cfg["comandos"] = {
            "teste": {"frases": ["abre o teste"], "cmd": ["true"], "resposta": "Abrindo o teste."},
            "outro": {"frases": ["abre o outro"], "cmd": ["true"], "resposta": "Abrindo o outro."}}

    def categorias(self, saida):
        return [l.strip() for l in saida.splitlines() if l.strip().startswith("turno:")]

    def test_pesquisa_e_comando_sem_llm(self):
        saida, executados, ao_llm = rodar_sessao(
            self.cfg, ["Jarvis, pesquisa o campeão do brasileirão e abre o teste, por favor"])
        self.assertEqual(ao_llm, [])
        self.assertEqual([c.argv[-1] for c in executados],
                         ["https://www.google.com/search?q=o+campe%C3%A3o+do+brasileir%C3%A3o",
                          "true"])
        self.assertEqual(self.categorias(saida),
                         ["turno: pesquisa", "turno: comando teste", "turno: encerra"])
        # uma resposta só, com as duas partes
        self.assertIn("Jarvis: Pesquisando o campeão do brasileirão, senhor. Abrindo o teste.",
                      saida)

    def test_um_verbo_dois_programas(self):
        _, executados, ao_llm = rodar_sessao(self.cfg, ["abre o teste e o outro"])
        self.assertEqual((len(executados), ao_llm), (2, []))

    def test_parte_livre_vai_ao_llm(self):
        saida, executados, ao_llm = rodar_sessao(
            self.cfg, ["me explica o que é DNS e depois abre o teste"])
        self.assertEqual(ao_llm, ["me explica o que é DNS"])  # só a parte livre
        self.assertEqual(len(executados), 1)
        self.assertIn("Jarvis: Abrindo o teste. Resposta do modelo.", saida)

    def test_fala_simples_continua_igual(self):
        saida, _, ao_llm = rodar_sessao(self.cfg, ["qual a capital da França"])
        self.assertEqual(ao_llm, ["qual a capital da França"])
        self.assertEqual(self.categorias(saida), ["turno: LLM", "turno: encerra"])


if __name__ == "__main__":
    unittest.main()
