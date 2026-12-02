"""Testes dos hooks de permissão por voz (Bloco C4): rodam os scripts como subprocess
contra um servidor HTTP falso em porta 0 (nunca a 8766 do serviço real)."""

import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
CLAUDE = PASTA / "hooks" / "claude_permissao.py"
ANTI = PASTA / "hooks" / "antigravity_pretooluse.py"
MARCADOR = "segredo-marcador-xyz"


class _Fake:
    def __init__(self, resposta=b'{"decisao": "allow"}', status=200, gotejar=False):
        self.corpos: list[dict] = []
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                fake.corpos.append(json.loads(self.rfile.read(n)))
                self.send_response(status)
                if gotejar:  # promete 1000 bytes e manda 1 a cada 0,5 s (timeout por socket nunca estoura)
                    self.send_header("Content-Length", "1000")
                    self.end_headers()
                    try:
                        for _ in range(40):
                            self.wfile.write(b" ")
                            self.wfile.flush()
                            time.sleep(0.5)
                    except OSError:
                        pass
                    return
                self.send_header("Content-Length", str(len(resposta)))
                self.end_headers()
                self.wfile.write(resposta)

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.porta = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def fechar(self):
        self.srv.shutdown()
        self.srv.server_close()


SISTEMA = "/usr/bin/python3"
# (nome, argv do interpretador): o python do venv e, quando existir, o do sistema isolado (-I)
INTERPRETES = [("venv", [sys.executable])]
if os.path.exists(SISTEMA):
    INTERPRETES.append(("sistema-I", [SISTEMA, "-I"]))


def _rodar(script, stdin, porta, interp=None, extra_env=None, timeout=40):
    env = {**os.environ, "JARVIS_PERMISSAO_PORTA": str(porta), **(extra_env or {})}
    dados = stdin if isinstance(stdin, bytes) else (stdin if isinstance(stdin, str) else json.dumps(stdin)).encode()
    return subprocess.run([*(interp or [sys.executable]), str(script)], input=dados,
                          capture_output=True, env=env, timeout=timeout)


def _porta_fechada():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _dec(d):
    return json.dumps({"decisao": d}).encode()


def _claude_payload(**kw):
    p = {"session_id": "s", "cwd": "/tmp/proj", "permission_mode": "default",
         "hook_event_name": "PermissionRequest", "tool_name": "Bash",
         "tool_input": {"command": "npm test", "description": "d", "extra": "x"}}
    p.update(kw)
    return p


def _anti_payload(**kw):
    p = {"conversationId": "c", "hookEventName": "PreToolUse", "cwd": "/tmp/proj",
         "toolCall": {"id": "1", "name": "run_command",
                      "args": {"CommandLine": "npm test", "Cwd": "/x", "outro": "y"}}}
    p.update(kw)
    return p


class TestClaude(unittest.TestCase):
    def _com(self, resp, status=200, payload=None):
        f = _Fake(resp, status)
        self.addCleanup(f.fechar)
        r = _rodar(CLAUDE, payload or _claude_payload(), f.porta)
        return f, r

    def test_allow(self):
        for nome, interp in INTERPRETES:
            with self.subTest(nome):
                f = _Fake(_dec("allow"))
                self.addCleanup(f.fechar)
                r = _rodar(CLAUDE, _claude_payload(), f.porta, interp)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(json.loads(r.stdout), {"hookSpecificOutput": {
                    "hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}})

    def test_deny(self):
        for nome, interp in INTERPRETES:
            with self.subTest(nome):
                f = _Fake(_dec("deny"))
                self.addCleanup(f.fechar)
                r = _rodar(CLAUDE, _claude_payload(), f.porta, interp)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(json.loads(r.stdout), {"hookSpecificOutput": {
                    "hookEventName": "PermissionRequest",
                    "decision": {"behavior": "deny", "message": "Negado por voz pelo usuário."}}})

    def test_ask_vazio(self):
        for nome, interp in INTERPRETES:
            with self.subTest(nome):
                f = _Fake(_dec("ask"))
                self.addCleanup(f.fechar)
                r = _rodar(CLAUDE, _claude_payload(), f.porta, interp)
                self.assertEqual((r.returncode, r.stdout), (0, b""))

    def test_lixo_e_500_vazio(self):
        for resp, st in ((b"lixo", 200), (_dec("allow"), 500)):
            _, r = self._com(resp, st)
            self.assertEqual((r.returncode, r.stdout), (0, b""))

    def test_respostas_erradas_vazio(self):
        erradas = (b'{"decisao":"Allow"}', b'["allow"]', b'{"decisao":1}', b'{"decisao":null}',
                   b'{"decisao":"allow","x":"' + b"a" * 5000 + b'"}')
        for resp in erradas:
            with self.subTest(resp=resp[:30]):
                _, r = self._com(resp)
                self.assertEqual((r.returncode, r.stdout), (0, b""))

    def test_prazo_total_resposta_gotejada(self):
        f = _Fake(gotejar=True)
        self.addCleanup(f.fechar)
        t = time.monotonic()
        r = _rodar(CLAUDE, _claude_payload(), f.porta, extra_env={"JARVIS_PERMISSAO_PRAZO": "2"})
        self.assertLess(time.monotonic() - t, 6)
        self.assertEqual((r.returncode, r.stdout), (0, b""))

    def test_stdin_acima_do_limite(self):
        f = _Fake()
        self.addCleanup(f.fechar)
        grande = _claude_payload(tool_input={"command": "x" * (9 * 1024 * 1024)})
        r = _rodar(CLAUDE, grande, f.porta)
        self.assertEqual((r.returncode, r.stdout), (0, b""))
        self.assertEqual(f.corpos, [])

    def test_write_grande_sem_content(self):
        f, _ = self._com(_dec("allow"), payload=_claude_payload(
            tool_name="Write", tool_input={"file_path": "/tmp/a", "content": "x" * 500_000}))
        self.assertNotIn("content", f.corpos[0]["entrada"])
        self.assertLess(len(json.dumps(f.corpos[0])), 4096)

    def test_porta_fechada_rapido(self):
        t = time.monotonic()
        r = _rodar(CLAUDE, _claude_payload(), _porta_fechada())
        self.assertLess(time.monotonic() - t, 5)
        self.assertEqual((r.returncode, r.stdout), (0, b""))

    def test_stdin_invalido(self):
        f = _Fake()
        self.addCleanup(f.fechar)
        for s in (b"", b"nao json", b"[1,2]", b'"x"', b"\xff\xfe"):
            r = _rodar(CLAUDE, s, f.porta)
            self.assertEqual((r.returncode, r.stdout), (0, b""), s)
        self.assertEqual(f.corpos, [])

    def test_tool_input_nao_dict(self):
        f, r = self._com(_dec("allow"), payload=_claude_payload(tool_input="rm -rf /"))
        self.assertEqual(f.corpos[0]["entrada"], {})
        self.assertEqual(json.loads(r.stdout)["hookSpecificOutput"]["decision"]["behavior"], "allow")

    def test_corpo_filtrado(self):
        f, _ = self._com(_dec("allow"))
        c = f.corpos[0]
        self.assertEqual((c["origem"], c["ferramenta"], c["cwd"]), ("claude", "Bash", "/tmp/proj"))
        self.assertEqual(c["entrada"]["command"], "npm test")
        self.assertNotIn("extra", c["entrada"])

    def test_sem_comando_no_stderr(self):
        f, r = self._com(_dec("allow"), payload=_claude_payload(tool_input={"command": MARCADOR}))
        self.assertNotIn(MARCADOR.encode(), r.stderr)
        self.assertNotIn(MARCADOR.encode(), r.stdout)


class TestAntigravity(unittest.TestCase):
    def _com(self, resp, status=200, payload=None):
        f = _Fake(resp, status)
        self.addCleanup(f.fechar)
        return f, _rodar(ANTI, payload if payload is not None else _anti_payload(), f.porta)

    def _dec_saida(self, r):
        self.assertEqual(r.returncode, 0)
        d = json.loads(r.stdout)
        self.assertIsInstance(d["decision"], str)
        return d["decision"]

    def test_allow_deny_ask(self):
        for nome, interp in INTERPRETES:
            for d in ("allow", "deny", "ask"):
                with self.subTest(nome, d=d):
                    f = _Fake(_dec(d))
                    self.addCleanup(f.fechar)
                    r = _rodar(ANTI, _anti_payload(), f.porta, interp)
                    self.assertEqual(self._dec_saida(r), d)

    def test_respostas_erradas_ask(self):
        erradas = (b'{"decisao":"Allow"}', b'["allow"]', b'{"decisao":1}',
                   b'{"decisao":"allow","x":"' + b"a" * 5000 + b'"}')
        for resp in erradas:
            with self.subTest(resp=resp[:30]):
                _, r = self._com(resp)
                self.assertEqual(self._dec_saida(r), "ask")

    def test_prazo_total_resposta_gotejada(self):
        f = _Fake(gotejar=True)
        self.addCleanup(f.fechar)
        t = time.monotonic()
        r = _rodar(ANTI, _anti_payload(), f.porta, extra_env={"JARVIS_PERMISSAO_PRAZO": "2"})
        self.assertLess(time.monotonic() - t, 6)
        self.assertEqual(self._dec_saida(r), "ask")

    def test_stdin_acima_do_limite(self):
        f = _Fake()
        self.addCleanup(f.fechar)
        p = _anti_payload()
        p["toolCall"]["args"]["CommandLine"] = "x" * (9 * 1024 * 1024)
        self.assertEqual(self._dec_saida(_rodar(ANTI, p, f.porta)), "ask")
        self.assertEqual(f.corpos, [])

    def test_erros_viram_ask(self):
        for resp, st in ((b"lixo", 200), (_dec("allow"), 500)):
            _, r = self._com(resp, st)
            self.assertEqual(json.loads(r.stdout), {"decision": "ask", "reason": "Confirme na tela."})
        r = _rodar(ANTI, _anti_payload(), _porta_fechada())
        self.assertEqual(self._dec_saida(r), "ask")

    def test_stdin_invalido(self):
        f = _Fake()
        self.addCleanup(f.fechar)
        for s in (b"", b"nao json", b"[1]", b"\xff"):
            self.assertEqual(self._dec_saida(_rodar(ANTI, s, f.porta)), "ask")
        self.assertEqual(f.corpos, [])

    def test_toolcall_ausente_ou_ruim(self):
        f = _Fake()
        self.addCleanup(f.fechar)
        p = _anti_payload()
        del p["toolCall"]
        self.assertEqual(self._dec_saida(_rodar(ANTI, p, f.porta)), "ask")
        self.assertEqual(self._dec_saida(_rodar(ANTI, _anti_payload(toolCall="x"), f.porta)), "ask")
        self.assertEqual(f.corpos, [])

    def test_corpo(self):
        f, _ = self._com(_dec("allow"))
        c = f.corpos[0]
        self.assertEqual((c["origem"], c["ferramenta"], c["cwd"]), ("antigravity", "run_command", "/tmp/proj"))
        self.assertEqual(c["entrada"]["CommandLine"], "npm test")
        self.assertNotIn("outro", c["entrada"])

    def test_sem_comando_no_stderr(self):
        p = _anti_payload()
        p["toolCall"]["args"]["CommandLine"] = MARCADOR
        _, r = self._com(_dec("allow"), payload=p)
        self.assertNotIn(MARCADOR.encode(), r.stderr)
        self.assertNotIn(MARCADOR.encode(), r.stdout)


class TestPorta(unittest.TestCase):
    def test_porta_e_prazo_env(self):
        sys.path.insert(0, str(PASTA / "hooks"))
        self.addCleanup(sys.path.remove, str(PASTA / "hooks"))
        import claude_permissao as m
        import antigravity_pretooluse as a
        for mod in (m, a):
            self.assertEqual(mod.prazo_do_ambiente({}), 27)
            self.assertEqual(mod.prazo_do_ambiente({"JARVIS_PERMISSAO_PRAZO": "2"}), 2)
            for ruim in ("0", "28", "abc", "-1", "", "1.5"):
                self.assertEqual(mod.prazo_do_ambiente({"JARVIS_PERMISSAO_PRAZO": ruim}), 27)
            padrao = mod.porta_do_ambiente({})
            self.assertEqual(mod.porta_do_ambiente({"JARVIS_PERMISSAO_PORTA": "4321"}), 4321)
            for ruim in ("0", "65536", "abc", "-1", "", "12.5"):
                self.assertEqual(mod.porta_do_ambiente({"JARVIS_PERMISSAO_PORTA": ruim}), padrao)


if __name__ == "__main__":
    unittest.main()
