"""Ações do PC (pc.py): intenção pura e execução com subprocess mockado.

Rodar: JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest tests.test_pc -v
Nada aqui roda gsettings, loginctl nem bluetoothctl de verdade.
"""

import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.acoes import pc  # noqa: E402

MAC = "AA:BB:CC:DD:EE:FF"  # valor fictício de teste
CFG = {"bluetooth": {"fone": MAC}}


def _ok(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], returncode, stdout, "")


class IntencaoPositiva(unittest.TestCase):
    CASOS = {
        "nao_perturbe_on": [
            "ativa o não perturbe", "liga o não perturbe", "ativar o nao perturbe",
            "modo não perturbe", "ativa o modo não perturbe",
            "Jarvis, ativa o não perturbe", "por favor, liga o não perturbe",
            "você pode ativar o não perturbe",
        ],
        "nao_perturbe_off": [
            "desativa o não perturbe", "desliga o não perturbe", "desativar o nao perturbe",
            "Jarvis, desliga o não perturbe", "por favor desativa o não perturbe",
        ],
        "bloquear": [
            "bloqueia a tela", "trava a tela", "bloquear o computador", "bloquear o pc",
            "bloquear o notebook", "Jarvis, bloqueia a tela", "bloqueia a tela por favor",
            "você pode bloquear a tela",
        ],
        "fone_conectar": [
            "conecta o fone", "liga o fone", "liga o fone bluetooth", "conecta o fone bluetooth",
            "Jarvis, conecta o fone",
        ],
        "fone_desconectar": ["desconecta o fone", "Jarvis, desconecta o fone"],
        "desligar": [
            "desliga o notebook", "desliga o computador", "desliga o pc", "desligar o pc",
            "Jarvis, desliga o notebook", "por favor desliga o computador",
        ],
        "reiniciar": [
            "reinicia o notebook", "reinicia o computador", "reinicia o pc", "reiniciar o pc",
            "Jarvis, reinicia o computador",
        ],
    }

    def test_frases(self):
        for acao, frases in self.CASOS.items():
            for f in frases:
                with self.subTest(frase=f):
                    self.assertEqual(pc.intencao(f), acao)

    def test_variantes_do_stt_nao_perturbe(self):
        # Transcrições reais do STT: "perturba", "ou" por "o", "desativo"/"ativo".
        casos = {"Desativo, não perturba": "nao_perturbe_off",
                 "Desativa ou não perturbe": "nao_perturbe_off",
                 "Desativa ou não perturba": "nao_perturbe_off",
                 "Ativa o não perturba": "nao_perturbe_on",
                 "ativo o não perturbe": "nao_perturbe_on"}
        for frase, esperado in casos.items():
            with self.subTest(frase=frase):
                self.assertEqual(pc.intencao(frase), esperado)
        for frase in ("Desativo não", "liga ou desliga o pc", "não perturba ninguém"):
            with self.subTest(frase=frase):
                self.assertIsNone(pc.intencao(frase))


class IntencaoNegativa(unittest.TestCase):
    def test_nao_casa(self):
        for f in [
            "desliga a música", "desliga o bluetooth", "desliga a luz", "desliga o som",
            "não desliga o notebook", "como desliga o notebook?", "como desliga o notebook",
            "desliga o notebook?", "não bloqueia a tela", "bloqueia a tela?",
            "não ativa o não perturbe", "nunca reinicia o computador",
            "", "que horas são", "abre o chrome", "pausa a música", "liga a luz",
            "conecta o wifi",
        ]:
            with self.subTest(frase=f):
                self.assertIsNone(pc.intencao(f))


class ExecutarGsettings(unittest.TestCase):
    def _rodar(self, acao):
        with mock.patch("jarvis_claps.acoes.pc.shutil.which", return_value="/usr/bin/x") as w, \
             mock.patch("jarvis_claps.acoes.pc.subprocess.run", return_value=_ok()) as run:
            fala = pc.executar(acao)
        return fala, run, w

    def test_np_on(self):
        fala, run, _ = self._rodar("nao_perturbe_on")
        self.assertEqual(run.call_args.args[0], [
            "/usr/bin/x", "set", "org.gnome.desktop.notifications", "show-banners", "false"])
        self.assertTrue(fala.endswith(", senhor."))

    def test_np_off(self):
        fala, run, _ = self._rodar("nao_perturbe_off")
        self.assertEqual(run.call_args.args[0][-1], "true")
        self.assertTrue(fala.endswith(", senhor."))

    def test_bloquear(self):
        fala, run, _ = self._rodar("bloquear")
        self.assertEqual(run.call_args.args[0], ["/usr/bin/x", "lock-session"])
        self.assertTrue(fala.endswith(", senhor."))

    def test_sem_shell_e_com_timeout(self):
        _, run, _ = self._rodar("bloquear")
        self.assertFalse(run.call_args.kwargs.get("shell", False))
        self.assertLessEqual(run.call_args.kwargs["timeout"], 15)

    def test_executavel_ausente(self):
        with mock.patch("jarvis_claps.acoes.pc.shutil.which", return_value=None), \
             mock.patch("jarvis_claps.acoes.pc.subprocess.run") as run:
            fala = pc.executar("bloquear")
        run.assert_not_called()
        self.assertIn("senhor", fala)

    def test_timeout_e_erro(self):
        for exc in (subprocess.TimeoutExpired("x", 3), OSError("boom"), FileNotFoundError("x")):
            with self.subTest(exc=type(exc).__name__), \
                 mock.patch("jarvis_claps.acoes.pc.shutil.which", return_value="/usr/bin/x"), \
                 mock.patch("jarvis_claps.acoes.pc.subprocess.run", side_effect=exc):
                fala = pc.executar("nao_perturbe_on")
                self.assertTrue(fala.endswith("senhor."))
        with mock.patch("jarvis_claps.acoes.pc.shutil.which", return_value="/usr/bin/x"), \
             mock.patch("jarvis_claps.acoes.pc.subprocess.run", return_value=_ok(returncode=1)):
            self.assertIn("Não consegui", pc.executar("bloquear"))

    def test_acao_desconhecida_ou_reservada(self):
        for a in ("xyz", "desligar", "reiniciar"):
            with self.subTest(acao=a), self.assertRaises(ValueError):
                pc.executar(a)


class ExecutarFone(unittest.TestCase):
    def _rodar(self, acao, cfg, saida="Connection successful"):
        with mock.patch("jarvis_claps.acoes.pc.shutil.which", return_value="/usr/bin/btctl"), \
             mock.patch("jarvis_claps.acoes.pc.subprocess.run", return_value=_ok(saida)) as run:
            fala = pc.executar(acao, cfg)
        return fala, run

    def test_conectar_e_desconectar(self):
        fala, run = self._rodar("fone_conectar", CFG)
        self.assertEqual(run.call_args.args[0], ["/usr/bin/btctl", "connect", MAC])
        self.assertNotIn(MAC, fala)
        fala, run = self._rodar("fone_desconectar", CFG, "Successful disconnected")
        self.assertEqual(run.call_args.args[0], ["/usr/bin/btctl", "disconnect", MAC])
        self.assertNotIn(MAC, fala)

    def test_mac_minusculo_aceito(self):
        _, run = self._rodar("fone_conectar", {"bluetooth": {"fone": MAC.lower()}})
        run.assert_called_once()

    def test_sem_mac_ou_invalido_nao_roda(self):
        for cfg in (None, {}, {"bluetooth": {}}, {"bluetooth": {"fone": ""}},
                    {"bluetooth": {"fone": "não-é-mac"}}, {"bluetooth": {"fone": "AA:BB:CC"}},
                    {"bluetooth": {"fone": MAC + ";rm -rf"}}, {"bluetooth": {"fone": 123}},
                    {"bluetooth": "x"}):
            with self.subTest(cfg=cfg), \
                 mock.patch("jarvis_claps.acoes.pc.shutil.which", return_value="/usr/bin/btctl"), \
                 mock.patch("jarvis_claps.acoes.pc.subprocess.run") as run:
                fala = pc.executar("fone_conectar", cfg)
                run.assert_not_called()
                self.assertEqual(fala, "Não tenho o fone configurado, senhor.")

    def test_falha_nao_vaza_mac(self):
        fala, _ = self._rodar("fone_conectar", CFG, f"Failed to connect: org.bluez {MAC}")
        self.assertNotIn(MAC, fala)
        self.assertIn("Não consegui", fala)
        with mock.patch("jarvis_claps.acoes.pc.shutil.which", return_value="/usr/bin/btctl"), \
             mock.patch("jarvis_claps.acoes.pc.subprocess.run",
                        side_effect=subprocess.TimeoutExpired(["btctl", "connect", MAC], 10)):
            fala = pc.executar("fone_conectar", CFG)
        self.assertNotIn(MAC, fala)
        self.assertTrue(fala.endswith("senhor."))

    def test_bluetoothctl_ausente(self):
        with mock.patch("jarvis_claps.acoes.pc.shutil.which", return_value=None):
            fala = pc.executar("fone_conectar", CFG)
        self.assertNotIn(MAC, fala)


if __name__ == "__main__":
    unittest.main()
