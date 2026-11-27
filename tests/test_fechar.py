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
sys.path.insert(0, str(PASTA))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import claps  # noqa: E402
import memoria_fatos  # noqa: E402
import sessao  # noqa: E402
from sessao import (Comando, carregar_comandos, escopos_ativos, executar_comando,  # noqa: E402
                    fechar_escopos, limpar_escopos, pedido_fechar)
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
              mock.patch.object(sessao.shutil, "which", side_effect=which_falso),
              mock.patch.object(sessao.subprocess, "Popen") as m_popen):
            executar_comando(cmd_fechavel)
            argv_f = m_popen.call_args.args[0]
            self.assertEqual(argv_f[:5], ["systemd-run", "--user", "--scope", "--quiet", "--collect"])
            self.assertRegex(argv_f[5], r"^--unit=jarvis-app-calculadora-\d+-1$")
            unit_1 = argv_f[5].split("=", 1)[1]
            self.assertEqual(argv_f[6:], ["--", "/usr/bin/gnome-calculator"])
            self.assertEqual(sessao._ESCOPOS, {"calculadora": [unit_1]})

            # 2) No serviço + fechar=False -> systemd-run SEM --unit e sem registro
            executar_comando(cmd_normal)
            argv_n = m_popen.call_args.args[0]
            self.assertFalse(any(a.startswith("--unit=") for a in argv_n))
            self.assertNotIn("terminal", sessao._ESCOPOS)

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
              mock.patch.object(sessao.shutil, "which", side_effect=which_falso),
              mock.patch.object(sessao.subprocess, "Popen") as m_popen):
            executar_comando(cmd_fechavel)
            self.assertEqual(m_popen.call_args.args[0], ["/usr/bin/gnome-calculator"])
            self.assertEqual(sessao._ESCOPOS, {})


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
        sessao._ESCOPOS["vscode"] = ["jarvis-app-vscode-1", "jarvis-app-vscode-2"]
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

        with (mock.patch.object(sessao.shutil, "which", return_value="/usr/bin/systemctl"),
              mock.patch.object(sessao.subprocess, "run", side_effect=run_falso) as m_run):
            self.assertEqual(escopos_ativos("vscode"), ["jarvis-app-vscode-2"])
            self.assertTrue(fechar_escopos("vscode"))
            self.assertEqual(
                m_run.call_args.args[0],
                ["/usr/bin/systemctl", "--user", "stop", "--no-block", "jarvis-app-vscode-2.scope"],
            )
            # Com --no-block, a unidade permanece no registro caso a parada falhe depois...
            self.assertEqual(sessao._ESCOPOS.get("vscode"), ["jarvis-app-vscode-2"])
            self.assertEqual(escopos_ativos("vscode"), ["jarvis-app-vscode-2"])
            # ...e é removida assim que o systemd confirmar que o escopo ficou inativo.
            estado_2[0] = "inactive"
            self.assertEqual(escopos_ativos("vscode"), [])
            self.assertNotIn("vscode", sessao._ESCOPOS)

    def test_timeout_em_is_active_mantem_unidade_no_registro(self):
        sessao._ESCOPOS["vscode"] = ["jarvis-app-vscode-999-1"]
        with (mock.patch.object(sessao.shutil, "which", return_value="/usr/bin/systemctl"),
              mock.patch.object(sessao.subprocess, "run",
                                side_effect=subprocess.TimeoutExpired("systemctl", 2))):
            self.assertEqual(escopos_ativos("vscode"), [])
        # A unidade não pode ser descartada do registro após erro transitório/timeout.
        self.assertEqual(sessao._ESCOPOS.get("vscode"), ["jarvis-app-vscode-999-1"])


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

        with (mock.patch.object(claps, "em_servico", return_value=True),
              mock.patch.object(claps, "escopos_ativos", side_effect=fake_ativos),
              mock.patch.object(claps, "fechar_escopos", side_effect=fake_fechar)):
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

        with mock.patch.object(claps, "em_servico", return_value=False):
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


if __name__ == "__main__":
    unittest.main()
