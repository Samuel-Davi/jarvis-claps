"""Testes do cliente ClaudeCLI (stdin/stdout): processo falso, nunca chama o `claude` real."""

import io
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.llm import claude_cli, llm_nuvem  # noqa: E402

CFG_C = {
    "modelo": "sonnet",
    "effort": "low",
    "timeout_s": 1.0,
    "pausa_falha_s": 60,
    "uso_max": 0.90,
}


def _ev_delta(texto: str) -> str:
    return json.dumps({
        "type": "stream_event",
        "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": texto}},
    }) + "\n"


def _ev_result(is_error: bool = False, **extras) -> str:
    return json.dumps({"type": "result", "is_error": is_error, **extras}) + "\n"


def _ev_limite(info) -> str:
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": info}) + "\n"


class _Relogio:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class _StdinFalso(io.StringIO):
    def __init__(self) -> None:
        super().__init__()
        self.texto_escrito = ""

    def conteudo(self) -> str:
        return self.texto_escrito if self.closed else self.getvalue()

    def close(self) -> None:
        if not self.closed:
            self.texto_escrito = self.getvalue()
        super().close()


class _StdoutFalso:
    def __init__(self, linhas: list[str], travar: threading.Event | None = None,
                 atraso_s: float = 0.0) -> None:
        self._linhas = list(linhas)
        self._travar = travar
        self._atraso_s = atraso_s
        self.fechado = False

    def __iter__(self):
        for linha in self._linhas:
            if self.fechado:
                break
            if self._atraso_s > 0:
                if self._travar is not None:
                    if self._travar.wait(timeout=self._atraso_s):
                        break
                else:
                    time.sleep(self._atraso_s)
                if self.fechado:
                    break
            yield linha
        if self._travar is not None and not self.fechado:
            self._travar.wait(timeout=5)

    def close(self) -> None:
        self.fechado = True
        if self._travar is not None:
            self._travar.set()


class _ProcFalso:
    def __init__(self, linhas: list[str] | None = None, *,
                 codigo_poll: int | None = None, travar: bool = False,
                 atraso_s: float = 0.0) -> None:
        self._travar = threading.Event() if (travar or atraso_s > 0) else None
        self.stdin = _StdinFalso()
        self.stdout = _StdoutFalso(linhas or [], self._travar, atraso_s=atraso_s)
        self._codigo_poll = codigo_poll
        self.chamadas: list[str] = []

    def poll(self) -> int | None:
        self.chamadas.append("poll")
        return self._codigo_poll

    def kill(self) -> None:
        self.chamadas.append("kill")
        self._codigo_poll = -9
        if self._travar is not None:
            self._travar.set()

    def wait(self, timeout: float | None = None) -> int:
        self.chamadas.append("wait")
        return self._codigo_poll if self._codigo_poll is not None else 0


def _criar_executavel(caminho: Path) -> Path:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text("#!/bin/sh\n", encoding="utf-8")
    caminho.chmod(caminho.stat().st_mode | stat.S_IXUSR)
    return caminho


class TestClaudeCLI(unittest.TestCase):
    def _cli(self, abrir, cfg=None, binario="/usr/bin/claude", relogio=None):
        cli = claude_cli.ClaudeCLI(
            cfg if cfg is not None else CFG_C,
            binario,
            abrir=abrir,
            relogio=relogio or _Relogio(),
        )
        self.addCleanup(cli._dir_tmp.cleanup)
        return cli

    def test_pedacos_saem_na_ordem(self):
        proc = _ProcFalso([
            "nao-e-json\n",
            json.dumps({"type": "system", "subtype": "init"}) + "\n",
            _ev_delta("Oi"),
            _ev_delta(", "),
            _ev_delta("senhor."),
            _ev_result(False),
        ])
        cli = self._cli(lambda *a, **kw: proc, binario="/usr/local/bin/claude")
        pedacos = list(cli.pedir_stream({"messages": [{"role": "user", "content": "olá"}]}))
        self.assertEqual(pedacos, ["Oi", ", ", "senhor."])
        self.assertIn("kill", proc.chamadas)
        self.assertIn("wait", proc.chamadas)
        self.assertTrue(proc.stdin.closed)
        self.assertTrue(proc.stdout.fechado)

    def test_nada_pessoal_na_linha_de_comando(self):
        chamadas = []
        proc = _ProcFalso([_ev_delta("ok"), _ev_result(False)])

        def abrir(cmd, **kw):
            chamadas.append((cmd, kw))
            return proc

        cli = self._cli(abrir, binario="/opt/bin/claude")
        msgs = [
            {"role": "system", "content": "Regras: fato secreto do usuário."},
            {"role": "user", "content": "Qual é o segredo?"},
        ]
        self.assertEqual(list(cli.pedir_stream({"messages": msgs})), ["ok"])
        cmd, kw = chamadas[0]
        for arg in cmd:
            self.assertNotIn("fato secreto", arg)
            self.assertNotIn("segredo", arg)
        self.assertIn(claude_cli.SISTEMA_FIXO, cmd)
        self.assertEqual(kw["cwd"], cli._dir_tmp.name)
        enviado = json.loads(proc.stdin.conteudo().strip())
        self.assertEqual(enviado["type"], "user")
        self.assertEqual(enviado["message"]["role"], "user")
        self.assertIn("fato secreto", enviado["message"]["content"])

    def test_ambiente_minimo(self):
        envs = []
        proc = _ProcFalso([_ev_delta("ok"), _ev_result(False)])

        def abrir(cmd, **kw):
            envs.append(kw["env"])
            return proc

        env_sujo = {
            "HOME": "/home/teste",
            "LANG": "pt_BR.UTF-8",
            "PATH": "/usr/bin:/bin",
            "ANTHROPIC_API_KEY": "sk-ant-segredo",
            "GEMINI_API_KEY": "gemini-segredo",
        }
        with mock.patch.dict(os.environ, env_sujo, clear=True):
            cli = self._cli(abrir, binario="/opt/nvm/bin/claude")
            list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
        self.assertEqual(set(envs[0]), {"HOME", "PATH", "LANG"})
        self.assertEqual(envs[0]["HOME"], "/home/teste")
        self.assertEqual(envs[0]["LANG"], "pt_BR.UTF-8")
        self.assertEqual(envs[0]["PATH"], "/opt/nvm/bin:/usr/bin:/bin")

        # Sem LANG no ambiente: cai para C.UTF-8
        envs.clear()
        proc2 = _ProcFalso([_ev_delta("ok"), _ev_result(False)])
        with mock.patch.dict(os.environ, {"HOME": "/home/teste"}, clear=True):
            cli2 = self._cli(
                lambda cmd, **kw: (envs.append(kw["env"]) or proc2),
                binario="/opt/nvm/bin/claude",
            )
            list(cli2.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
        self.assertEqual(set(envs[0]), {"HOME", "PATH", "LANG"})
        self.assertEqual(envs[0]["LANG"], "C.UTF-8")

    def test_montar_texto(self):
        com_troca = claude_cli.montar_texto([
            {"role": "system", "content": "Seja breve."},
            {"role": "user", "content": "Oi"},
            {"role": "assistant", "content": "Olá, senhor."},
            {"role": "user", "content": "Que horas são?"},
        ])
        esperado = (
            "<instrucoes>\nSeja breve.\n</instrucoes>\n\n"
            "<conversa>\nSenhor: Oi\nJarvis: Olá, senhor.\n</conversa>\n\n"
            "<pergunta>\nQue horas são?\n</pergunta>"
        )
        self.assertEqual(com_troca, esperado)

        sem_troca = claude_cli.montar_texto([
            {"role": "system", "content": "Seja breve."},
            {"role": "user", "content": "Bom dia"},
        ])
        self.assertEqual(
            sem_troca,
            "<instrucoes>\nSeja breve.\n</instrucoes>\n\n<pergunta>\nBom dia\n</pergunta>",
        )
        self.assertNotIn("<conversa>", sem_troca)

    def test_usa_a_reserva_e_abre_outra(self):
        p1 = _ProcFalso([_ev_delta("da reserva"), _ev_result(False)])
        p2 = _ProcFalso([_ev_delta("nova"), _ev_result(False)])
        procs = iter([p1, p2])
        abertos = []

        def abrir(*a, **kw):
            p = next(procs)
            abertos.append(p)
            return p

        cli = self._cli(abrir)
        cli.aquecer()
        self.assertEqual(len(abertos), 1)
        resp = list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
        self.assertEqual(resp, ["da reserva"])
        self.assertEqual(len(abertos), 2)
        self.assertIn("oi", p1.stdin.conteudo())
        self.assertEqual(p2.stdin.conteudo(), "")
        cli.encerrar()
        self.assertIn("kill", p2.chamadas)
        self.assertIn("wait", p2.chamadas)

    def test_reserva_morta_abre_outra(self):
        morta = _ProcFalso(codigo_poll=1)
        viva = _ProcFalso([_ev_delta("nova viva"), _ev_result(False)])
        reserva_prox = _ProcFalso()
        procs = iter([morta, viva, reserva_prox])
        cli = self._cli(lambda *a, **kw: next(procs))
        cli.aquecer()
        resp = list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
        self.assertEqual(resp, ["nova viva"])
        self.assertIn("poll", morta.chamadas)
        self.assertEqual(morta.stdin.conteudo(), "")
        cli.encerrar()

    def test_fechar_o_gerador_mata_o_processo(self):
        proc = _ProcFalso([_ev_delta("primeiro"), _ev_delta("segundo")], travar=True)
        cli = self._cli(lambda *a, **kw: proc)
        gen = cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]})
        self.assertEqual(next(gen), "primeiro")
        gen.close()
        self.assertIn("kill", proc.chamadas)
        self.assertIn("wait", proc.chamadas)

    def test_encerrar_nao_deixa_reserva(self):
        p1 = _ProcFalso([_ev_delta("um"), _ev_delta("dois"), _ev_result(False)])
        abertos = []

        def abrir(*a, **kw):
            abertos.append(p1)
            return p1

        cli = self._cli(abrir)
        cli.aquecer()
        gen = cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]})
        self.assertEqual(next(gen), "um")
        cli.encerrar()
        resto = list(gen)
        self.assertEqual(resto, ["dois"])
        self.assertEqual(len(abertos), 1)

    def test_sem_login_desliga(self):
        proc = _ProcFalso([_ev_result(True, result="Not logged in · Please run /login")])
        abrir = mock.Mock(return_value=proc)
        cli = self._cli(abrir)
        with mock.patch("builtins.print") as p_mock:
            with self.assertRaises(llm_nuvem.SemNuvem):
                list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
            self.assertTrue(cli.desligado)
            self.assertFalse(cli.disponivel())
            with self.assertRaises(llm_nuvem.SemNuvem):
                list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
        self.assertEqual(abrir.call_count, 1)
        self.assertEqual(p_mock.call_count, 1)

    def test_modelo_invalido_desliga(self):
        for codigo in (400, 401, 403, 404):
            with self.subTest(codigo=codigo):
                proc = _ProcFalso([_ev_result(True, api_error_status=codigo, result="erro")])
                cli = self._cli(lambda *a, **kw: proc)
                with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
                    list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
                self.assertTrue(cli.desligado)
                self.assertFalse(cli.disponivel())

    def test_timeout_pausa(self):
        rel = _Relogio(1000.0)
        proc = _ProcFalso([], travar=True)
        cfg = {**CFG_C, "timeout_s": 0.05, "pausa_falha_s": 60}
        cli = self._cli(lambda *a, **kw: proc, cfg=cfg, relogio=rel)
        with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
            list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
        self.assertIn("kill", proc.chamadas)
        self.assertFalse(cli.disponivel())
        rel.t += 61
        self.assertTrue(cli.disponivel())

        # Timeout após o 1º pedaço: mata o processo e levanta SemNuvem, mas não pausa
        proc2 = _ProcFalso([_ev_delta("inicio")], travar=True)
        cli2 = self._cli(lambda *a, **kw: proc2, cfg=cfg, relogio=rel)
        recebidos = []
        with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
            for p in cli2.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}):
                recebidos.append(p)
        self.assertEqual(recebidos, ["inicio"])
        self.assertIn("kill", proc2.chamadas)
        self.assertTrue(cli2.disponivel())

    def test_corte_no_meio_nao_pausa(self):
        proc = _ProcFalso([_ev_delta("parte 1")])  # encerra sem evento `result`
        cli = self._cli(lambda *a, **kw: proc)
        recebidos = []
        with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
            for pedaco in cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}):
                recebidos.append(pedaco)
        self.assertEqual(recebidos, ["parte 1"])
        self.assertTrue(cli.disponivel())

    def test_limite_pausa_ate_renovar(self):
        casos = [
            ({"status": "rejected", "resetsAt": 2000}, 2000.0),
            ({"status": "allowed", "isUsingOverage": True, "resetsAt": 2000}, 2000.0),
            (
                {
                    "status": "allowed",
                    "isUsingOverage": False,
                    "unifiedWindows": {
                        "five_hour": {"utilization": 0.91, "resetsAt": 2000},
                        "seven_day": {"utilization": 0.20, "resetsAt": 5000},
                    },
                },
                2000.0,
            ),
            ({"status": "rejected"}, 1060.0),  # sem resetsAt válido: pausa_falha_s
        ]
        for info, ate in casos:
            with self.subTest(info=info):
                rel = _Relogio(1000.0)
                proc = _ProcFalso([_ev_delta("ok"), _ev_limite(info), _ev_result(False)])
                cli = self._cli(lambda *a, **kw: proc, relogio=rel)
                with mock.patch("builtins.print"):
                    resp = list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
                self.assertEqual(resp, ["ok"])
                self.assertFalse(cli.disponivel())
                rel.t = ate - 1.0
                self.assertFalse(cli.disponivel())
                rel.t = ate
                self.assertTrue(cli.disponivel())

    def test_limite_malformado_e_ignorado(self):
        for info in (None, [1, 2], 123, {"status": 99, "unifiedWindows": "invalido"}):
            with self.subTest(info=info):
                proc = _ProcFalso([_ev_delta("ok"), _ev_limite(info), _ev_result(False)])
                cli = self._cli(lambda *a, **kw: proc)
                resp = list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
                self.assertEqual(resp, ["ok"])
                self.assertTrue(cli.disponivel())

    def test_achar_binario(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg_bin = _criar_executavel(home / "custom" / "claude")
            local_bin = _criar_executavel(home / ".local" / "bin" / "claude")
            nvm_v9 = _criar_executavel(home / ".nvm" / "versions" / "node" / "v9.11.2" / "bin" / "claude")
            nvm_v20 = _criar_executavel(home / ".nvm" / "versions" / "node" / "v20.2.0" / "bin" / "claude")
            nao_exec = home / "nao_exec"
            nao_exec.write_text("#!/bin/sh\n", encoding="utf-8")

            with mock.patch.dict(os.environ, {"HOME": str(home)}):
                # 1. binario do config tem prioridade; se não executável, devolve None sem procurar fora
                with mock.patch.object(shutil, "which", return_value="/usr/bin/claude"):
                    self.assertEqual(claude_cli.achar_binario({"binario": str(cfg_bin)}), str(cfg_bin))
                    self.assertIsNone(claude_cli.achar_binario({"binario": str(nao_exec)}))
                    self.assertIsNone(claude_cli.achar_binario({"binario": str(home / "inexistente")}))

                # 2. shutil.which
                with mock.patch.object(shutil, "which", return_value="/usr/bin/claude"):
                    self.assertEqual(claude_cli.achar_binario({}), "/usr/bin/claude")

                # 3. ~/.local/bin/claude
                with mock.patch.object(shutil, "which", return_value=None):
                    self.assertEqual(claude_cli.achar_binario({}), str(local_bin))

                # 4. ~/.nvm/versions/node/*/bin/claude (v20 ganha de v9 na comparação numérica)
                local_bin.unlink()
                with mock.patch.object(shutil, "which", return_value=None):
                    self.assertEqual(claude_cli.achar_binario({}), str(nvm_v20))

                # 5. nenhum encontrado -> None; cliente() avisa uma vez quando ativo = true
                nvm_v20.unlink()
                nvm_v9.unlink()
                with mock.patch.object(shutil, "which", return_value=None):
                    self.assertIsNone(claude_cli.achar_binario({}))
                    self.assertIsNone(claude_cli.cliente({"llm_claude": {"ativo": False}}))
                    with mock.patch("builtins.print") as p_mock:
                        self.assertIsNone(claude_cli.cliente({"llm_claude": {"ativo": True}}))
                    self.assertEqual(p_mock.call_count, 1)

                # cliente() com binário encontrado devolve ClaudeCLI
                c = claude_cli.cliente({"llm_claude": {"ativo": True, "binario": str(cfg_bin)}})
                self.assertIsInstance(c, claude_cli.ClaudeCLI)
                self.addCleanup(c._dir_tmp.cleanup)

    def test_limite_recusado_nao_e_encurtado(self):
        rel = _Relogio(1000.0)
        proc = _ProcFalso([
            _ev_limite({"status": "rejected", "resetsAt": 4600}),
            _ev_result(True, result="rate limit exceeded"),
        ])
        cli = self._cli(lambda *a, **kw: proc, relogio=rel)
        with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
            list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
        rel.t += 61
        self.assertFalse(cli.disponivel())
        rel.t = 4600.0
        self.assertTrue(cli.disponivel())

    def test_indisponivel_nao_abre_processo(self):
        abrir = mock.Mock()
        cli = self._cli(abrir)
        cli.desligado = True
        cli.aquecer()
        abrir.assert_not_called()
        with self.assertRaises(llm_nuvem.SemNuvem):
            list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
        abrir.assert_not_called()

    def test_gerador_nao_consumido_nao_abre_processo(self):
        abrir = mock.Mock()
        cli = self._cli(abrir)
        gen = cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]})
        gen.close()
        abrir.assert_not_called()

    def test_aviso_de_limite_nao_pausa(self):
        # allowed_warning com utilization 0.80 e resetsAt futuro: não pausa
        rel = _Relogio(1000.0)
        info_ok = {
            "status": "allowed_warning",
            "resetsAt": 5000,
            "isUsingOverage": False,
            "unifiedWindows": {
                "five_hour": {"utilization": 0.80, "resetsAt": 2000},
                "seven_day": {"utilization": 0.50, "resetsAt": 5000},
            },
        }
        proc_ok = _ProcFalso([_ev_delta("ok"), _ev_limite(info_ok), _ev_result(False)])
        cli = self._cli(lambda *a, **kw: proc_ok, relogio=rel)
        resp = list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
        self.assertEqual(resp, ["ok"])
        self.assertTrue(cli.disponivel())

        # allowed_warning com utilization 0.91: pausa até resetsAt da janela
        info_alto = {
            "status": "allowed_warning",
            "resetsAt": 5000,
            "isUsingOverage": False,
            "unifiedWindows": {
                "five_hour": {"utilization": 0.91, "resetsAt": 2000},
                "seven_day": {"utilization": 0.50, "resetsAt": 5000},
            },
        }
        proc_alto = _ProcFalso([_ev_delta("ok"), _ev_limite(info_alto), _ev_result(False)])
        cli2 = self._cli(lambda *a, **kw: proc_alto, relogio=rel)
        with mock.patch("builtins.print"):
            resp2 = list(cli2.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
        self.assertEqual(resp2, ["ok"])
        self.assertFalse(cli2.disponivel())
        rel.t = 1999.0
        self.assertFalse(cli2.disponivel())
        rel.t = 2000.0
        self.assertTrue(cli2.disponivel())

    def test_eventos_sem_texto_nao_renovam_o_prazo(self):
        rel = _Relogio(1000.0)
        retry = json.dumps({"type": "system", "subtype": "api_retry"}) + "\n"
        # 50 eventos a cada 0.02s = 1.0s se cada evento renovasse o prazo de 0.05s
        proc = _ProcFalso([retry] * 50, atraso_s=0.02)
        cfg = {**CFG_C, "timeout_s": 0.05, "pausa_falha_s": 60}
        cli = self._cli(lambda *a, **kw: proc, cfg=cfg, relogio=rel)
        t0 = time.monotonic()
        with mock.patch("builtins.print"), self.assertRaises(llm_nuvem.SemNuvem):
            list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]}))
        duracao = time.monotonic() - t0
        self.assertLess(duracao, 0.4)
        self.assertIn("kill", proc.chamadas)
        self.assertFalse(cli.disponivel())

    def test_pasta_temporaria_recriada(self):
        cwds = []
        proc = _ProcFalso([_ev_delta("ok"), _ev_result(False)])

        def abrir(cmd, **kw):
            cwds.append((kw["cwd"], os.path.isdir(kw["cwd"])))
            return proc

        cli = self._cli(abrir)
        shutil.rmtree(cli._dir_tmp.name)
        self.assertFalse(os.path.exists(cli._dir_tmp.name))
        self.assertEqual(list(cli.pedir_stream({"messages": [{"role": "user", "content": "oi"}]})), ["ok"])
        self.assertEqual(cwds, [(cli._dir_tmp.name, True)])


if __name__ == "__main__":
    unittest.main()
