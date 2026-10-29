"""Fluxo da sessão (executar_sessao) com o microfone falso: despacho de comando,
recusa por negação e encerramento. Sem pw-record, pw-play, Chrome, STT nem LLM:
transcrever e conversar são substituídos; o comando é ["true"] de verdade.

Rodar: .venv/bin/python -I -m unittest discover -s tests -v
"""

import contextlib
import copy
import io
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

import claps  # noqa: E402
from microfone_falso import MicrofoneFalso  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))


def rodar_sessao(cfg: dict, falas: list[str], ritmo: float = 0.0) -> tuple[str, list, list]:
    """Roda uma sessão; cada gravação aceita vira a próxima frase de `falas`.

    Retorna (saída impressa, comandos executados, textos enviados ao LLM).
    """
    restantes = list(falas)
    executados: list = []
    ao_llm: list = []
    executar_real = claps.executar_comando

    def transcrever(_cfg, _wav):
        return {"text": restantes.pop(0) if restantes else "tchau", "language": "pt",
                "confidence": 1.0}

    def conversar(_cfg, texto, _mensagens=None):
        ao_llm.append(texto)
        return "Resposta do modelo."

    def executar(cmd):
        executados.append(cmd)
        executar_real(cmd)  # Popen de verdade com ["true"]

    saida = io.StringIO()
    with mock.patch.object(claps, "Microfone", lambda c: MicrofoneFalso(c, ritmo=ritmo)), \
            mock.patch.object(claps, "tocar_bipe", lambda c: None), \
            mock.patch.object(claps, "transcrever", transcrever), \
            mock.patch.object(claps, "conversar", conversar), \
            mock.patch.object(claps, "executar_comando", executar), \
            mock.patch.dict(os.environ, {}, clear=False), \
            contextlib.redirect_stdout(saida):
        os.environ.pop("INVOCATION_ID", None)  # sem systemd-run no teste
        claps.executar_sessao(cfg, voz=None, tela=None)
    return saida.getvalue(), executados, ao_llm


class TestFluxoSessao(unittest.TestCase):
    def setUp(self):
        # O comando roda solto de propósito (start_new_session, sem wait): o "true"
        # ainda pode estar rodando quando o Popen é coletado.
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["comandos"] = {"teste": {"frases": ["abre o teste"], "cmd": ["true"],
                                          "resposta": "Pronto."}}

    def test_despacho_de_comando(self):
        saida, executados, ao_llm = rodar_sessao(
            self.cfg, ["Jarvis, abre o teste pra mim", "não abre o teste", "beleza, tchau"])
        self.assertEqual([c.nome for c in executados], ["teste"])
        self.assertEqual(executados[0].argv, ("true",))
        self.assertEqual(ao_llm, ["não abre o teste"])  # negação: vai ao LLM, não executa
        self.assertIn("Sessão encerrada (pedido)", saida)
        categorias = [l.strip() for l in saida.splitlines() if l.strip().startswith("turno:")]
        self.assertEqual(categorias, ["turno: comando teste", "turno: LLM", "turno: encerra"])

    def test_filtrado(self):
        saida, executados, ao_llm = rodar_sessao(self.cfg, ["a", "tchau"])
        self.assertIn("turno: filtrado", saida)
        self.assertEqual((executados, ao_llm), ([], []))


if __name__ == "__main__":
    unittest.main()
