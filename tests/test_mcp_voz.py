"""Testes do servidor MCP de avisos por voz (mcp_voz.py) sem áudio real."""

import io
import json
import socket
import subprocess
import sys
import threading
import time
import tomllib
import unittest
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.integracoes import mcp_voz  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))


class _VozFalsa:
    def __init__(self):
        self.falas: list[str] = []
        self.evento = threading.Event()

    def falar(self, texto: str, ao_nivel=None, parar=None) -> bool:
        self.falas.append(texto)
        self.evento.set()
        return False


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

    def test_prioridade_urgente_fura_fila_de_adiados(self):
        voz = _VozFalsa()
        em_sessao = [True]
        srv = mcp_voz.ServidorAvisos(voz, porta=0, em_sessao=lambda: em_sessao[0])
        try:
            self.assertEqual(srv.receber("A"), {"status": "enfileirado", "fila": 1})
            self.assertEqual(srv.receber("B", "urgente"), {"status": "enfileirado", "fila": 2})
            em_sessao[0] = False
            self.assertEqual(srv.drenar_fila(), 2)
            fim = time.monotonic() + 2.0
            while len(voz.falas) < 2 and time.monotonic() < fim:
                time.sleep(0.01)
            self.assertEqual(voz.falas, ["B", "A"])
        finally:
            srv.parar()

    def test_varios_urgentes_mantem_ordem_de_chegada(self):
        voz = _VozFalsa()
        em_sessao = [True]
        srv = mcp_voz.ServidorAvisos(voz, porta=0, em_sessao=lambda: em_sessao[0])
        try:
            srv.receber("A")
            srv.receber("B", "urgente")
            srv.receber("C", "urgente")
            srv.receber("D")
            em_sessao[0] = False
            self.assertEqual(srv.drenar_fila(), 4)
            fim = time.monotonic() + 2.0
            while len(voz.falas) < 4 and time.monotonic() < fim:
                time.sleep(0.01)
            self.assertEqual(voz.falas, ["B", "C", "A", "D"])
        finally:
            srv.parar()

    def test_falar_rejeita_content_length_invalido_e_json_nao_objeto(self):
        voz = _VozFalsa()
        srv = mcp_voz.ServidorAvisos(voz, porta=0)

        def post_bruto(req_bytes: bytes) -> bytes:
            with socket.create_connection(("127.0.0.1", srv.porta), timeout=2) as s:
                s.sendall(req_bytes)
                return s.recv(4096)

        try:
            r_len = post_bruto(
                b"POST /falar HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                b"Content-Type: application/json\r\nContent-Length: abc\r\n\r\n"
            )
            self.assertIn(b" 400 ", r_len.splitlines()[0])

            for corpo in (b"[1]", b'"oi"', b"null"):
                req = (
                    b"POST /falar HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                    b"Content-Type: application/json\r\n"
                    + f"Content-Length: {len(corpo)}\r\n\r\n".encode()
                    + corpo
                )
                resp = post_bruto(req)
                self.assertIn(b" 400 ", resp.splitlines()[0], corpo)

            self.assertEqual(voz.falas, [])
        finally:
            srv.parar()

    def test_re_fila_preserva_prioridade_urgente_e_fila_cheia_de_urgentes(self):
        class _VozBloqueante:
            def __init__(self):
                self.falas: list[str] = []
                self.comecou = threading.Event()
                self.liberar = threading.Event()

            def falar(self, texto: str, ao_nivel=None, parar=None) -> bool:
                self.falas.append(texto)
                if texto == "A":
                    self.comecou.set()
                    self.liberar.wait(timeout=3.0)
                return False

        voz = _VozBloqueante()
        em_sessao = [False]
        srv = mcp_voz.ServidorAvisos(voz, porta=0, em_sessao=lambda: em_sessao[0])
        try:
            srv.receber("A")
            self.assertTrue(voz.comecou.wait(timeout=2.0))
            # Enquanto A fala, entram 1 normal e 1 urgente na fila de fala; a sessão abre antes.
            srv.receber("normal")
            srv.receber("urgente", "urgente")
            em_sessao[0] = True
            voz.liberar.set()
            fim = time.monotonic() + 2.0
            while len(srv._adiados) < 2 and time.monotonic() < fim:
                time.sleep(0.01)
            self.assertEqual(len(srv._adiados), 2)
            em_sessao[0] = False
            self.assertEqual(srv.drenar_fila(), 2)
            fim = time.monotonic() + 2.0
            while len(voz.falas) < 3 and time.monotonic() < fim:
                time.sleep(0.01)
            self.assertEqual(voz.falas, ["A", "urgente", "normal"])

            # Fila cheia de urgentes: aviso normal é rejeitado com fila_cheia
            em_sessao[0] = True
            for i in range(mcp_voz.MAX_FILA):
                r = srv.receber(f"U{i}", "urgente")
                self.assertEqual(r["status"], "enfileirado")
            r_cheia = srv.receber("normal_rejeitado")
            self.assertEqual(r_cheia, {"status": "fila_cheia", "fila": mcp_voz.MAX_FILA})
            self.assertNotIn("normal_rejeitado", srv._adiados)
        finally:
            voz.liberar.set()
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

    def test_mensagens_json_nao_objeto_nao_derrubam_loop(self):
        falador = mcp_voz.FaladorMCP(CFG, enviar=lambda *a, **kw: None, falar_local=lambda t: None)
        entrada = io.StringIO("\n".join([
            "[1]",
            '"oi"',
            "null",
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": [1]}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                        "params": {"name": "falar", "arguments": "oi"}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}),
        ]) + "\n")
        saida = io.StringIO()
        mcp_voz.rodar_mcp(falador, entrada=entrada, saida=saida)
        resps = [json.loads(l) for l in saida.getvalue().splitlines() if l.strip()]
        self.assertEqual(len(resps), 6)
        for i in range(3):
            self.assertEqual(resps[i]["error"]["code"], -32600)
        self.assertIn("error", resps[3])
        self.assertTrue(resps[4]["result"]["isError"])
        self.assertEqual(resps[5], {"jsonrpc": "2.0", "id": 3, "result": {}})


class TestCanalProtocolo(unittest.TestCase):
    def test_print_e_subprocesso_vao_para_o_stderr(self):
        codigo = (
            "import os, sys; sys.path.insert(0, %r); from jarvis_claps.integracoes import mcp_voz; "
            "canal = mcp_voz._canal_protocolo(); print('lixo-print'); "
            "os.system('echo lixo-sub'); canal.write('{\"ok\": 1}\\n'); canal.flush()"
        ) % str(PASTA / "src")
        r = subprocess.run([sys.executable, "-I", "-c", codigo],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout, '{"ok": 1}\n')
        self.assertIn("lixo-print", r.stderr)
        self.assertIn("lixo-sub", r.stderr)


if __name__ == "__main__":
    unittest.main()
