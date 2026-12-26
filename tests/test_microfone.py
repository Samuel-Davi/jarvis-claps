"""Escolha do microfone pelo estado do fone (pw-dump simulado; nada é gravado).

Rodar: .venv/bin/python -I -m unittest discover -s tests -v
"""

import copy
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps import cli as claps  # noqa: E402
from test_sessao_fluxo import CFG  # noqa: E402


def _dump(disponivel: str | None) -> list:
    rotas = [{"direction": "Input", "name": "[In] Mic2", "available": "unknown"},
             {"direction": "Output", "name": "[Out] Speaker", "available": "unknown"}]
    if disponivel is not None:
        rotas.append({"direction": "Output", "name": "[Out] Headphones",
                      "available": disponivel})
    return [{"type": "PipeWire:Interface:Node", "info": {}},
            {"type": "PipeWire:Interface:Device", "info": {"params": {"EnumRoute": rotas}}}]


def _rodar(dados):
    def run(argv, **_kw):
        if isinstance(dados, Exception):
            raise dados
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(dados).encode())
    return mock.patch.object(claps.subprocess, "run", run)


class TestFoneConectado(unittest.TestCase):
    def test_estados(self):
        for dados, esperado in ((_dump("yes"), True), (_dump("no"), False),
                                (_dump(None), None), (FileNotFoundError(), None)):
            with _rodar(dados):
                self.assertIs(claps.fone_conectado(), esperado)


class TestEscolherAlvo(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(CFG)
        self.cfg["audio"]["dispositivo"] = ""
        self.cfg["audio"]["microfone_sem_fone"] = "mic.interno"

    def test_sem_fone_usa_o_interno(self):
        with _rodar(_dump("no")):
            self.assertEqual(claps.Microfone(self.cfg).escolher_alvo(), "mic.interno")

    def test_com_fone_ou_sem_saber_usa_o_padrao(self):
        for dados in (_dump("yes"), _dump(None)):
            with _rodar(dados):
                self.assertEqual(claps.Microfone(self.cfg).escolher_alvo(), "")

    def test_dispositivo_fixo_vence(self):
        self.cfg["audio"]["dispositivo"] = "mic.fixo"
        with _rodar(_dump("no")):
            self.assertEqual(claps.Microfone(self.cfg).escolher_alvo(), "mic.fixo")

    def test_desligado(self):
        self.cfg["audio"]["microfone_sem_fone"] = ""
        with _rodar(_dump("no")):
            self.assertEqual(claps.Microfone(self.cfg).escolher_alvo(), "")


class TestTravaMicrofone(unittest.TestCase):
    def test_variavel_bloqueia_antes_de_qualquer_processo(self):
        with mock.patch.dict(os.environ, {"JARVIS_SEM_MICROFONE": "1"}), \
                mock.patch.object(claps.subprocess, "Popen") as popen:
            with self.assertRaises(RuntimeError):
                claps.Microfone(CFG).abrir()
            popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
