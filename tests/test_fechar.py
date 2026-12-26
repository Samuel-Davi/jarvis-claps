"""Fechar apps abertos pelo Jarvis (Bloco 4): escopos systemd, lista `fechar = true` e confirmação.
Nenhum app real é aberto ou fechado: `Popen`, `subprocess.run` e `INVOCATION_ID` são simulados.

Rodar: .venv/bin/python -I -m unittest discover -s tests -p "test_fechar.py" -v
"""

import copy
import os
import re
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps import cli as claps  # noqa: E402
from microfone_falso import trocar  # noqa: E402
from jarvis_claps.llm import memoria_fatos  # noqa: E402
from jarvis_claps.acoes import midia  # noqa: E402
from jarvis_claps.sessao import regras  # noqa: E402
from jarvis_claps.sessao.regras import (Comando, carregar_comandos, escopos_ativos, executar_comando,  # noqa: E402
                                        fechar_escopos, limpar_escopos, pedido_fechar, pedido_fechar_aba, url_comando)
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402


class TestConfigEArgvEscopo(unittest.TestCase):
    def setUp(self):
        limpar_escopos()

    def tearDown(self):
        limpar_escopos()

    def test_config_lista_fechaveis(self):
        cmds = carregar_comandos(CFG)
        por_nome = {c.nome: c for c in cmds.values()}
        for nome in ("calculadora", "vscode", "projeto"):
            self.assertTrue(por_nome[nome].fechar, nome)
        for nome in ("terminal", "chrome", "arquivos", "github", "disney"):
            self.assertFalse(por_nome[nome].fechar, nome)

        with self.assertRaises(ValueError):
            carregar_comandos({"comandos": {
                "x": {"frases": ["abrir x"], "cmd": ["true"], "fechar": "sim"}
            }})

    def test_argv_com_unit_so_no_servico_e_so_com_fechar(self):
        cmd_fechavel = Comando("calculadora", ("gnome-calculator",), "Abrindo a calculadora, senhor.", fechar=True)
        cmd_normal = Comando("terminal", ("ptyxis",), "Abrindo o terminal, senhor.", fechar=False)

        def which_falso(prog):
            return f"/usr/bin/{prog}"

        # 1) No serviço + fechar=True -> recebe --unit=jarvis-app-calculadora-<ns>-1 e registra escopo
        with (mock.patch.dict(os.environ, {"INVOCATION_ID": "abc123"}, clear=False),
              mock.patch.object(regras.shutil, "which", side_effect=which_falso),
              mock.patch.object(regras.subprocess, "Popen") as m_popen):
            executar_comando(cmd_fechavel)
            argv_f = m_popen.call_args.args[0]
            self.assertEqual(argv_f[:5], ["systemd-run", "--user", "--scope", "--quiet", "--collect"])
            self.assertRegex(argv_f[5], r"^--unit=jarvis-app-calculadora-\d+-1$")
            unit_1 = argv_f[5].split("=", 1)[1]
            self.assertEqual(argv_f[6:], ["--", "/usr/bin/gnome-calculator"])
            self.assertEqual(regras._ESCOPOS, {"calculadora": [unit_1]})

            # 2) No serviço + fechar=False -> systemd-run SEM --unit e sem registro
            executar_comando(cmd_normal)
            argv_n = m_popen.call_args.args[0]
            self.assertFalse(any(a.startswith("--unit=") for a in argv_n))
            self.assertNotIn("terminal", regras._ESCOPOS)

            # 3) Após reiniciar (limpar_escopos zera contador), o nome NÃO colide com o anterior
            limpar_escopos()
            executar_comando(cmd_fechavel)
            unit_apos_restart = m_popen.call_args.args[0][5].split("=", 1)[1]
            self.assertRegex(unit_apos_restart, r"^jarvis-app-calculadora-\d+-1$")
            self.assertNotEqual(unit_apos_restart, unit_1)

        # 3) Fora do serviço + fechar=True -> sem systemd-run, sem --unit, sem registro
        limpar_escopos()
        env_sem = {k: v for k, v in os.environ.items() if k != "INVOCATION_ID"}
        with (mock.patch.dict(os.environ, env_sem, clear=True),
              mock.patch.object(regras.shutil, "which", side_effect=which_falso),
              mock.patch.object(regras.subprocess, "Popen") as m_popen):
            executar_comando(cmd_fechavel)
            self.assertEqual(m_popen.call_args.args[0], ["/usr/bin/gnome-calculator"])
            self.assertEqual(regras._ESCOPOS, {})


class TestPedidoFechar(unittest.TestCase):
    cmds = carregar_comandos(CFG)

    def test_reconhece_frases_com_verbo_fechar(self):
        casos = {
            "fecha o VS Code": "vscode",
            "Jarvis, feche a calculadora, por favor": "calculadora",
            "pode fechar o projeto do Jarvis": "projeto",
            "fecha o terminal": "terminal",
            "fecha o Chrome": "chrome",
        }
        for frase, esperado in casos.items():
            cmd = pedido_fechar(self.cmds, frase)
            self.assertIsNotNone(cmd, frase)
            self.assertEqual(cmd.nome, esperado, frase)

    def test_negacoes_e_encerra_nao_disparam(self):
        for frase in (
            "não fecha o VS Code",
            "Jarvis, nunca feche a calculadora",
            "nem fecha o projeto do Jarvis",
            "fecha o VS Code não",
            "encerra o VS Code",
            "encerra a calculadora",
            "como fechar o VS Code?",
            "abre o VS Code",
            "fecha a janela",
        ):
            self.assertIsNone(pedido_fechar(self.cmds, frase), frase)


class TestEscoposSystemctl(unittest.TestCase):
    def setUp(self):
        limpar_escopos()

    def tearDown(self):
        limpar_escopos()

    def test_escopos_ativos_e_fechar_escopos(self):
        regras._ESCOPOS["vscode"] = ["jarvis-app-vscode-1", "jarvis-app-vscode-2"]
        estado_2 = ["active"]

        def run_falso(argv, **_kw):
            if argv[2] == "is-active":
                if argv[3] == "jarvis-app-vscode-2.scope":
                    ativo = estado_2[0] == "active"
                    return subprocess.CompletedProcess(
                        argv, 0 if ativo else 3, f"{estado_2[0]}\n", ""
                    )
                return subprocess.CompletedProcess(argv, 3, "inactive\n", "")
            if argv[2] == "stop":
                return subprocess.CompletedProcess(argv, 0, "", "")
            raise AssertionError(argv)

        with (mock.patch.object(regras.shutil, "which", return_value="/usr/bin/systemctl"),
              mock.patch.object(regras.subprocess, "run", side_effect=run_falso) as m_run):
            self.assertEqual(escopos_ativos("vscode"), ["jarvis-app-vscode-2"])
            self.assertTrue(fechar_escopos("vscode"))
            self.assertEqual(
                m_run.call_args.args[0],
                ["/usr/bin/systemctl", "--user", "stop", "--no-block", "jarvis-app-vscode-2.scope"],
            )
            # Com --no-block, a unidade permanece no registro caso a parada falhe depois...
            self.assertEqual(regras._ESCOPOS.get("vscode"), ["jarvis-app-vscode-2"])
            self.assertEqual(escopos_ativos("vscode"), ["jarvis-app-vscode-2"])
            # ...e é removida assim que o systemd confirmar que o escopo ficou inativo.
            estado_2[0] = "inactive"
            self.assertEqual(escopos_ativos("vscode"), [])
            self.assertNotIn("vscode", regras._ESCOPOS)

    def test_timeout_em_is_active_mantem_unidade_no_registro(self):
        regras._ESCOPOS["vscode"] = ["jarvis-app-vscode-999-1"]
        with (mock.patch.object(regras.shutil, "which", return_value="/usr/bin/systemctl"),
              mock.patch.object(regras.subprocess, "run",
                                side_effect=subprocess.TimeoutExpired("systemctl", 2))):
            self.assertEqual(escopos_ativos("vscode"), [])
        # A unidade não pode ser descartada do registro após erro transitório/timeout.
        self.assertEqual(regras._ESCOPOS.get("vscode"), ["jarvis-app-vscode-999-1"])


class TestFluxoFecharNaSessao(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        limpar_escopos()
        self.cfg = copy.deepcopy(CFG)

    def tearDown(self):
        limpar_escopos()

    def _rodar_no_servico(self, falas, ativos_por_nome=None):
        ativos = set(ativos_por_nome or ())
        parados = []

        def fake_ativos(nome):
            return [f"jarvis-app-{nome}-1"] if nome in ativos else []

        def fake_fechar(nome):
            if nome in ativos:
                parados.append(f"jarvis-app-{nome}-1.scope")
                ativos.discard(nome)
                return True
            return False

        with (trocar("em_servico", return_value=True),
              trocar("escopos_ativos", side_effect=fake_ativos),
              trocar("fechar_escopos", side_effect=fake_fechar)):
            saida, executados, ao_llm = rodar_sessao(self.cfg, falas)
        return saida, executados, ao_llm, parados

    def test_fluxo_confirmar_sim_e_pode_fechar(self):
        saida, _, ao_llm, parados = self._rodar_no_servico(
            ["fecha o VS Code", "sim", "fecha a calculadora", "pode fechar", "tchau"],
            ativos_por_nome={"vscode", "calculadora"},
        )
        self.assertEqual(ao_llm, [])
        self.assertEqual(parados, ["jarvis-app-vscode-1.scope", "jarvis-app-calculadora-1.scope"])
        self.assertIn("Isso fecha o VS Code inteiro, inclusive outras janelas. Confirma, senhor?", saida)
        self.assertIn("Jarvis: Fechando o VS Code, senhor.", saida)
        self.assertIn("Isso fecha a calculadora inteira, inclusive outras janelas. Confirma, senhor?", saida)
        self.assertIn("Jarvis: Fechando a calculadora, senhor.", saida)

    def test_fluxo_cancelar_com_nao(self):
        saida, _, ao_llm, parados = self._rodar_no_servico(
            ["fecha o VS Code", "não", "tchau"],
            ativos_por_nome={"vscode"},
        )
        self.assertEqual(ao_llm, [])
        self.assertEqual(parados, [])
        self.assertIn("turno: fechar vscode pendente", saida)
        self.assertIn("turno: fechar vscode cancelado", saida)
        self.assertIn("Jarvis: Certo, não fechei, senhor.", saida)

    def test_fluxo_mudou_de_assunto_cancela_e_atende_novo_pedido(self):
        saida, _, ao_llm, parados = self._rodar_no_servico(
            ["fecha o VS Code", "que horas são?", "sim", "tchau"],
            ativos_por_nome={"vscode"},
        )
        # Mudou de assunto cancelou a pendência: "sim" depois vai ao LLM e NÃO fecha nada.
        self.assertEqual(parados, [])
        self.assertEqual(ao_llm, ["sim"])
        self.assertIn("turno: hora", saida)

    def test_recusado_inativo_e_fora_do_servico(self):
        saida, _, ao_llm, parados = self._rodar_no_servico(
            ["fecha o terminal", "fecha o Chrome", "fecha a calculadora", "tchau"],
            ativos_por_nome=set(),
        )
        self.assertEqual((ao_llm, parados), ([], []))
        self.assertIn("Jarvis: Esse eu não fecho por voz, senhor.", saida)
        self.assertIn("Jarvis: Não fui eu que abri a calculadora, ou ele já foi fechado, senhor.", saida)

        with trocar("em_servico", return_value=False):
            saida_fora, _, ao_llm_fora = rodar_sessao(self.cfg, ["fecha a calculadora", "tchau"])
        self.assertEqual(ao_llm_fora, [])
        self.assertIn("Jarvis: Só consigo fechar rodando como serviço, senhor.", saida_fora)

    def test_parar_descarta_fechamento_pendente(self):
        saida, _, ao_llm, parados = self._rodar_no_servico(
            ["fecha o VS Code", "para", "sim", "tchau"],
            ativos_por_nome={"vscode"},
        )
        self.assertEqual(parados, [])
        self.assertEqual(ao_llm, ["sim"])
        self.assertIn("turno: fechar pendente descartado", saida)

    def test_vocabulario_confirmacao_nao_cruza_com_memoria(self):
        # Verbos de fechar nunca confirmam memória (nem após "sim")
        for frase in (
            "fecha", "pode fechar", "pode fechar o vscode", "pode fechar a porta",
            "sim, fecha o vscode", "sim fecha",
        ):
            self.assertIsNone(memoria_fatos.resposta_confirmacao(frase), frase)
        # Verbos de memória nunca confirmam fechar app (nem após "sim")
        verbos_f = frozenset({"fechar", "fecha", "feche"})
        for frase in (
            "guarda", "salva", "apaga", "pode guardar", "pode apagar",
            "sim guarda", "sim, pode salvar",
        ):
            self.assertIsNone(memoria_fatos.resposta_confirmacao(frase, verbos=verbos_f), frase)
        self.assertIs(memoria_fatos.resposta_confirmacao("não fecha", verbos=verbos_f), False)
        for frase_ok in ("sim", "sim, claro", "sim, pode", "pode fechar", "sim, pode fechar", "sim, fecha o vscode"):
            self.assertIs(memoria_fatos.resposta_confirmacao(frase_ok, verbos=verbos_f), True, frase_ok)

        # Fluxo na sessão: com memória pendente, "pode fechar o VS Code" descarta memória e pede fechar
        with tempfile.TemporaryDirectory() as tmp:
            cfg = copy.deepcopy(self.cfg)
            cfg["memoria"] = {
                "ativo": True, "arquivo": str(Path(tmp) / "m.jsonl"),
                "max_fatos": 100, "max_no_prompt": 10, "confirmar": True,
            }
            self.cfg = cfg
            saida, _, _, parados = self._rodar_no_servico(
                ["lembra que eu gosto de chá", "pode fechar o VS Code", "guarda", "tchau"],
                ativos_por_nome={"vscode"},
            )
            # Memória NÃO foi gravada e VS Code NÃO foi fechado por "guarda".
            self.assertEqual(memoria_fatos.RepositorioFatos(Path(tmp) / "m.jsonl").listar(), [])
            self.assertEqual(parados, [])
            self.assertIn("turno: fechar vscode pendente", saida)


class TestFecharAbasChrome(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)

    def test_url_comando_e_pedido_fechar_aba(self):
        self.assertEqual(
            url_comando(Comando("github", ("xdg-open", "https://github.com/u"), "Abrindo.")),
            "https://github.com/u",
        )
        self.assertIsNone(url_comando(Comando("vscode", ("code",), "Abrindo.")))
        self.assertIsNone(url_comando(Comando("chrome", ("google-chrome",), "Abrindo.")))
        self.assertIsNone(url_comando(Comando("evil", ("xdg-open", "javascript:alert(1)"), "x")))

        # "fecha a aba do GitHub" / "fecha a aba da Disney Plus" também casam em pedido_fechar
        cmds = carregar_comandos(CFG)
        self.assertEqual(pedido_fechar(cmds, "fecha a aba do GitHub").nome, "github")
        self.assertEqual(pedido_fechar(cmds, "fecha a aba da Disney Plus").nome, "disney")

        casos = {
            "fecha a aba": ("_ultima", "a última aba"),
            "Jarvis, fecha essa aba, por favor": ("_ultima", "a última aba"),
            "pode fechar a última aba": ("_ultima", "a última aba"),
            "fecha a pesquisa": ("pesquisa", "a pesquisa"),
            "fecha a aba de pesquisa": ("pesquisa", "a pesquisa"),
            "fecha o YouTube Music": ("youtube_music", "o YouTube Music"),
            "fecha a aba da música": ("youtube_music", "o YouTube Music"),
            "fecha as abas que você abriu": ("_todas", "as abas que eu abri"),
        }
        for frase, esperado in casos.items():
            self.assertEqual(pedido_fechar_aba(frase), esperado, frase)

        for ignorar in (
            "não fecha a aba",
            "nunca feche a pesquisa",
            "como fechar a aba?",
            "fecha a janela",
            "fecha a porta",
            "encerra a aba",
        ):
            self.assertIsNone(pedido_fechar_aba(ignorar), ignorar)

    def test_sessao_abre_e_fecha_abas_pela_extensao(self):
        class PonteFalsa:
            def __init__(self):
                self.abas: list[tuple[str, int, str]] = []
                self.prox = 10
                self.fechadas: list[list[int]] = []

            def conectada(self) -> bool:
                return True

            def abrir_url(self, url: str, chave: str = "aba", rotulo: str = "") -> bool:
                self.prox += 1
                self.abas.append((chave, self.prox, rotulo or chave))
                return True

            def abas_ativas(self, chave: str) -> list[tuple[int, str]]:
                if chave == "_todas":
                    return [(tid, rot) for _, tid, rot in self.abas]
                if chave == "_ultima":
                    return [(self.abas[-1][1], self.abas[-1][2])] if self.abas else []
                return [(tid, rot) for k, tid, rot in self.abas if k == chave]

            def fechar_abas_ids(self, tab_ids) -> bool:
                alvos = [tid for tid in tab_ids if any(t[1] == tid for t in self.abas)]
                if not alvos:
                    return False
                self.fechadas.append(alvos)
                self.abas = [t for t in self.abas if t[1] not in alvos]
                return True

        ponte = PonteFalsa()
        with mock.patch.object(midia, "ponte_ativa", return_value=ponte):
            saida, executados, ao_llm = rodar_sessao(
                self.cfg,
                [
                    "abre meu GitHub",
                    "fecha a aba do GitHub",
                    "sim",
                    "pesquisa receita de bolo",
                    "fecha a pesquisa",
                    "não",
                    "fecha a última aba",
                    "pode fechar",
                    "fecha o Disney Plus",
                    "tchau",
                ],
            )
        self.assertEqual(ao_llm, [])
        self.assertEqual(executados, [])  # abriu tudo pela extensão, sem xdg-open
        self.assertEqual(ponte.fechadas, [[11], [12]])
        self.assertEqual(ponte.abas, [])
        self.assertIn("Jarvis: Fecho seu GitHub no Chrome, senhor?", saida)
        self.assertIn("Jarvis: Fechando seu GitHub, senhor.", saida)
        # "fecha a última aba" nomeia a aba real ("a pesquisa") na pergunta e no fechamento
        self.assertEqual(saida.count("Jarvis: Fecho a pesquisa no Chrome, senhor?"), 2)
        self.assertIn("Jarvis: Certo, não fechei, senhor.", saida)
        self.assertIn("Jarvis: Fechando a pesquisa, senhor.", saida)
        self.assertIn("Não fui eu que abri a Disney Plus, ou a aba já foi fechada, senhor.", saida)

    def test_ultima_aba_fixa_alvo_na_confirmacao(self):
        class PonteComInjecao:
            def __init__(self):
                self.abas: list[tuple[str, int, str]] = [("github", 21, "seu GitHub")]
                self.fechadas: list[list[int]] = []

            def conectada(self) -> bool:
                return True

            def abas_ativas(self, chave: str) -> list[tuple[int, str]]:
                # Simula outra aba abrindo logo depois de perguntar "fecha a última aba"
                res = [(self.abas[-1][1], self.abas[-1][2])] if self.abas else []
                if len(self.abas) == 1:
                    self.abas.append(("pesquisa", 22, "a pesquisa"))
                return res

            def fechar_abas_ids(self, tab_ids) -> bool:
                alvos = list(tab_ids)
                self.fechadas.append(alvos)
                self.abas = [t for t in self.abas if t[1] not in alvos]
                return bool(alvos)

        ponte = PonteComInjecao()
        with mock.patch.object(midia, "ponte_ativa", return_value=ponte):
            saida, _, ao_llm = rodar_sessao(self.cfg, ["fecha a última aba", "sim", "tchau"])
        self.assertEqual(ao_llm, [])
        # Mesmo com a aba 22 entrando antes do "sim", fecha SOMENTE a aba 21 confirmada.
        self.assertEqual(ponte.fechadas, [[21]])
        self.assertEqual([t[1] for t in ponte.abas], [22])
        self.assertIn("Jarvis: Fecho seu GitHub no Chrome, senhor?", saida)
        self.assertIn("Jarvis: Fechando seu GitHub, senhor.", saida)

    def test_sessao_sem_extensao_faz_fallback_ao_abrir_e_avisa_ao_fechar(self):
        with mock.patch.object(midia, "ponte_ativa", return_value=None):
            saida, executados, ao_llm = rodar_sessao(
                self.cfg,
                ["abre meu GitHub", "fecha meu GitHub", "fecha a aba", "tchau"],
            )
        self.assertEqual(ao_llm, [])
        self.assertEqual([c.nome for c in executados], ["github"])
        self.assertEqual(
            saida.count("A extensão do Chrome não está conectada para fechar abas, senhor."),
            2,
        )

    def test_url_muito_longa_na_ponte_cai_no_fallback_sem_falhar(self):
        class PonteRejeitaLonga:
            def abrir_url(self, url: str, chave: str = "aba", rotulo: str = "") -> bool:
                raise ValueError("URL inválida")

        cfg = copy.deepcopy(self.cfg)
        url_longa = "https://exemplo.com/" + "a" * 2100
        cfg["comandos"]["longo"] = {
            "frases": ["abrir link longo"],
            "cmd": ["xdg-open", url_longa],
            "resposta": "Abrindo o link longo, senhor.",
        }
        with mock.patch.object(midia, "ponte_ativa", return_value=PonteRejeitaLonga()):
            saida, executados, ao_llm = rodar_sessao(cfg, ["abre link longo", "tchau"])
        self.assertEqual(ao_llm, [])
        self.assertEqual([c.nome for c in executados], ["longo"])
        self.assertIn("Jarvis: Abrindo o link longo, senhor.", saida)


if __name__ == "__main__":
    unittest.main()
