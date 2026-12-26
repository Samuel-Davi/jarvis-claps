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
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps.acoes import acoes  # noqa: E402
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
                  {"cmd": ["x"], "url": "https://{consulta}.exemplo.com/"},
                  {"cmd": [], "url": "https://exemplo.com/?q={consulta}"}):
            with self.assertRaises(ValueError):
                acoes.comando_pesquisa({"pesquisa": p}, "x")

    def test_separar_site_dois_lados(self):
        casos = {
            "lofi no YouTube": ("youtube", "lofi"),
            "no YouTube lofi": ("youtube", "lofi"),
            "No YouTube, lofi hip hop": ("youtube", "lofi hip hop"),
            "Pão de Queijo na Wikipédia": ("wikipedia", "Pão de Queijo"),
            "na wikipedia Manaus": ("wikipedia", "Manaus"),
            "do Mercado Livre teclado mecânico": ("mercado_livre", "teclado mecânico"),
            "da wikipedia Python": ("wikipedia", "Python"),
            "openjarvis no GitHub": ("github", "openjarvis"),
            "rock anos 80 no Spotify": ("spotify", "rock anos 80"),
        }
        for entrada, esperado in casos.items():
            self.assertEqual(acoes.separar_site(CFG, entrada), esperado, entrada)

    def test_separar_site_so_nome_ou_do_da_no_fim_cai_no_google(self):
        for texto in ("no YouTube", "na Wikipédia", "youtube", "no mercado livre", "no spotify.",
                      "o dono do github", "preço do mercado livre", "o que é o github",
                      "tutorial do github pages", "lofi no youtube music"):
            self.assertEqual(acoes.separar_site(CFG, texto), (None, texto), texto)
        cmd = acoes.comando_pesquisa(CFG, "no YouTube")
        self.assertTrue(cmd.argv[-1].startswith("https://www.google.com/search?q="))

    def test_site_sem_resposta_usa_nomes_0_e_duplicado_gera_erro(self):
        cfg = copy.deepcopy(CFG)
        del cfg["pesquisa"]["sites"]["mercado_livre"]["resposta"]
        cmd = acoes.comando_pesquisa(cfg, "teclado no Mercado Livre")
        self.assertEqual(cmd.resposta, "Pesquisando teclado no mercado livre, senhor.")

        cfg_dup = copy.deepcopy(CFG)
        cfg_dup["pesquisa"]["sites"]["outro"] = {
            "nomes": ["YouTube"],
            "url": "https://exemplo.com/search?q={consulta}",
        }
        with self.assertRaisesRegex(ValueError, "dois sites"):
            acoes.separar_site(cfg_dup, "lofi no youtube")

    def test_sites_codificacao_e_resposta(self):
        # Parâmetro de query: quote_plus
        cmd_yt = acoes.comando_pesquisa(CFG, "lofi & chill no YouTube")
        self.assertEqual(cmd_yt.argv[-1],
                         "https://www.youtube.com/results?search_query=lofi+%26+chill")
        self.assertEqual(cmd_yt.resposta, "Pesquisando lofi & chill no YouTube, senhor.")

        cmd_gh = acoes.comando_pesquisa(CFG, "no GitHub pão & café")
        self.assertEqual(cmd_gh.argv[-1],
                         "https://github.com/search?q=p%C3%A3o+%26+caf%C3%A9")
        self.assertEqual(cmd_gh.resposta, "Pesquisando pão & café no GitHub, senhor.")

        cmd_wk = acoes.comando_pesquisa(CFG, "Manaus na Wikipédia")
        self.assertEqual(cmd_wk.argv[-1],
                         "https://pt.wikipedia.org/w/index.php?search=Manaus")
        self.assertEqual(cmd_wk.resposta, "Pesquisando Manaus na Wikipédia, senhor.")

        # Caminho de URL: quote (safe="")
        cmd_sp = acoes.comando_pesquisa(CFG, "rock / jazz no Spotify")
        self.assertEqual(cmd_sp.argv[-1],
                         "https://open.spotify.com/search/rock%20%2F%20jazz")
        self.assertEqual(cmd_sp.resposta, "Pesquisando rock / jazz no Spotify, senhor.")

        cmd_ml = acoes.comando_pesquisa(CFG, "teclado mecânico no Mercado Livre")
        self.assertEqual(cmd_ml.argv[-1],
                         "https://lista.mercadolivre.com.br/teclado%20mec%C3%A2nico")
        self.assertEqual(cmd_ml.resposta, "Pesquisando teclado mecânico no Mercado Livre, senhor.")

    def test_site_cmd_proprio_e_url_invalida(self):
        cfg = copy.deepcopy(CFG)
        cfg["pesquisa"]["sites"]["youtube"]["cmd"] = ["true", "--yt"]
        cmd = acoes.comando_pesquisa(cfg, "lofi no youtube")
        self.assertEqual(cmd.argv[:-1], ("true", "--yt"))

        for url_ruim in ("http://youtube.com/results?search_query={consulta}",
                         "https://youtube.com/results",
                         "https://{consulta}.youtube.com/"):
            cfg_ruim = copy.deepcopy(CFG)
            cfg_ruim["pesquisa"]["sites"]["youtube"]["url"] = url_ruim
            with self.assertRaises(ValueError):
                acoes.comando_pesquisa(cfg_ruim, "lofi no youtube")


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

    def test_pesquisa_por_site_na_sessao(self):
        saida, executados, ao_llm = rodar_sessao(
            self.cfg, ["pesquisa lofi no YouTube", "busca no Spotify jazz instrumental", "tchau"])
        self.assertEqual(ao_llm, [])
        self.assertEqual([c.argv for c in executados], [
            ("true", "https://www.youtube.com/results?search_query=lofi"),
            ("true", "https://open.spotify.com/search/jazz%20instrumental"),
        ])
        self.assertIn("Jarvis: Pesquisando lofi no YouTube, senhor.", saida)
        self.assertIn("Jarvis: Pesquisando jazz instrumental no Spotify, senhor.", saida)

    def test_pesquisa_desligada_vai_ao_llm(self):
        self.cfg["pesquisa"]["ativo"] = False
        _, executados, ao_llm = rodar_sessao(self.cfg, ["pesquisa receita de bolo", "tchau"])
        self.assertEqual((executados, ao_llm), ([], ["pesquisa receita de bolo"]))


if __name__ == "__main__":
    unittest.main()
