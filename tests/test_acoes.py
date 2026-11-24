"""Ações sem LLM (acoes.py): contas faladas e pesquisa. Nada abre o navegador:
no fluxo, [pesquisa] cmd vira ["true"].

Rodar: .venv/bin/python -I -m unittest discover -s tests -v
"""

import copy
import sys
import unittest
import warnings
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import acoes  # noqa: E402
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402


class TestConta(unittest.TestCase):
    def test_contas(self):
        casos = {
            "Quanto é 15% de 230?": "34,5",
            "quanto é 10 por cento de 50": "5",
            "quanto é 2 mais 2 vezes 3": "8",
            "Jarvis, quanto é vinte e cinco vezes quatro?": "100",
            "quanto é mil e duzentos dividido por 3": "400",
            "calcula 12 x 7": "84",
            "quanto é 2 elevado a 10": "1024",
            "quanto é 3 ao quadrado": "9",
            "quanto é a raiz quadrada de 144": "12",
            "quanto é 2,5 vezes 4": "10",
            "quanto é 1.500 menos 200": "1300",
            "qual o resultado de (2 + 3) * 4": "20",
            "quanto é menos 5 mais 2": "menos 3",
            "quanto é 1 dividido por 3": "aproximadamente 0,33",
        }
        for texto, numero in casos.items():
            self.assertEqual(acoes.conta(texto), f"O resultado é {numero}, senhor.", texto)

    def test_erros_falados(self):
        self.assertIn("dividir por zero", acoes.conta("calcula 100 dividido por 0"))
        self.assertIn("grande demais", acoes.conta("quanto é 10 elevado a 1000"))
        self.assertIn("grande demais", acoes.conta("quanto é a raiz de menos 4"))

    def test_nao_e_conta(self):
        for texto in ("quanto é o dólar hoje", "quanto custa um carro", "que horas são",
                      "quanto é", "quanto é __import__('os')", "calcula a distância até a lua",
                      "o que eu tenho hoje"):
            self.assertIsNone(acoes.conta(texto), texto)


class TestPesquisa(unittest.TestCase):
    def test_consultas(self):
        casos = {
            "Jarvis, pesquisa no Google receita de pão de queijo.": "receita de pão de queijo",
            "pesquisar sobre a Copa do Mundo": "a Copa do Mundo",
            "procura preço da RTX 5060 pra mim": "preço da RTX 5060",
            "Ei, busca previsão do tempo em Manaus na internet, por favor":
                "previsão do tempo em Manaus",
            # Frases reais que antes iam para o LLM:
            "Tá, dá uma pesquisa sobre o último jogador da Copa do Mundo":
                "o último jogador da Copa do Mundo",
            "verifica quanto é que está o dólar hoje no Google.": "quanto é que está o dólar hoje",
            "Tá, então pesquisa pra mim quanto é que tá o dólar hoje":
                "quanto é que tá o dólar hoje",
            "Você pode pesquisar o horário do jogo do Flamengo?": "o horário do jogo do Flamengo",
            "faz uma pesquisa de notebooks gamer": "notebooks gamer",
            "veja no google o clima amanhã": "o clima amanhã",
        }
        for texto, consulta in casos.items():
            self.assertEqual(acoes.consulta_pesquisa(texto), consulta, texto)

    def test_nao_e_pesquisa(self):
        for texto in ("pesquisa", "não pesquisa nada", "o que você pesquisa?", "pesquisador",
                      "abre o chrome", "verifica se o terminal abriu", "e aí, beleza?"):
            self.assertIsNone(acoes.consulta_pesquisa(texto), texto)

    def test_url_codificada(self):
        cmd = acoes.comando_pesquisa(CFG, "pão & café; rm -rf ~")
        self.assertEqual(cmd.argv[:-1], tuple(CFG["pesquisa"]["cmd"]))
        self.assertEqual(cmd.argv[-1],
                         "https://www.google.com/search?q=p%C3%A3o+%26+caf%C3%A9%3B+rm+-rf+~")
        self.assertEqual(cmd.resposta, "Pesquisando pão & café; rm -rf ~, senhor.")

    def test_config_invalida(self):
        for p in ({"cmd": ["x"], "url": "http://exemplo.com/?q={consulta}"},
                  {"cmd": ["x"], "url": "https://exemplo.com/"},
                  {"cmd": [], "url": "https://exemplo.com/?q={consulta}"}):
            with self.assertRaises(ValueError):
                acoes.comando_pesquisa({"pesquisa": p}, "x")


class TestAcoesNaSessao(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["pesquisa"]["cmd"] = ["true"]  # nunca abre o navegador no teste

    def test_conta_e_pesquisa_sem_llm(self):
        saida, executados, ao_llm = rodar_sessao(
            self.cfg, ["quanto é 15% de 230", "pesquisa receita de bolo", "quanto é o dólar",
                       "tchau"])
        self.assertEqual(ao_llm, ["quanto é o dólar"])
        self.assertEqual([c.argv for c in executados],
                         [("true", "https://www.google.com/search?q=receita+de+bolo")])
        categorias = [l.strip() for l in saida.splitlines() if l.strip().startswith("turno:")]
        self.assertEqual(categorias, ["turno: conta", "turno: pesquisa", "turno: LLM",
                                      "turno: encerra"])

    def test_pesquisa_desligada_vai_ao_llm(self):
        self.cfg["pesquisa"]["ativo"] = False
        _, executados, ao_llm = rodar_sessao(self.cfg, ["pesquisa receita de bolo", "tchau"])
        self.assertEqual((executados, ao_llm), ([], ["pesquisa receita de bolo"]))


if __name__ == "__main__":
    unittest.main()
