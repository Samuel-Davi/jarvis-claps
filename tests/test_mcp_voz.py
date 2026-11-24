"""Testes do servidor MCP de avisos por voz (mcp_voz.py) sem áudio real."""

import io
import json
import sys
import threading
import time
import tomllib
import unittest
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))

import mcp_voz  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))


class _VozFalsa:
    def __init__(self):
        self.falas: list[str] = []
        self.evento = threading.Event()

    def falar(self, texto: str) -> None:
        self.falas.append(texto)
        self.evento.set()


class TestServidorAvisos(unittest.TestCase):
    def test_fala_imediata_e_fila_durante_sessao(self):
        voz = _VozFalsa()
        em_sessao = [False]
        srv = mcp_voz.ServidorAvisos(voz, porta=0, em_sessao=lambda: em_sessao[0])
        try:
            st = mcp_voz.consultar_status(porta=srv.porta)
            self.assertEqual(st, {"ok": True, "em_sessao": False, "fila": 0})

            # Fora de sessão: fala imediatamente
            r1 = mcp_voz.enviar_aviso("Build concluído, senhor.", porta=srv.porta)
            self.assertEqual(r1["status"], "falando")
            self.assertTrue(voz.evento.wait(timeout=2.0))
            self.assertEqual(voz.falas, ["Build concluído, senhor."])

            # Durante sessão: enfileira e NÃO fala por cima
            voz.evento.clear()
            em_sessao[0] = True
            r2 = mcp_voz.enviar_aviso("Testes passaram.", porta=srv.porta)
            self.assertEqual(r2, {"status": "enfileirado", "fila": 1})
            time.sleep(0.15)
            self.assertEqual(voz.falas, ["Build concluído, senhor."])

            # Ao encerrar sessão: drena e fala
            em_sessao[0] = False
            self.assertEqual(srv.drenar_fila(), 1)
            self.assertTrue(voz.evento.wait(timeout=2.0))
            self.assertEqual(voz.falas, ["Build concluído, senhor.", "Testes passaram."])
        finally:
            srv.parar()


class TestProtocoloMCP(unittest.TestCase):
    def test_handshake_lista_e_chamada_via_servidor(self):
        voz = _VozFalsa()
        srv = mcp_voz.ServidorAvisos(voz, porta=0)
        try:
            falador = mcp_voz.FaladorMCP(CFG, porta=srv.porta)
            entrada = io.StringIO("\n".join([
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                            "params": {"name": "falar", "arguments": {"texto": "Deploy pronto."}}}),
                json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                            "params": {"name": "status_jarvis", "arguments": {}}}),
            ]) + "\n")
            saida = io.StringIO()
            mcp_voz.rodar_mcp(falador, entrada=entrada, saida=saida)
            resps = [json.loads(l) for l in saida.getvalue().splitlines() if l.strip()]
            self.assertEqual([r["id"] for r in resps], [1, 2, 3, 4])
            self.assertEqual(resps[0]["result"]["serverInfo"]["name"], "jarvis-voz")
            nomes = [t["name"] for t in resps[1]["result"]["tools"]]
            self.assertEqual(nomes, ["falar", "status_jarvis"])
            payload_falar = json.loads(resps[2]["result"]["content"][0]["text"])
            self.assertEqual(payload_falar["via"], "jarvis-claps")
            self.assertEqual(payload_falar["status"], "falando")
            self.assertTrue(voz.evento.wait(timeout=2.0))
            self.assertEqual(voz.falas, ["Deploy pronto."])
            payload_st = json.loads(resps[3]["result"]["content"][0]["text"])
            self.assertTrue(payload_st["ok"])
        finally:
            srv.parar()

    def test_fallback_piper_local_quando_servico_parado(self):
        falas_locais: list[str] = []
        falador = mcp_voz.FaladorMCP(
            CFG, porta=1,
            enviar=lambda *a, **kw: None,
            status_fn=lambda **kw: {"ok": False, "em_sessao": False, "fila": 0},
            falar_local=falas_locais.append,
        )
        res = falador.falar("Tarefa finalizada.")
        self.assertEqual(res, {"via": "piper-local", "status": "falado"})
        self.assertEqual(falas_locais, ["Tarefa finalizada."])

    def test_ferramenta_desconhecida_e_texto_vazio(self):
        falador = mcp_voz.FaladorMCP(CFG, enviar=lambda *a, **kw: None, falar_local=lambda t: None)
        r_err = mcp_voz.tratar_mensagem(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
             "params": {"name": "nao_existe", "arguments": {}}},
            falador,
        )
        self.assertIn("error", r_err)
        r_vazio = mcp_voz.tratar_mensagem(
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
             "params": {"name": "falar", "arguments": {"texto": "   "}}},
            falador,
        )
        self.assertTrue(r_vazio["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
