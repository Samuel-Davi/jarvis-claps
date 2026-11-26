"""Controle de mídia via playerctl (midia.py), sem players reais nem microfone.

Rodar: .venv/bin/python -I -m unittest discover -s tests -p "test_midia.py" -v
"""

import copy
import subprocess
import sys
import unittest
import warnings
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import acoes  # noqa: E402
import midia  # noqa: E402
from sessao import eh_encerramento, eh_parar  # noqa: E402
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402


class TestIntencao(unittest.TestCase):
    def test_frases_por_acao(self):
        casos = {
            "pausar": (
                "pausa",
                "pausa a música",
                "Jarvis, pausa o vídeo, por favor",
                "pause a música aí",
                "para a música",
                "para de tocar",
                "dá pausa",
            ),
            "continuar": (
                "continua a música",
                "continua tocando",
                "despausa",
                "Jarvis, despausa o vídeo",
                "volta a tocar",
                "tira da pausa",
                "dá play",
                "play",
                "toca",
            ),
            "proxima": (
                "próxima",
                "próxima música",
                "Jarvis, pula essa",
                "pula a música",
                "troca de música",
            ),
            "anterior": (
                "música anterior",
                "volta a música",
                "volta a música anterior",
                "Jarvis, volta uma música, por favor",
                "faixa anterior",
            ),
            "tocando": (
                "o que está tocando?",
                "o que tá tocando agora?",
                "Jarvis, me diz o que está tocando",
                "que música é essa?",
                "qual o nome da música?",
            ),
        }
        for acao, frases in casos.items():
            for frase in frases:
                self.assertEqual(midia.intencao(frase), acao, frase)

    def test_negacoes_bloqueiam(self):
        for frase in (
            "não pausa a música",
            "nunca pausa o vídeo",
            "nem continua a música",
            "não pula essa",
            "Jarvis, não volta a música",
            "não me diz o que está tocando",
        ):
            self.assertIsNone(midia.intencao(frase), frase)

    def test_para_espera_e_pode_parar_nao_viram_midia(self):
        for frase in ("para", "Para!", "Jarvis, para", "espera", "espera aí"):
            self.assertIsNone(midia.intencao(frase), frase)
            self.assertTrue(eh_parar(frase), frase)
        self.assertIsNone(midia.intencao("pode parar"))
        self.assertTrue(eh_encerramento(CFG, "pode parar"))

    def test_frases_parecidas_nao_disparam(self):
        for frase in (
            "continua",
            "pode continuar",
            "pula",
            "toca uma música do Queen",
            "qual a próxima aula?",
            "como pausar a música no Linux?",
            "continua a explicação",
            "volta para palmas",
            "o que eu tenho hoje?",
            "abre o Spotify",
        ):
            self.assertIsNone(midia.intencao(frase), frase)


class TestExecutar(unittest.TestCase):
    def _res(self, returncode=0, stdout="", stderr=""):
        return subprocess.CompletedProcess(
            args=["/usr/bin/playerctl"], returncode=returncode, stdout=stdout, stderr=stderr
        )

    def test_acoes_basicas_sucesso(self):
        with (mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"),
              mock.patch.object(midia.subprocess, "run", return_value=self._res()) as m_run):
            self.assertEqual(midia.executar("pausar"), "Pausado, senhor.")
            chamada = m_run.call_args
            self.assertEqual(chamada.args[0], ["/usr/bin/playerctl", "-a", "pause"])
            self.assertEqual(chamada.kwargs["timeout"], midia.TIMEOUT_S)
            self.assertEqual(chamada.kwargs["encoding"], "utf-8")
            self.assertEqual(chamada.kwargs["errors"], "replace")
            self.assertFalse(chamada.kwargs.get("shell", False))

        esperados = {
            "continuar": ("play", "Continuando, senhor."),
            "proxima": ("next", "Próxima, senhor."),
            "anterior": ("previous", "Voltando para a anterior, senhor."),
        }
        status_multi = self._res(stdout="spotify\tPaused\nchromium.instance12\tPlaying\n")
        with mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"):
            for acao, (arg, fala) in esperados.items():
                with mock.patch.object(
                    midia.subprocess, "run", side_effect=[status_multi, self._res()]
                ) as m_run:
                    self.assertEqual(midia.executar(acao), fala)
                    # Escolhe o player que está Playing entre vários abertos.
                    self.assertEqual(
                        m_run.call_args_list[-1].args[0],
                        ["/usr/bin/playerctl", "-p", "chromium.instance12", arg],
                    )

    def test_continuar_escolhe_player_pausado_quando_nenhum_toca(self):
        status_pausado = self._res(stdout="vlc\tStopped\nspotify\tPaused\n")
        with (mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"),
              mock.patch.object(
                  midia.subprocess, "run", side_effect=[status_pausado, self._res()]
              ) as m_run):
            self.assertEqual(midia.executar("continuar"), "Continuando, senhor.")
            self.assertEqual(
                m_run.call_args_list[-1].args[0],
                ["/usr/bin/playerctl", "-p", "spotify", "play"],
            )

    def test_tocando_metadados_e_multiplos_players(self):
        casos = [
            ("Playing\tPink Floyd — Time\n", "Está tocando Time, de Pink Floyd, senhor."),
            ("Paused\tQueen — Radio Ga Ga\nPlaying\t — Lofi Girl Radio\n",
             "Está tocando Lofi Girl Radio, senhor."),
            ("Paused\tQueen — \n", "Está tocando Queen, senhor."),
            ("Playing\t — \n", "Não consegui identificar o que está tocando, senhor."),
            ("", "Não consegui identificar o que está tocando, senhor."),
        ]
        with mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"):
            for stdout, esperado in casos:
                with mock.patch.object(midia.subprocess, "run",
                                       return_value=self._res(stdout=stdout)) as m_run:
                    self.assertEqual(midia.executar("tocando"), esperado, stdout)
                    self.assertEqual(
                        m_run.call_args.args[0],
                        ["/usr/bin/playerctl", "-a", "metadata", "--format",
                         "{{status}}\t{{artist}} — {{title}}"],
                    )

    def test_sem_player_e_comando_recusado(self):
        r_sem = self._res(returncode=1, stderr="No players found\n")
        r_status = self._res(stdout="chromium\tPlaying\n")
        r_recusado = self._res(returncode=1, stderr="No player could handle this command\n")
        with mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"):
            with mock.patch.object(midia.subprocess, "run", return_value=r_sem):
                self.assertEqual(midia.executar("pausar"), "Nenhum player aberto, senhor.")
                self.assertEqual(midia.executar("tocando"), "Nenhum player aberto, senhor.")
                self.assertEqual(midia.executar("proxima"), "Nenhum player aberto, senhor.")
            with mock.patch.object(midia.subprocess, "run", side_effect=[r_status, r_recusado]):
                self.assertEqual(midia.executar("anterior"), "O player não aceitou esse comando, senhor.")

    def test_timeout(self):
        with (mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"),
              mock.patch.object(midia.subprocess, "run",
                                side_effect=subprocess.TimeoutExpired("playerctl", 2.0))):
            self.assertIn("não respondeu", midia.executar("pausar"))

    def test_playerctl_ausente(self):
        with mock.patch.object(midia.shutil, "which", return_value=None):
            self.assertIn("playerctl", midia.executar("pausar"))
        with (mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"),
              mock.patch.object(midia.subprocess, "run", side_effect=FileNotFoundError)):
            self.assertIn("playerctl", midia.executar("pausar"))

    def test_acao_invalida(self):
        with self.assertRaises(ValueError):
            midia.executar("apagar")


class TestMidiaCompostoESessao(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["comandos"] = {
            "github": {"frases": ["abrir o github"], "cmd": ["true"],
                       "resposta": "Abrindo seu GitHub, senhor."}
        }

    def test_dividir_pedidos_com_midia(self):
        self.assertEqual(
            acoes.dividir_pedidos("pausa a música e abre o GitHub"),
            ["pausa a música", "abre o GitHub"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("abre o GitHub e pausa a música"),
            ["abre o GitHub", "pausa a música"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("abre o GitHub e próxima música"),
            ["abre o GitHub", "próxima música"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("abre o GitHub e continua a música"),
            ["abre o GitHub", "continua a música"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("abre o GitHub e toca"),
            ["abre o GitHub", "toca"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("pesquisa receita e continua"),
            ["pesquisa receita e continua"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("pesquisa como pausar e despausar a música"),
            ["pesquisa como pausar e despausar a música"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("pesquisa como pausa e despausa a música"),
            ["pesquisa como pausa e despausa a música"],
        )

    def test_midia_na_sessao_sem_llm_e_composto(self):
        chamadas = []

        def executar_falso(acao):
            chamadas.append(acao)
            return "Pausado, senhor." if acao == "pausar" else "Está tocando Time, de Pink Floyd, senhor."

        with mock.patch.object(midia, "executar", side_effect=executar_falso):
            saida, executados, ao_llm = rodar_sessao(
                self.cfg, ["pausa a música e abre o GitHub", "o que está tocando?", "tchau"]
            )
        self.assertEqual(chamadas, ["pausar", "tocando"])
        self.assertEqual(ao_llm, [])
        self.assertEqual([c.nome for c in executados], ["github"])
        categorias = [l.strip() for l in saida.splitlines() if l.strip().startswith("turno:")]
        self.assertEqual(
            categorias,
            ["turno: midia pausar", "turno: comando github", "turno: midia tocando", "turno: encerra"],
        )
        self.assertIn("Jarvis: Pausado, senhor. Abrindo seu GitHub, senhor.", saida)
        # Título da música (midia tocando) é privado e não entra no log.
        self.assertNotIn("Pink Floyd", saida)


if __name__ == "__main__":
    unittest.main()
