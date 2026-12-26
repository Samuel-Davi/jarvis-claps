"""Ferramentas do LLM (ferramentas.py): lista fechada, validação e execução pelo código.
Sem LLM: as tool_calls são montadas à mão. wpctl e nvidia-smi são trocados por falsos."""

import contextlib
import copy
import json
import os
import sys
import tempfile
import tomllib
import unittest
import warnings
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps.llm import ferramentas  # noqa: E402
from jarvis_claps.acoes import lembretes  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402
from test_sessao_fluxo import rodar_sessao  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))


def chamada(nome, **args):
    return {"id": "x", "type": "function", "function": {"name": nome, "arguments": json.dumps(args)}}


class TestDefinicoes(unittest.TestCase):
    def test_programas_so_do_config(self):
        tools = {t["function"]["name"]: t["function"] for t in ferramentas.definicoes(CFG)}
        self.assertEqual(set(tools), set(ferramentas.NOMES) - set(ferramentas.NOMES_LEMBRETE))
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

    def test_repetidas_executam_uma_vez(self):  # revisão F2, item 3
        r = self.ex([chamada("abrir_programa", programa="teste")] * 2, "abre")
        self.assertEqual(r, [("abrir_programa", "Abrindo o teste, senhor.")])
        self.assertEqual(len(self.executados), 1)

    def test_pc_ativo_unico_e_sem_erro(self):  # revisão F2, item 4
        from jarvis_claps.acoes import pc
        self.assertIs(ferramentas.pc_ativo, pc.ativo)
        for cfg, esperado in (({"pc": {"ativo": True}}, True), ({"pc": {"ativo": False}}, False),
                              ({"pc": {"ativo": "true"}}, False), ({"pc": {}}, False), ({}, False),
                              ({"pc": "lixo"}, False), ({"pc": None}, False),
                              ({"pc": ["ativo"]}, False)):
            with self.subTest(cfg=cfg):
                self.assertIs(pc.ativo(cfg), esperado)
                ferramentas.definicoes({**CFG, **cfg} if cfg else CFG)  # sem AttributeError

    def test_limite_de_chamadas(self):
        # chamadas diferentes (as repetidas já saem antes do limite)
        r = self.ex([chamada("pesquisar_na_internet", consulta=f"c{i}") for i in range(5)], "x")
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


CFG_PC = copy.deepcopy(CFG)
CFG_PC["pc"] = {"ativo": True}
_PC_TOOLS = {"nao_perturbe", "bloquear_tela", "fone_bluetooth"}


class TestDefinicoesPcMidia(unittest.TestCase):
    def nomes(self, cfg):
        return {t["function"]["name"] for t in ferramentas.definicoes(cfg)}

    def test_com_pc_ativo_expoe_tudo(self):
        self.assertTrue(_PC_TOOLS | {"midia"} <= self.nomes(CFG_PC))
        self.assertTrue(set(ferramentas.NOMES) >= _PC_TOOLS | {"midia"})

    def test_sem_pc_ativo_so_midia(self):
        for pc_cfg in ({"ativo": False}, {}, {"ativo": "true"}):
            cfg = copy.deepcopy(CFG)
            cfg["pc"] = pc_cfg
            n = self.nomes(cfg)
            self.assertFalse(_PC_TOOLS & n, pc_cfg)
            self.assertIn("midia", n)

    def test_enum_e_parametros(self):
        tools = {t["function"]["name"]: t["function"]["parameters"] for t in ferramentas.definicoes(CFG_PC)}
        self.assertEqual(tools["midia"]["properties"]["acao"]["enum"],
                         ["pausar", "continuar", "proxima", "anterior", "tocando"])
        self.assertEqual(tools["nao_perturbe"]["properties"]["ligado"]["type"], "boolean")
        self.assertEqual(tools["fone_bluetooth"]["properties"]["conectar"]["type"], "boolean")


class TestExecutarPcMidia(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(CFG_PC)
        self.cfg["pc"] = {"ativo": True, "fone_mac": "AA:BB"}
        self.executados = []

    def ex(self, chamadas, fala="x", cfg=None):
        return ferramentas.executar(cfg or self.cfg, chamadas, fala, self.executados.append)

    def test_nao_perturbe_liga_e_desliga(self):
        with mock.patch("jarvis_claps.llm.ferramentas.pc.executar", return_value="ok") as m:
            self.assertEqual(self.ex([chamada("nao_perturbe", ligado=True)]), [("nao_perturbe", "ok")])
            self.ex([chamada("nao_perturbe", ligado=False)])
        self.assertEqual([c.args[0] for c in m.call_args_list],
                         ["nao_perturbe_on", "nao_perturbe_off"])
        self.assertEqual(m.call_args.args[1], self.cfg["pc"])

    def test_bloquear_e_fone(self):
        with mock.patch("jarvis_claps.llm.ferramentas.pc.executar", return_value="ok") as m:
            self.ex([chamada("bloquear_tela")])
            self.ex([chamada("fone_bluetooth", conectar=True)])
            self.ex([chamada("fone_bluetooth", conectar=False)])
        self.assertEqual([c.args[0] for c in m.call_args_list],
                         ["bloquear", "fone_conectar", "fone_desconectar"])

    def test_argumentos_invalidos_nada_roda(self):
        invalidas = [chamada("nao_perturbe", ligado="true"), chamada("nao_perturbe", ligado=1),
                     chamada("nao_perturbe"), chamada("fone_bluetooth", conectar="sim"),
                     chamada("fone_bluetooth", conectar=None), chamada("midia", acao="apagar"),
                     chamada("midia", acao=["pausar"]), chamada("midia")]
        with mock.patch("jarvis_claps.llm.ferramentas.pc.executar") as mp, mock.patch("jarvis_claps.llm.ferramentas.midia.executar") as mm:
            for c in invalidas:
                r = self.ex([c])
                self.assertEqual(r[0][1], "Não entendi o pedido, senhor.", c)
        mp.assert_not_called()
        mm.assert_not_called()

    def test_pc_inativo_responde_que_nao_consegue(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["pc"]["ativo"] = False
        with mock.patch("jarvis_claps.llm.ferramentas.pc.executar") as m:
            r = self.ex([chamada("bloquear_tela")], cfg=cfg)
        self.assertEqual(r, [("bloquear_tela", "Não consigo fazer isso por aqui, senhor.")])
        m.assert_not_called()

    def test_negacao_nao_perturbe(self):
        with mock.patch("jarvis_claps.llm.ferramentas.pc.executar", return_value="ok") as m:
            r1 = self.ex([chamada("nao_perturbe", ligado=True)], "ativa o não perturbe")
            r2 = self.ex([chamada("nao_perturbe", ligado=True)], "ativa o não perturba")
            r3 = self.ex([chamada("nao_perturbe", ligado=True)], "ativa o não")  # STT truncado
            self.assertEqual((r1, r2, r3), ([("nao_perturbe", "ok")],) * 3)
            self.assertEqual(m.call_count, 3)
            r4 = self.ex([chamada("nao_perturbe", ligado=True)], "não ativa o não perturbe")
            r5 = self.ex([chamada("bloquear_tela")], "não bloqueia a tela")
        self.assertEqual(r4, [("nao_perturbe", "Certo, senhor.")])
        self.assertEqual(r5, [("bloquear_tela", "Certo, senhor.")])
        self.assertEqual(m.call_count, 3)

    def test_midia_acoes_e_negacao(self):
        with mock.patch("jarvis_claps.llm.ferramentas.midia.executar", return_value="Pausado.") as m:
            self.assertEqual(self.ex([chamada("midia", acao="pausar")], "pausa"),
                             [("midia", "Pausado.")])
            self.assertEqual(self.ex([chamada("midia", acao="pausar")], "não pausa"),
                             [("midia", "Certo, senhor.")])
            self.assertEqual(m.call_count, 1)
            self.ex([chamada("midia", acao="tocando")], "não sei o que está tocando")
            self.assertEqual(m.call_count, 2)  # só leitura: roda mesmo com negação
            m.assert_called_with("tocando")

    def test_midia_sem_pc_ativo_funciona(self):
        cfg = copy.deepcopy(CFG)
        cfg["pc"] = {"ativo": False}
        with mock.patch("jarvis_claps.llm.ferramentas.midia.executar", return_value="ok"):
            self.assertEqual(self.ex([chamada("midia", acao="proxima")], cfg=cfg), [("midia", "ok")])


    def test_subprocess_mockado_ate_o_fim(self):
        ok = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch("jarvis_claps.acoes.pc.shutil.which", return_value="/usr/bin/loginctl"), \
                mock.patch("jarvis_claps.acoes.pc.subprocess.run", return_value=ok) as run:
            r = self.ex([chamada("bloquear_tela")], "bloqueia a tela")
        self.assertEqual(r, [("bloquear_tela", "Tela bloqueada, senhor.")])
        self.assertEqual(run.call_args.args[0], ["/usr/bin/loginctl", "lock-session"])


class TestEnergia(unittest.TestCase):
    """energia NUNCA executa: só pergunta (via pedir_confirmacao) ou recusa."""

    def setUp(self):
        self.cfg = copy.deepcopy(CFG_PC)
        self.cfg["pc"] = {"ativo": True, "simular_desligar": False}
        self.pedidos = []
        pilha = contextlib.ExitStack()
        self.addCleanup(pilha.close)
        # Qualquer caminho que chegasse perto de desligar falha o teste.
        self.agendar = pilha.enter_context(mock.patch("jarvis_claps.acoes.pc.agendar_desligamento"))
        self.energia_real = pilha.enter_context(mock.patch("jarvis_claps.acoes.pc._executar_energia"))
        self.run = pilha.enter_context(mock.patch("jarvis_claps.acoes.pc.subprocess.run"))
        self.pc_exec = pilha.enter_context(mock.patch("jarvis_claps.acoes.pc.executar"))

    def tearDown(self):
        self.agendar.assert_not_called()
        self.energia_real.assert_not_called()
        self.run.assert_not_called()
        self.pc_exec.assert_not_called()

    def pedir(self, acao):
        self.pedidos.append(acao)
        return f"pergunta {acao}"

    def ex(self, chamadas, fala="desliga o notebook", cfg=None, callback=True):
        if callback:
            return ferramentas.executar(cfg or self.cfg, chamadas, fala, lambda c: None,
                                        pedir_confirmacao=self.pedir)
        return ferramentas.executar(cfg or self.cfg, chamadas, fala, lambda c: None)

    def test_definicao_so_com_pc_ativo(self):
        tools = {t["function"]["name"]: t["function"] for t in ferramentas.definicoes(CFG_PC)}
        self.assertIn("energia", ferramentas.NOMES)
        self.assertEqual(tools["energia"]["parameters"]["properties"]["acao"]["enum"],
                         ["desligar", "reiniciar"])
        self.assertEqual(tools["energia"]["parameters"]["required"], ["acao"])
        for pc_cfg in ({"ativo": False}, {}, {"ativo": "true"}):
            cfg = copy.deepcopy(CFG)
            cfg["pc"] = pc_cfg
            nomes = {t["function"]["name"] for t in ferramentas.definicoes(cfg)}
            self.assertNotIn("energia", nomes, pc_cfg)

    def test_sem_callback_nao_consegue(self):
        r = self.ex([chamada("energia", acao="desligar")], callback=False)
        self.assertEqual(r, [("energia", "Não consigo fazer isso por aqui, senhor.")])

    def test_com_callback_so_pergunta(self):
        self.assertEqual(self.ex([chamada("energia", acao="desligar")]),
                         [("energia", "pergunta desligar")])
        self.assertEqual(self.ex([chamada("energia", acao="reiniciar")], "reinicia o pc"),
                         [("energia", "pergunta reiniciar")])
        self.assertEqual(self.pedidos, ["desligar", "reiniciar"])

    def test_pc_inativo_nao_pergunta(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["pc"]["ativo"] = False
        r = self.ex([chamada("energia", acao="desligar")], cfg=cfg)
        self.assertEqual(r, [("energia", "Não consigo fazer isso por aqui, senhor.")])
        self.assertEqual(self.pedidos, [])

    def test_negacao_nao_pergunta(self):
        for fala in ("não desliga o pc", "nunca reinicia o notebook", "nem pensar em desligar"):
            with self.subTest(fala=fala):
                r = self.ex([chamada("energia", acao="desligar")], fala)
                self.assertEqual(r, [("energia", "Certo, senhor.")])
        self.assertEqual(self.pedidos, [])

    def test_argumento_invalido_nao_pergunta(self):
        for c in (chamada("energia", acao="hibernar"), chamada("energia"),
                  chamada("energia", acao=["desligar"]), chamada("energia", acao=True),
                  {"function": {"name": "energia", "arguments": "{x"}}):
            with self.subTest(c=c):
                self.assertEqual(self.ex([c])[0][1], "Não entendi o pedido, senhor.")
        self.assertEqual(self.pedidos, [])

    def test_junto_com_outra_chamada_nao_pergunta(self):
        # energia só sozinha: um "sim" depois não pode servir a dois pedidos misturados.
        with mock.patch("jarvis_claps.llm.ferramentas.midia.executar", return_value="Pausado.") as mm:
            r = self.ex([chamada("midia", acao="pausar"), chamada("energia", acao="desligar")],
                        "pausa a música e desliga o pc")
        self.assertEqual(r, [("midia", "Pausado."), ("energia", ferramentas.ENERGIA_SOZINHA)])
        mm.assert_called_once_with("pausar")
        r2 = self.ex([chamada("energia", acao="desligar"), chamada("energia", acao="reiniciar")])
        self.assertEqual(r2, [("energia", ferramentas.ENERGIA_SOZINHA)] * 2)
        self.assertEqual(self.pedidos, [])

    def test_chamadas_repetidas_contam_uma_vez(self):  # revisão F2, item 3
        dupla = [chamada("energia", acao="desligar"), chamada("energia", acao="desligar")]
        self.assertEqual(self.ex(dupla), [("energia", "pergunta desligar")])
        # mesmos argumentos em outra ordem/forma (dict x JSON) também são repetidos
        c_dict = {"function": {"name": "energia", "arguments": {"acao": "desligar"}}}
        self.assertEqual(self.ex([dupla[0], c_dict]), [("energia", "pergunta desligar")])
        self.assertEqual(self.pedidos, ["desligar", "desligar"])

    def test_energia_com_varias_chamadas_ate_o_limite(self):
        chamadas = [chamada("energia", acao="desligar")] + [chamada("estado_do_pc", item="disco")] * 3
        r = self.ex(chamadas)
        self.assertEqual(r[0], ("energia", ferramentas.ENERGIA_SOZINHA))
        self.assertEqual(self.pedidos, [])

    def test_codigo_nunca_agenda(self):
        fonte = (PASTA / "src" / "jarvis_claps" / "llm" / "ferramentas.py").read_text(encoding="utf-8")
        self.assertNotIn("agendar_desligamento", fonte)
        self.assertNotIn("_executar_energia", fonte)


if __name__ == "__main__":
    unittest.main()


AGORA = datetime(2026, 12, 1, 20, 0, 0, tzinfo=ZoneInfo("America/Manaus"))


class TestLembretesFerramentas(unittest.TestCase):
    """criar_lembrete / listar_lembretes / cancelar_lembrete: só com repositório."""

    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = lembretes.RepositorioLembretes(Path(self.tmp.name) / "l.db", max_pendentes=3)
        self.addCleanup(self.repo.fechar)
        self.cfg = copy.deepcopy(CFG)
        relogio = mock.patch.object(ferramentas, "agora_no_fuso", return_value=AGORA)
        relogio.start()
        self.addCleanup(relogio.stop)

    def ex(self, chamadas, fala="x", repo="padrao"):
        repo = self.repo if repo == "padrao" else repo
        return ferramentas.executar(self.cfg, chamadas, fala, lambda c: None, repo_lembretes=repo)

    def test_definicoes_so_com_repositorio(self):
        sem = {t["function"]["name"] for t in ferramentas.definicoes(self.cfg)}
        com = {t["function"]["name"]
               for t in ferramentas.definicoes(self.cfg, repo_lembretes=self.repo)}
        self.assertEqual(sem & set(ferramentas.NOMES_LEMBRETE), set())
        self.assertEqual(com & set(ferramentas.NOMES_LEMBRETE), set(ferramentas.NOMES_LEMBRETE))
        self.assertEqual(set(ferramentas.NOMES_LEMBRETE),
                         {"criar_lembrete", "listar_lembretes", "cancelar_lembrete"})
        desc = next(t for t in ferramentas.definicoes(self.cfg, repo_lembretes=self.repo)
                    if t["function"]["name"] == "criar_lembrete")["function"]
        self.assertIn("AAAA-MM-DDTHH:MM", desc["description"])

    def test_criar_valido_grava_e_confirma_sem_texto(self):
        r = self.ex([chamada("criar_lembrete", texto="jogo do Barcelona",
                             quando="2026-12-02T03:25")])
        self.assertEqual(r, [("criar_lembrete", "Lembrete para amanhã às 3h25, senhor.")])
        (item,) = self.repo.listar_pendentes()
        self.assertEqual(item.texto, "jogo do Barcelona")
        self.assertEqual(item.tipo, "lembrete")
        esperado = datetime(2026, 12, 2, 3, 25, tzinfo=ZoneInfo("America/Manaus")).timestamp()
        self.assertEqual(item.quando, esperado)

    def test_criar_hoje_mais_tarde(self):
        r = self.ex([chamada("criar_lembrete", texto="ligar", quando="2026-12-01T22:00")])
        self.assertEqual(r[0][1], "Lembrete para as 22h, senhor.")

    def test_criar_com_minutos(self):
        r = self.ex([chamada("criar_lembrete", texto="tirar o pão", minutos=30)])
        self.assertEqual(r[0][1], "Lembrete para as 20h30, senhor.")
        self.assertEqual(self.repo.listar_pendentes()[0].quando, (AGORA + timedelta(minutes=30)).timestamp())

    def test_quando_e_minutos_exatamente_um(self):
        for args in ({"texto": "a"},
                     {"texto": "a", "quando": "2026-12-02T03:25", "minutos": 5}):
            with self.subTest(args=args):
                r = self.ex([chamada("criar_lembrete", **args)])
                self.assertEqual(r, [("criar_lembrete", "Não entendi o pedido, senhor.")])
        self.assertEqual(self.repo.listar_pendentes(), [])

    def test_minutos_fora_do_intervalo(self):
        for m in (0, -1, 10081, True, "5", 2.5):
            with self.subTest(m=m):
                r = self.ex([chamada("criar_lembrete", texto="a", minutos=m)])
                self.assertEqual(r[0][1], "Não entendi o pedido, senhor.")
        self.assertEqual(self.repo.listar_pendentes(), [])

    def test_iso_invalido(self):
        for q in ("amanhã às 3h", "2026-12-02", "2026-12-02 03:25", "2026-12-02T03:25:00",
                  "2026-13-02T03:25", "2026-02-30T03:25", "2026-12-02T25:00", "", None, 7,
                  "2026-12-02T03:25Z", " 2026-12-02T03:25"):
            with self.subTest(q=q):
                r = self.ex([chamada("criar_lembrete", texto="a", quando=q)])
                self.assertEqual(r[0][1], "Não entendi o pedido, senhor.")
        self.assertEqual(self.repo.listar_pendentes(), [])

    def test_passado_nao_grava(self):
        r = self.ex([chamada("criar_lembrete", texto="a", quando="2026-12-01T10:00")])
        self.assertEqual(r, [("criar_lembrete", "Esse horário já passou, senhor.")])
        self.assertEqual(self.repo.listar_pendentes(), [])

    def test_tolerancia_de_um_minuto(self):
        r = self.ex([chamada("criar_lembrete", texto="a", quando="2026-12-01T19:59")])
        self.assertTrue(r[0][1].startswith("Lembrete para"), r)
        r = self.ex([chamada("criar_lembrete", texto="b", quando="2026-12-01T19:58")])
        self.assertEqual(r[0][1], "Esse horário já passou, senhor.")

    def test_alem_de_366_dias(self):
        r = self.ex([chamada("criar_lembrete", texto="a", quando="2027-12-03T20:00")])
        self.assertEqual(r[0][1], "Só marco lembretes de até um ano, senhor.")
        ok = self.ex([chamada("criar_lembrete", texto="a", quando="2027-11-30T20:00")])
        self.assertTrue(ok[0][1].startswith("Lembrete para"), ok)

    def test_texto_invalido(self):
        for t in ("", "   ", "x" * 121, "linha1\nlinha2", "a\rb", None, 5):
            with self.subTest(t=t):
                r = self.ex([chamada("criar_lembrete", texto=t, quando="2026-12-02T03:25")])
                self.assertEqual(r[0][1], "Não entendi o pedido, senhor.")
        self.assertEqual(self.repo.listar_pendentes(), [])
        r = self.ex([chamada("criar_lembrete", texto="x" * 120, quando="2026-12-02T03:25")])
        self.assertTrue(r[0][1].startswith("Lembrete para"))

    def test_sem_repositorio(self):
        for c in (chamada("criar_lembrete", texto="a", quando="2026-12-02T03:25"),
                  chamada("listar_lembretes"), chamada("cancelar_lembrete")):
            r = self.ex([c], repo=None)
            self.assertEqual(r, [(c["function"]["name"], ferramentas.NAO_CONSIGO)])

    def test_negacao_bloqueia_criar_e_cancelar_mas_nao_listar(self):
        self.repo.adicionar(AGORA.timestamp() + 3600, "ligar")
        fala = "não me lembra de nada"
        r = self.ex([chamada("criar_lembrete", texto="a", quando="2026-12-02T03:25")], fala)
        self.assertEqual(r, [("criar_lembrete", "Certo, senhor.")])
        r = self.ex([chamada("cancelar_lembrete")], fala)
        self.assertEqual(r, [("cancelar_lembrete", "Certo, senhor.")])
        self.assertEqual(len(self.repo.listar_pendentes()), 1)
        r = self.ex([chamada("listar_lembretes")], fala)
        self.assertTrue(r[0][1].startswith("Você tem 1 lembrete"), r)

    def test_listar(self):
        self.assertEqual(self.ex([chamada("listar_lembretes")])[0][1],
                         "Você não tem nenhum lembrete pendente, senhor.")
        self.repo.adicionar(datetime(2026, 12, 2, 3, 25, tzinfo=AGORA.tzinfo).timestamp(), "jogo")
        r = self.ex([chamada("listar_lembretes")])
        self.assertEqual(r, [("listar_lembretes",
                              "Você tem 1 lembrete, senhor: amanhã às 3h25, jogo.")])

    def test_cancelar_o_ultimo(self):
        self.assertEqual(self.ex([chamada("cancelar_lembrete")])[0][1],
                         "Não há lembretes pendentes para cancelar, senhor.")
        self.repo.adicionar(AGORA.timestamp() + 60, "primeiro")
        self.repo.adicionar(AGORA.timestamp() + 120, "segundo")
        r = self.ex([chamada("cancelar_lembrete")])
        self.assertEqual(r, [("cancelar_lembrete", "Lembrete cancelado, senhor.")])
        self.assertEqual([x.texto for x in self.repo.listar_pendentes()], ["primeiro"])

    def test_nao_ha_ferramenta_de_cancelar_todos(self):
        self.assertNotIn("cancelar_lembretes", ferramentas.NOMES)
        r = self.ex([chamada("cancelar_lembretes")])
        self.assertEqual(r[0][0], "desconhecida")

    def test_limite(self):
        for i in range(3):
            self.repo.adicionar(AGORA.timestamp() + 60 * (i + 1), f"t{i}")
        r = self.ex([chamada("criar_lembrete", texto="a", quando="2026-12-02T03:25")])
        self.assertEqual(r, [("criar_lembrete",
                              "Você já atingiu o limite de lembretes pendentes, senhor.")])

    def test_erro_nao_imprime_texto_do_lembrete(self):
        saida = __import__("io").StringIO()
        with contextlib.redirect_stdout(saida):
            self.ex([chamada("criar_lembrete", texto="segredo do João", quando="amanhã")])
        self.assertNotIn("João", saida.getvalue())
