"""Ferramentas do LLM (ferramentas.py): lista fechada, validação e execução pelo código.
Sem LLM: as tool_calls são montadas à mão. wpctl e nvidia-smi são trocados por falsos."""

import copy
import json
import os
import sys
import tomllib
import unittest
import warnings
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ferramentas  # noqa: E402
from test_sessao_fluxo import rodar_sessao  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))


def chamada(nome, **args):
    return {"id": "x", "type": "function", "function": {"name": nome, "arguments": json.dumps(args)}}


class TestDefinicoes(unittest.TestCase):
    def test_programas_so_do_config(self):
        tools = {t["function"]["name"]: t["function"] for t in ferramentas.definicoes(CFG)}
        self.assertEqual(set(tools), set(ferramentas.NOMES))
        enum = tools["abrir_programa"]["parameters"]["properties"]["programa"]["enum"]
        self.assertEqual(enum, list(CFG["comandos"]))
        self.assertIn("vscode = o VS Code", tools["abrir_programa"]["description"])

    def test_sem_pesquisa_sem_ferramenta_de_pesquisa(self):
        cfg = copy.deepcopy(CFG)
        cfg["pesquisa"]["ativo"] = False
        nomes = [t["function"]["name"] for t in ferramentas.definicoes(cfg)]
        self.assertNotIn("pesquisar_na_internet", nomes)


class TestExecutar(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["comandos"] = {"teste": {"frases": ["abre o teste"], "cmd": ["true"],
                                          "resposta": "Abrindo o teste, senhor."}}
        self.cfg["pesquisa"]["cmd"] = ["true"]
        self.executados = []

    def ex(self, chamadas, fala="x"):
        return ferramentas.executar(self.cfg, chamadas, fala, self.executados.append)

    def test_abre_programa_da_lista(self):
        r = self.ex([chamada("abrir_programa", programa="teste")], "abre")
        self.assertEqual(r, [("abrir_programa", "Abrindo o teste, senhor.")])
        self.assertEqual(self.executados[0].argv, ("true",))

    def test_programa_fora_da_lista_nao_executa(self):
        for args in ({"programa": "rm -rf ~"}, {"programa": ["teste"]}, {}):
            r = self.ex([{"function": {"name": "abrir_programa",
                                                              "arguments": json.dumps(args)}}], "x")
            self.assertEqual(r[0][1], "Não entendi o pedido, senhor.", args)
        self.assertEqual(self.executados, [])

    def test_nome_desconhecido_e_json_invalido(self):
        r = self.ex([chamada("apagar_tudo"),
                                            {"function": {"name": "volume", "arguments": "{oops"}}], "x")
        self.assertEqual([x[1] for x in r], ["Não sei fazer isso ainda, senhor.",
                                             "Não entendi o pedido, senhor."])
        self.assertEqual(self.executados, [])

    def test_negacao_bloqueia_acao(self):
        r = self.ex([chamada("abrir_programa", programa="teste")],
                                 "não abre o teste")
        self.assertEqual(r, [("abrir_programa", "Certo, senhor.")])
        self.assertEqual(self.executados, [])

    def test_pesquisa_codificada_na_url_fixa(self):
        self.ex([chamada("pesquisar_na_internet", consulta="dólar & ações")])
        self.assertEqual(self.executados[0].argv[-1],
                         "https://www.google.com/search?q=d%C3%B3lar+%26+a%C3%A7%C3%B5es")

    def test_limite_de_chamadas(self):
        r = self.ex([chamada("abrir_programa", programa="teste")] * 5, "x")
        self.assertEqual(len(r), ferramentas.MAX_CHAMADAS)


class TestVolume(unittest.TestCase):
    def setUp(self):
        self.chamadas = []

        def wpctl(*args):
            self.chamadas.append(args)
            return "Volume: 0.95\n" if args[0] == "get-volume" else ""
        self.p = mock.patch.object(ferramentas, "_wpctl", wpctl)
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def test_aumentar_amplifica_ate_140(self):
        r = ferramentas.executar(CFG, [chamada("volume", acao="aumentar")], "aumenta")
        self.assertEqual(r[0][1], "Volume em 105 por cento, senhor.")
        self.assertIn(("set-volume", ferramentas.ALVO_SOM, "1.05"), self.chamadas)

    def test_definir_limite_mudo_e_consultar(self):
        r = ferramentas.executar(CFG, [chamada("volume", acao="definir", nivel=300)], "x")
        self.assertIn(("set-volume", ferramentas.ALVO_SOM, "1.40"), self.chamadas)
        self.assertIn("limite máximo é 140", r[0][1])
        r = ferramentas.executar(CFG, [chamada("volume", acao="consultar")], "quanto está o volume?")
        self.assertEqual(r[0][1], "O volume está em 95 por cento, senhor.")
        # Leitura de volume roda mesmo com negação na frase ("não sei quanto está o volume")
        r = ferramentas.executar(CFG, [chamada("volume", acao="consultar")],
                                 "não sei quanto está o volume agora")
        self.assertEqual(r[0][1], "O volume está em 95 por cento, senhor.")
        r = ferramentas.executar(CFG, [chamada("volume", acao="mudo")], "silencia")
        self.assertEqual(r[0][1], "Som desligado, senhor.")
        r = ferramentas.executar(CFG, [chamada("volume", acao="definir")], "x")
        self.assertEqual(r[0][1], "Não entendi o pedido, senhor.")

    def test_consultar_volume_no_mudo(self):
        with mock.patch.object(ferramentas, "_wpctl", lambda *a: "Volume: 0.40 [MUTED]\n"):
            r = ferramentas.executar(CFG, [chamada("volume", acao="consultar")], "volume?")
        self.assertEqual(r[0][1], "O volume está em 40 por cento, no mudo, senhor.")


class TestEstadoDoPc(unittest.TestCase):
    def test_le_sem_inventar(self):
        with mock.patch.dict(ferramentas._LEITORES, {"gpu": lambda: "a placa de vídeo está a 50 graus"}):
            r = ferramentas.executar(CFG, [chamada("estado_do_pc", item="tudo")], "como está o pc")
        texto = r[0][1]
        self.assertTrue(texto.endswith(", senhor."))
        for parte in ("memória", "processador", "disco", "50 graus"):
            self.assertIn(parte, texto)

    def test_estado_roda_mesmo_com_nao(self):
        r = ferramentas.executar(CFG, [chamada("estado_do_pc", item="memoria")],
                                 "não sei quanto de memória tenho")
        self.assertIn("por cento usada", r[0][1])


class TestFerramentaNaSessao(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["comandos"] = {"teste": {"frases": ["abre o teste"], "cmd": ["true"],
                                          "resposta": "Abrindo o teste, senhor."}}

    def rodar(self, falas, resposta_llm):
        recebidas = []

        def responder(ferramentas):
            recebidas.append(ferramentas)
            return resposta_llm
        saida, executados, _ = rodar_sessao(self.cfg, falas, resposta_llm=responder)
        return saida, executados, recebidas

    def test_ferramenta_escolhida_e_executada(self):
        saida, executados, recebidas = self.rodar(
            ["dá pra abrir aquele teste?"],
            {"content": "", "tool_calls": [chamada("abrir_programa", programa="teste")]})
        self.assertTrue(recebidas and recebidas[0])  # as tools foram enviadas
        self.assertIn("turno: ferramenta abrir_programa", saida)
        self.assertIn("Jarvis: Abrindo o teste, senhor.", saida)
        self.assertEqual(len(executados), 1)

    def test_sem_ferramenta_responde_texto(self):
        saida, executados, _ = self.rodar(["me conta uma piada"],
                                          {"content": "Uma piada. Duas. Três.", "tool_calls": []})
        self.assertIn("Jarvis: Uma piada. Duas.", saida)  # max_frases = 2
        self.assertEqual(executados, [])

    def test_desligado_nao_envia_tools(self):
        self.cfg["ferramentas"]["ativo"] = False
        _, _, recebidas = self.rodar(["me conta uma piada"], "Resposta.")
        self.assertEqual(recebidas, [None])


if __name__ == "__main__":
    unittest.main()
