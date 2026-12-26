"""Testes da rota POST /permissao do mcp_voz (Bloco C2), sem áudio real nem rede externa."""

import contextlib
import http.client
import http.server
import io
import json
import socket
import struct
import sys
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import urlsplit

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.integracoes import mcp_voz  # noqa: E402
from jarvis_claps.integracoes import permissoes  # noqa: E402

MARCADOR = "segredo-marcador-xyz"
CFG_ATIVO = {"ativo": True, "timeout_hook": 20, "janela_escuta": 8,
             "logprob_min": -0.8, "frases_aprovar": permissoes.APROVAR_PADRAO}


class _VozFalsa:
    def __init__(self):
        self.falas: list[str] = []

    def falar(self, texto: str, ao_nivel=None, parar=None) -> bool:
        self.falas.append(texto)
        return False


def _post(porta: int, corpo, headers: dict | None = None, timeout: float = 5.0):
    """POST /permissao; devolve (status, json ou None)."""
    if not isinstance(corpo, bytes):
        corpo = json.dumps(corpo).encode("utf-8")
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    con = http.client.HTTPConnection("127.0.0.1", porta, timeout=timeout)
    try:
        con.request("POST", "/permissao", body=corpo, headers=h)
        r = con.getresponse()
        bruto = r.read()
        try:
            return r.status, json.loads(bruto.decode("utf-8"))
        except ValueError:
            return r.status, None
    finally:
        con.close()


def _pedido(cmd: str = "git status", **extra) -> dict:
    d = {"origem": "claude", "ferramenta": "Bash", "entrada": {"command": cmd},
         "cwd": "/home/x/proj"}
    d.update(extra)
    return d


def _em_thread(fn, *args):
    res: dict = {}

    def alvo():
        res["v"] = fn(*args)

    t = threading.Thread(target=alvo, daemon=True)
    t.start()
    return t, res


class _Base(unittest.TestCase):
    cfg = CFG_ATIVO

    def setUp(self):
        self.saida = io.StringIO()
        self._redir = contextlib.redirect_stdout(self.saida)
        self._redir.__enter__()
        self.srv = mcp_voz.ServidorAvisos(_VozFalsa(), porta=0, permissoes_cfg=self.cfg)

    def tearDown(self):
        self.srv.parar()
        self._redir.__exit__(None, None, None)

    def _esperar_pendente(self, timeout: float = 2.0):
        self.assertTrue(self.srv.tem_pedido.wait(timeout))
        p = self.srv.pedido_pendente()
        self.assertIsNotNone(p)
        return p


class TestProtecoes(_Base):
    def test_origin_recusado(self):
        st, _ = _post(self.srv.porta, _pedido(), {"Origin": "http://evil.example"})
        self.assertEqual(st, 403)

    def test_content_type_errado(self):
        st, _ = _post(self.srv.porta, _pedido(), {"Content-Type": "text/plain"})
        self.assertEqual(st, 415)

    def test_corpo_grande(self):
        st, _ = _post(self.srv.porta, _pedido("a" * 5000))
        self.assertEqual(st, 400)

    def test_content_length_invalido(self):
        with socket.create_connection(("127.0.0.1", self.srv.porta), timeout=2) as s:
            s.sendall(b"POST /permissao HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                      b"Content-Type: application/json\r\nContent-Length: abc\r\n\r\n")
            self.assertIn(b" 400 ", s.recv(4096).splitlines()[0])

    def test_json_nao_objeto_e_campos_invalidos(self):
        self.srv.registrar_consumidor()
        for corpo in (b"[1]", b'"oi"', b"null", b"{ruim"):
            st, _ = _post(self.srv.porta, corpo)
            self.assertEqual(st, 400, corpo)
        invalidos = [
            {k: v for k, v in _pedido().items() if k != "origem"},
            _pedido(origem=""), _pedido(origem=3), _pedido(origem="x" * 100),
            _pedido(ferramenta=""), _pedido(ferramenta=["Bash"]),
            _pedido(entrada="git status"), _pedido(entrada=None),
            _pedido(cwd=5),
        ]
        for corpo in invalidos:
            st, _ = _post(self.srv.porta, corpo)
            self.assertEqual(st, 400, corpo)
        self.assertFalse(self.srv.tem_pedido.is_set())

    def test_cwd_opcional(self):
        self.srv.registrar_consumidor()
        corpo = _pedido()
        del corpo["cwd"]
        t, res = _em_thread(_post, self.srv.porta, corpo)
        p = self._esperar_pendente()
        self.assertIsNone(self.srv._pendente.cwd)
        self.srv.responder(p.id, "deny")
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(res["v"], (200, {"decisao": "deny", "motivo": "voz"}))

    def test_rota_desconhecida_e_falar_continua(self):
        con = http.client.HTTPConnection("127.0.0.1", self.srv.porta, timeout=3)
        con.request("POST", "/outra", body=b"{}", headers={"Content-Type": "application/json"})
        self.assertEqual(con.getresponse().status, 404)
        con.close()
        r = mcp_voz.enviar_aviso("Oi.", porta=self.srv.porta)
        self.assertEqual(r["status"], "falando")


class TestDesativado(_Base):
    cfg = None

    def test_sem_config_ask_imediato(self):
        self.srv.registrar_consumidor()
        ini = time.monotonic()
        st, r = _post(self.srv.porta, _pedido())
        self.assertEqual((st, r), (200, {"decisao": "ask", "motivo": "desativado"}))
        self.assertLess(time.monotonic() - ini, 1.0)
        self.assertFalse(self.srv.tem_pedido.is_set())


class TestDesativadoFalse(_Base):
    cfg = {**CFG_ATIVO, "ativo": False}

    def test_ativo_false_ask_imediato(self):
        self.srv.registrar_consumidor()
        self.assertEqual(_post(self.srv.porta, _pedido()),
                         (200, {"decisao": "ask", "motivo": "desativado"}))


class TestFluxo(_Base):
    def test_sem_consumidor_ask_imediato(self):
        ini = time.monotonic()
        self.assertEqual(_post(self.srv.porta, _pedido()),
                         (200, {"decisao": "ask", "motivo": "sem_consumidor"}))
        self.assertLess(time.monotonic() - ini, 1.0)
        self.srv.registrar_consumidor()
        self.srv.registrar_consumidor(False)
        self.assertEqual(_post(self.srv.porta, _pedido())[1]["motivo"], "sem_consumidor")

    def _decidir(self, decisao: str):
        self.srv.registrar_consumidor()
        t, res = _em_thread(_post, self.srv.porta, _pedido())
        p = self._esperar_pendente()
        self.assertFalse(self.srv.expirado(p.id))
        self.assertTrue(self.srv.responder(p.id, decisao))
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertFalse(self.srv.tem_pedido.is_set())
        self.assertIsNone(self.srv.pedido_pendente())
        self.assertTrue(self.srv.expirado(p.id))
        return p, res["v"]

    def test_allow(self):
        p, r = self._decidir("allow")
        self.assertEqual(r, (200, {"decisao": "allow", "motivo": "voz"}))
        self.assertEqual(len(p.id), 32)
        self.assertEqual(p.origem, "claude")
        self.assertFalse(hasattr(p, "entrada"))
        self.assertFalse(hasattr(p, "cwd"))
        self.assertFalse(hasattr(p, "decisao"))
        self.assertTrue(p.aprovavel)
        self.assertEqual(p.categoria, "comando")
        self.assertEqual(p.frase, "Claude Code quer rodar: git status. Aprova?")
        self.assertIsInstance(p.criado, float)

    def test_deny(self):
        _, r = self._decidir("deny")
        self.assertEqual(r, (200, {"decisao": "deny", "motivo": "voz"}))

    def test_decisao_invalida_vira_ask(self):
        for invalida in ("ALLOW", "sim", "", None, 1):
            _, r = self._decidir(invalida)
            self.assertEqual(r[1]["decisao"], "ask", invalida)

    def test_pedido_nao_aprovavel(self):
        self.srv.registrar_consumidor()
        t, _ = _em_thread(_post, self.srv.porta, _pedido("rm -rf / | echo " + MARCADOR))
        p = self._esperar_pendente()
        self.assertFalse(p.aprovavel)
        self.assertTrue(p.frase.endswith("Nega?"))
        self.srv.responder(p.id, "deny")
        t.join(3)
        self.assertFalse(t.is_alive())

    def _resposta_para(self, corpo: dict, decisao: str):
        self.srv.registrar_consumidor()
        t, res = _em_thread(_post, self.srv.porta, corpo)
        p = self._esperar_pendente()
        self.srv.responder(p.id, decisao)
        t.join(3)
        self.assertFalse(t.is_alive())
        return p, res["v"]

    def test_allow_em_nao_aprovavel_vira_ask(self):  # item 2
        p, r = self._resposta_para(_pedido("rm -rf / | echo x"), "allow")
        self.assertFalse(p.aprovavel)
        self.assertEqual(r, (200, {"decisao": "ask", "motivo": "voz"}))
        _, r = self._resposta_para(_pedido("rm -rf / | echo x"), "deny")
        self.assertEqual(r[1]["decisao"], "deny")

    def test_visao_imutavel_nao_muda_resposta(self):  # item 3
        self.srv.registrar_consumidor()
        t, res = _em_thread(_post, self.srv.porta, _pedido("rm -rf / | echo x"))
        p = self._esperar_pendente()
        with self.assertRaises(Exception):
            p.aprovavel = True
        object.__setattr__(p, "aprovavel", True)   # mesmo forçando a visão...
        self.assertTrue(p.aprovavel)
        self.assertIsNot(self.srv.pedido_pendente(), self.srv._pendente)
        self.srv.responder(p.id, "allow")
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(res["v"][1]["decisao"], "ask")  # ...o servidor usa o seu estado

    def test_chave_conhecida_nao_str_nao_aprovavel(self):  # item 6
        for entrada in ({"command": None}, {"command": ["git", "status"]},
                        {"command": "git status", "CommandLine": None},
                        {"command": "git status", "description": 5}):
            with self.subTest(entrada=entrada):
                p, r = self._resposta_para(_pedido(entrada=entrada), "allow")
                self.assertFalse(p.aprovavel)
                self.assertTrue(p.frase.endswith("Nega?"))
                self.assertNotIn("git", p.frase)
                self.assertEqual(r[1]["decisao"], "ask")
        p, _ = self._resposta_para(_pedido(entrada={"file_path": {"x": 1}, "path": "a.py"},
                                           ferramenta="Edit"), "deny")
        self.assertFalse(p.aprovavel)

    def test_sandbox_desligado_nao_aprovavel(self):  # item 7
        for flag in (True, 1, "true"):
            p, r = self._resposta_para(
                _pedido(entrada={"command": "git status", "dangerouslyDisableSandbox": flag}),
                "allow")
            self.assertFalse(p.aprovavel)
            self.assertEqual(r[1]["decisao"], "ask")
        p, r = self._resposta_para(
            _pedido(entrada={"command": "git status", "dangerouslyDisableSandbox": False}),
            "allow")
        self.assertTrue(p.aprovavel)
        self.assertEqual(r[1]["decisao"], "allow")

    def test_espera_do_servidor_limitada(self):  # item 4
        self.assertEqual(mcp_voz.TIMEOUT_MAX_SERVIDOR, 20.0)
        srv = mcp_voz.ServidorAvisos(_VozFalsa(), porta=0, permissoes_cfg=CFG_ATIVO,
                                     timeout_permissao=60)
        try:
            self.assertEqual(srv.espera_permissao(), 20.0)
            srv.timeout_permissao = 3
            self.assertEqual(srv.espera_permissao(), 3)
        finally:
            srv.parar()
        antigo = mcp_voz.TIMEOUT_MAX_SERVIDOR
        mcp_voz.TIMEOUT_MAX_SERVIDOR = 0.2
        try:
            self.srv.timeout_permissao = 60
            self.srv.registrar_consumidor()
            ini = time.monotonic()
            self.assertEqual(_post(self.srv.porta, _pedido())[1]["motivo"], "timeout")
            self.assertLess(time.monotonic() - ini, 2.0)
        finally:
            mcp_voz.TIMEOUT_MAX_SERVIDOR = antigo

    def test_cliente_desistiu_nao_quebra(self):  # item 10
        self.srv.timeout_permissao = 0.3
        self.srv.registrar_consumidor()
        corpo = json.dumps(_pedido()).encode()
        s = socket.create_connection(("127.0.0.1", self.srv.porta), timeout=2)
        s.sendall(b"POST /permissao HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                  + f"Content-Length: {len(corpo)}\r\n\r\n".encode() + corpo)
        self._esperar_pendente()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))  # RST
        erro = io.StringIO()
        with contextlib.redirect_stderr(erro):
            s.close()
            time.sleep(0.6)
        self.assertNotIn("Exception", erro.getvalue())
        # Servidor segue de pé e atende o próximo.
        t, res = _em_thread(_post, self.srv.porta, _pedido())
        p = self._esperar_pendente()
        self.srv.responder(p.id, "deny")
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(res["v"][1]["decisao"], "deny")

    def test_timeout_ask_e_proximo_aceito(self):
        self.srv.timeout_permissao = 0.2
        self.srv.registrar_consumidor()
        st, r = _post(self.srv.porta, _pedido())
        self.assertEqual((st, r), (200, {"decisao": "ask", "motivo": "timeout"}))
        self.assertFalse(self.srv.tem_pedido.is_set())
        self.assertIsNone(self.srv.pedido_pendente())
        # Próximo pedido entra e é decidido normalmente.
        self.srv.timeout_permissao = 5
        t, res = _em_thread(_post, self.srv.porta, _pedido())
        p = self._esperar_pendente()
        self.srv.responder(p.id, "allow")
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(res["v"][1], {"decisao": "allow", "motivo": "voz"})

    def test_responder_depois_do_timeout_nao_muda_nada(self):
        self.srv.timeout_permissao = 0.2
        self.srv.registrar_consumidor()
        t, res = _em_thread(_post, self.srv.porta, _pedido())
        p = self._esperar_pendente()
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(res["v"][1]["motivo"], "timeout")
        self.assertTrue(self.srv.expirado(p.id))
        self.assertFalse(self.srv.responder(p.id, "allow"))

    def test_segundo_simultaneo_ocupado(self):
        self.srv.registrar_consumidor()
        t1, res1 = _em_thread(_post, self.srv.porta, _pedido())
        p = self._esperar_pendente()
        ini = time.monotonic()
        self.assertEqual(_post(self.srv.porta, _pedido("ls")),
                         (200, {"decisao": "ask", "motivo": "ocupado"}))
        self.assertLess(time.monotonic() - ini, 1.0)
        self.assertEqual(self.srv.pedido_pendente(), p)
        self.assertTrue(self.srv.tem_pedido.is_set())
        self.srv.responder(p.id, "deny")
        t1.join(3)
        self.assertFalse(t1.is_alive())
        self.assertEqual(res1["v"][1], {"decisao": "deny", "motivo": "voz"})

    def test_responder_id_errado(self):
        self.srv.registrar_consumidor()
        t, res = _em_thread(_post, self.srv.porta, _pedido())
        p = self._esperar_pendente()
        self.assertFalse(self.srv.responder("0" * 32, "allow"))
        self.assertTrue(self.srv.expirado("0" * 32))
        self.assertEqual(self.srv.pedido_pendente(), p)
        self.assertTrue(self.srv.tem_pedido.is_set())
        self.assertTrue(self.srv.responder(p.id, "deny"))
        self.assertFalse(self.srv.responder(p.id, "allow"))  # já respondido
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(res["v"][1]["decisao"], "deny")

    def test_desregistrar_libera_pendente(self):
        self.srv.registrar_consumidor()
        t, res = _em_thread(_post, self.srv.porta, _pedido())
        self._esperar_pendente()
        self.srv.registrar_consumidor(False)
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(res["v"][1]["decisao"], "ask")
        self.assertFalse(self.srv.tem_pedido.is_set())

    def test_parar_libera_pendente(self):
        self.srv.registrar_consumidor()
        t, res = _em_thread(_post, self.srv.porta, _pedido())
        self._esperar_pendente()
        self.srv.parar()
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(res["v"][1]["decisao"], "ask")
        self.assertFalse(self.srv.tem_pedido.is_set())

    def test_logs_nunca_tem_comando(self):
        self.srv.registrar_consumidor()
        cmds = [f"echo {MARCADOR}", f"ls {MARCADOR}"]
        for cmd, dec in zip(cmds, ("allow", "deny")):
            t, _ = _em_thread(_post, self.srv.porta,
                              _pedido(cmd, cwd=f"/home/{MARCADOR}"))
            p = self._esperar_pendente()
            self.srv.responder(p.id, dec)
            t.join(3)
        self.srv.timeout_permissao = 0.2
        _post(self.srv.porta, _pedido(f"cat {MARCADOR}"))
        log = self.saida.getvalue()
        self.assertIn("🔐 pedido de permissão (comando)", log)
        self.assertIn("allow", log)
        self.assertIn("deny", log)
        self.assertIn("timeout", log)
        self.assertNotIn(MARCADOR, log)
        self.assertNotIn("Aprova", log)


class TestDesativadoNaoLoga(_Base):
    cfg = None

    def test_desativado_sem_log(self):  # item 11
        self.assertEqual(_post(self.srv.porta, _pedido())[1]["motivo"], "desativado")
        self.assertEqual(self.saida.getvalue(), "")


class TestLeituraLenta(unittest.TestCase):
    def test_corpo_incompleto_fecha_por_timeout(self):  # item 9
        antigo = mcp_voz.TIMEOUT_LEITURA
        self.assertEqual(antigo, 5)
        mcp_voz.TIMEOUT_LEITURA = 0.3
        try:
            srv = mcp_voz.ServidorAvisos(_VozFalsa(), porta=0, permissoes_cfg=CFG_ATIVO)
        finally:
            mcp_voz.TIMEOUT_LEITURA = antigo
        try:
            with socket.create_connection(("127.0.0.1", srv.porta), timeout=3) as s:
                s.sendall(b"POST /permissao HTTP/1.1\r\nHost: x\r\n"
                          b"Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{")
                ini = time.monotonic()
                try:
                    dados = s.recv(4096)
                except OSError:
                    dados = b""
                self.assertLess(time.monotonic() - ini, 2.0)
                self.assertNotIn(b" 200 ", dados)
        finally:
            srv.parar()


class TestIniciarServidor(unittest.TestCase):
    def test_passa_config_de_permissoes(self):
        cfg = {"mcp_voz": {"ativo": True, "porta": 0},
               "permissoes": {"ativo": True, "timeout_hook": 7}}
        srv = mcp_voz.iniciar_servidor(cfg, _VozFalsa(), lambda: False)
        try:
            self.assertEqual(srv.timeout_permissao, 7)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(_post(srv.porta, _pedido())[1]["motivo"], "sem_consumidor")
        finally:
            srv.parar()


class _ServidorFake:
    """Responde POST com um corpo fixo e guarda o que recebeu."""

    def __init__(self, resposta: bytes, status: int = 200, atraso: float = 0.0):
        self.recebido: list[dict] = []
        dono = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a):
                return

            def do_POST(self):
                tam = int(self.headers.get("Content-Length") or 0)
                bruto = self.rfile.read(tam)
                dono.tamanhos.append(tam)
                dono.recebido.append(json.loads(bruto))
                time.sleep(atraso)
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(resposta)))
                    self.end_headers()
                    self.wfile.write(resposta)
                except OSError:
                    pass

        self.tamanhos: list[int] = []
        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.porta = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()

    def parar(self):
        self.http.shutdown()
        self.http.server_close()


class TestClientePedirPermissao(unittest.TestCase):
    def _porta_fechada(self) -> int:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        porta = s.getsockname()[1]
        s.close()
        return porta

    def test_servico_inexistente_ask(self):
        self.assertEqual(mcp_voz.pedir_permissao(
            "claude", "Bash", {"command": "ls"}, porta=self._porta_fechada(), timeout=2), "ask")

    def test_respostas_ruins_viram_ask(self):
        for corpo, status in ((b"lixo", 200), (b"[1]", 200), (b'{"decisao": "ALLOW"}', 200),
                              (b'{"decisao": "sim"}', 200), (b'{"x": 1}', 200),
                              (b'{"decisao": "allow"}', 500)):
            fake = _ServidorFake(corpo, status)
            try:
                self.assertEqual(mcp_voz.pedir_permissao(
                    "claude", "Bash", {"command": "ls"}, porta=fake.porta, timeout=2),
                    "ask", corpo)
            finally:
                fake.parar()

    def test_timeout_ask(self):
        fake = _ServidorFake(b'{"decisao": "allow"}', atraso=1.0)
        try:
            self.assertEqual(mcp_voz.pedir_permissao(
                "claude", "Bash", {"command": "ls"}, porta=fake.porta, timeout=0.2), "ask")
        finally:
            fake.parar()

    def test_decisoes_validas_e_corpo_enviado(self):
        for dec in ("allow", "deny", "ask"):
            fake = _ServidorFake(json.dumps({"decisao": dec, "motivo": "voz"}).encode())
            try:
                self.assertEqual(mcp_voz.pedir_permissao(
                    "claude", "Bash", {"command": "git status", "timeout": 5,
                                       "description": "Status", "outra": "x"},
                    cwd="/home/x/proj", porta=fake.porta, timeout=2), dec)
                self.assertEqual(fake.recebido[-1], {
                    "origem": "claude", "ferramenta": "Bash",
                    "entrada": {"command": "git status", "description": "Status"},
                    "cwd": "/home/x/proj"})
            finally:
                fake.parar()

    def test_corte_e_chaves_filtradas(self):
        chaves = ("command", "CommandLine", "description", "file_path", "notebook_path",
                  "TargetFile", "path", "AbsolutePath", "url")
        entrada = {k: "ls " + "a" * 2000 for k in chaves}
        entrada.update({"content": "x" * 50, "old_string": "y", "n": 3})
        e = mcp_voz.filtrar_entrada(entrada)
        self.assertEqual(set(e), set(chaves))
        for v in e.values():
            self.assertLessEqual(len(v), 512)
            self.assertGreater(len(v), 60)
            self.assertTrue(v.startswith("…") and v.endswith("…"))
        # Cortado continua NÃO aprovável por voz (comando, arquivo e url).
        self.assertFalse(permissoes.aprovavel_por_voz("Bash", {"command": e["command"]}))
        # Cadeia "&&" cortada também não: a MARCA_CORTE reprova o comando inteiro.
        for cadeia in ("ls && " + "a" * 600, "git status && " + "b" * 600 + " && pwd"):
            corte = mcp_voz.filtrar_entrada({"command": cadeia})["command"]
            self.assertIn("…", corte)
            self.assertFalse(permissoes.aprovavel_por_voz("Bash", {"command": corte}))
        self.assertFalse(permissoes.aprovavel_por_voz("Bash", {"command": "ls && echo a…"}))
        # Caminho de arquivo não tem limite de tamanho em permissoes: é a MARCA_CORTE
        # (não-ASCII) que reprova o caminho cortado.
        self.assertTrue(permissoes.aprovavel_por_voz(
            "Write", {"file_path": "a" * 600}, "/home/x"))
        self.assertFalse(permissoes.aprovavel_por_voz(
            "Write", mcp_voz.filtrar_entrada({"file_path": "a" * 600}), "/home/x"))
        self.assertFalse(permissoes.aprovavel_por_voz(
            "WebFetch", mcp_voz.filtrar_entrada({"url": "https://" + "a" * 600 + ".com"})))
        # Curto passa intacto.
        self.assertEqual(mcp_voz.filtrar_entrada({"command": "git status"}),
                         {"command": "git status"})
        self.assertEqual(mcp_voz.filtrar_entrada("não é dict"), {})
        # Valor não-str numa chave conhecida vira None (o servidor reprova); sandbox viaja.
        self.assertEqual(mcp_voz.filtrar_entrada({"command": ["git", "status"], "n": 1}),
                         {"command": None})
        self.assertEqual(mcp_voz.filtrar_entrada({"command": "ls", "dangerouslyDisableSandbox": 1}),
                         {"command": "ls", "dangerouslyDisableSandbox": True})
        self.assertEqual(mcp_voz.filtrar_entrada({"command": "ls", "dangerouslyDisableSandbox": False}),
                         {"command": "ls"})

    def test_url_cortada_nao_aprova_host_errado(self):
        longa = "https://github.com:" + "1" * 600 + "@evil.example/x"
        e = mcp_voz.filtrar_entrada({"url": longa})
        self.assertTrue(e["url"].startswith("…"))
        self.assertFalse(permissoes.aprovavel_por_voz("WebFetch", e))
        # Marca no início (item 1a): o valor cortado nem tem mais esquema http(s).
        self.assertNotIn(urlsplit(e["url"]).scheme, ("http", "https"))
        self.assertFalse(permissoes.aprovavel_por_voz(
            "WebFetch", {"url": "https://user@github.com/"}))

    def test_corpo_sempre_cabe_em_4096(self):
        chaves = ("command", "CommandLine", "description", "file_path", "notebook_path",
                  "TargetFile", "path", "AbsolutePath", "url")
        # Caracteres de controle viram \u00XX (6 bytes) no JSON: pior caso.
        entrada = {k: "\x01" * 3000 for k in chaves}
        fake = _ServidorFake(b'{"decisao": "deny"}')
        try:
            self.assertEqual(mcp_voz.pedir_permissao(
                "claude" * 50, "Bash" * 100, entrada, cwd="/" + "\x02" * 3000,
                porta=fake.porta, timeout=2), "deny")
            self.assertLessEqual(fake.tamanhos[-1], 4096)
        finally:
            fake.parar()

    def test_ponta_a_ponta_com_servidor_real(self):
        with contextlib.redirect_stdout(io.StringIO()):
            srv = mcp_voz.ServidorAvisos(_VozFalsa(), porta=0, permissoes_cfg=CFG_ATIVO)
            try:
                srv.registrar_consumidor()
                t, res = _em_thread(lambda: mcp_voz.pedir_permissao(
                    "claude", "Bash", {"command": "ls " + "b" * 900},
                    cwd="/home/x", porta=srv.porta, timeout=5))
                self.assertTrue(srv.tem_pedido.wait(2))
                p = srv.pedido_pendente()
                self.assertFalse(p.aprovavel)
                self.assertLessEqual(len(srv._pendente.entrada["command"]), 512)
                srv.responder(p.id, "deny")
                t.join(3)
                self.assertEqual(res["v"], "deny")
            finally:
                srv.parar()


class _VozInterrompivel:
    """Voz falsa com a assinatura das reais: fala "longa" até `parar` ser setado (ou um
    limite) e devolve True se foi interrompida."""

    def __init__(self, duracao: float = 5.0):
        self.duracao = duracao
        self.falas: list[str] = []
        self.paradas: list[threading.Event | None] = []
        self.interrompidas: list[bool] = []
        self.comecou = threading.Event()
        self.terminou = threading.Event()

    def falar(self, texto, ao_nivel=None, parar=None) -> bool:
        self.falas.append(texto)
        self.paradas.append(parar)
        self.comecou.set()
        interrompida = parar.wait(self.duracao) if parar is not None else False
        self.interrompidas.append(bool(interrompida))
        self.terminou.set()
        return bool(interrompida)


class TestAvisoCedePermissao(unittest.TestCase):
    """Pedido de permissão passa na frente de aviso externo: o aviso em curso é
    interrompido e volta inteiro à fila de adiados (urgentes primeiro)."""

    def setUp(self):
        self.saida = io.StringIO()
        self._redir = contextlib.redirect_stdout(self.saida)
        self._redir.__enter__()
        self.voz = _VozInterrompivel()
        self.srv = mcp_voz.ServidorAvisos(self.voz, porta=0, permissoes_cfg=CFG_ATIVO)
        self.srv.registrar_consumidor()

    def tearDown(self):
        self.srv.parar()
        self._redir.__exit__(None, None, None)

    def _pedir(self):
        t, res = _em_thread(_post, self.srv.porta, _pedido())
        self.assertTrue(self.srv.tem_pedido.wait(2))
        return t, res

    def _responder(self, t):
        p = self.srv.pedido_pendente()
        self.assertTrue(self.srv.responder(p.id, "deny"))
        t.join(3)

    def test_aviso_em_curso_e_interrompido_e_volta_a_fila(self):
        self.srv.receber(f"aviso longo {MARCADOR}")
        self.assertTrue(self.voz.comecou.wait(2))
        t0 = time.monotonic()
        t, _ = self._pedir()
        self.assertTrue(self.voz.terminou.wait(2))
        # O consumidor consegue a trava logo, sem esperar o aviso inteiro.
        self.assertTrue(mcp_voz.TRAVA_FALA.acquire(timeout=1))
        mcp_voz.TRAVA_FALA.release()
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertEqual(self.voz.interrompidas, [True])
        self.assertEqual(self.srv._adiados, [f"aviso longo {MARCADOR}"])
        self.assertEqual(self.srv._n_urgentes, 0)
        # Depois do atendimento, drenar_fila fala o aviso inteiro de novo.
        self._responder(t)
        self.voz.terminou.clear()
        self.voz.duracao = 0.01
        self.assertEqual(self.srv.drenar_fila(), 1)
        self.srv._fila_fala.join()
        self.assertEqual(self.voz.falas, [f"aviso longo {MARCADOR}"] * 2)
        self.assertEqual(self.voz.interrompidas, [True, False])
        self.assertNotIn(MARCADOR, self.saida.getvalue())

    def _interromper_com_adiados(self, texto: str, prioridade: str):
        with self.srv._lock:
            self.srv._adiados[:] = ["U1", "N1"]
            self.srv._n_urgentes = 1
        self.srv.receber(texto, prioridade)
        self.assertTrue(self.voz.comecou.wait(2))
        t, _ = self._pedir()
        self.assertTrue(self.voz.terminou.wait(2))
        self.srv._fila_fala.join()
        self._responder(t)

    def test_interrompido_urgente_entra_depois_dos_urgentes(self):
        self._interromper_com_adiados("U2", "urgente")
        self.assertEqual(self.srv._adiados, ["U1", "U2", "N1"])
        self.assertEqual(self.srv._n_urgentes, 2)

    def test_interrompido_normal_vai_para_o_fim(self):
        self._interromper_com_adiados("N2", "normal")
        self.assertEqual(self.srv._adiados, ["U1", "N1", "N2"])
        self.assertEqual(self.srv._n_urgentes, 1)

    def test_pedido_ja_pendente_adia_sem_falar(self):
        t, _ = self._pedir()
        self.assertEqual(self.srv.receber("aviso", "urgente")["status"], "falando")
        self.srv._fila_fala.join()
        self.assertEqual(self.voz.falas, [])
        self.assertEqual(self.srv._adiados, ["aviso"])
        self.assertEqual(self.srv._n_urgentes, 1)
        self._responder(t)

    def test_sem_pedido_fala_inteiro_uma_vez(self):
        self.voz.duracao = 0.05
        self.srv.receber("aviso normal")
        self.srv._fila_fala.join()
        self.assertEqual(self.voz.falas, ["aviso normal"])
        self.assertEqual(self.voz.interrompidas, [False])
        self.assertIs(self.voz.paradas[0], self.srv.tem_pedido)
        self.assertEqual(self.srv._adiados, [])


if __name__ == "__main__":
    unittest.main()
