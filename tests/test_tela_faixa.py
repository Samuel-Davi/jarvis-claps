"""Rota /faixa da tela (SSE da extensão do GNOME): o pedido do senhor só aparece nela, só
com pedido_s > 0, e nunca na /eventos (que o painel do celular também lê)."""

import json
import socket
import sys
import unittest
import urllib.request
from pathlib import Path

PASTA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.integracoes.tela import Tela  # noqa: E402


def porta_livre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def primeiro_estado(url: str) -> dict:
    """Lê o 1º `data:` do SSE (o servidor manda o instantâneo logo ao conectar)."""
    with urllib.request.urlopen(url, timeout=3) as r:
        for linha in r:
            if linha.startswith(b"data: "):
                return json.loads(linha[6:])
    raise AssertionError("SSE sem data")


class TestFaixa(unittest.TestCase):
    def abrir(self, **kw) -> Tela:
        tela = Tela(porta_livre(), PASTA, **kw)
        tela.iniciar()
        self.addCleanup(tela.parar)
        return tela

    def test_padrao_nao_guarda_pedido(self):
        tela = self.abrir()
        tela.mensagem("voce", "conversa secreta")
        snap = primeiro_estado(tela.url + "faixa")
        self.assertEqual(snap["pedido"], "")
        self.assertEqual(snap["pedido_s"], 0.0)
        self.assertNotIn("conversa secreta", json.dumps(snap))

    def test_com_pedido_s_so_a_faixa_recebe(self):
        tela = self.abrir(pedido_s=4)
        tela.mensagem("voce", "que horas são")
        tela.mensagem("jarvis", "São nove horas, senhor.")
        faixa = primeiro_estado(tela.url + "faixa")
        self.assertEqual(faixa["pedido"], "que horas são")
        self.assertEqual(faixa["pedido_id"], 1)
        self.assertEqual(faixa["legenda"], "São nove horas, senhor.")
        eventos = primeiro_estado(tela.url + "eventos")
        self.assertNotIn("pedido", eventos)
        self.assertNotIn("que horas são", json.dumps(eventos, ensure_ascii=False))

    def test_limpar_apaga_pedido(self):
        tela = self.abrir(pedido_s=4)
        tela.mensagem("voce", "que horas são")
        tela.limpar()
        self.assertEqual(primeiro_estado(tela.url + "faixa")["pedido"], "")


if __name__ == "__main__":
    unittest.main()
