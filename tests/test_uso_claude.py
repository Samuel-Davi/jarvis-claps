"""C7: "quanto do limite eu usei?" (statusLine do Claude Code grava o uso; o Jarvis fala).

hooks/claude_statusline.py roda como o Claude Code o roda (/usr/bin/python3 -I, JSON no stdin),
com o arquivo de cache num diretório temporário (JARVIS_USO_CLAUDE). Sem microfone real.

Rodar: JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest tests.test_uso_claude -v
"""

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(PASTA / "hooks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import claude_statusline as sl  # noqa: E402
from jarvis_claps.integracoes import uso_claude  # noqa: E402

HOOK = PASTA / "hooks" / "claude_statusline.py"
PY = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
SEGREDO = "/home/fulano/projeto-secreto"


def _stdin(cinco=(23.5, None), sete=(41.2, None), agora=None, extra=True):
    agora = agora or time.time()
    rl = {}
    if cinco is not None:
        rl["five_hour"] = {"used_percentage": cinco[0],
                           "resets_at": cinco[1] if cinco[1] is not None else int(agora) + 3600}
    if sete is not None:
        rl["seven_day"] = {"used_percentage": sete[0],
                           "resets_at": sete[1] if sete[1] is not None else int(agora) + 86400 * 3}
    d = {"rate_limits": rl} if (cinco is not None or sete is not None) else {}
    if extra:
        d.update(session_id="sessao-abc", cwd=SEGREDO, transcript_path=SEGREDO + "/t.jsonl",
                 workspace={"current_dir": SEGREDO}, model={"display_name": "Opus"})
    return json.dumps(d)


class TestExtrair(unittest.TestCase):
    AGORA = 1_800_000_000

    def test_completo(self):
        d = json.loads(_stdin(agora=self.AGORA))
        jan = sl.extrair(d, self.AGORA)
        self.assertEqual(jan["five_hour"], {"used_percentage": 23.5, "resets_at": self.AGORA + 3600})
        self.assertEqual(jan["seven_day"]["used_percentage"], 41.2)

    def test_janela_faltando(self):
        jan = sl.extrair(json.loads(_stdin(sete=None, agora=self.AGORA)), self.AGORA)
        self.assertEqual(set(jan), {"five_hour"})

    def test_sem_rate_limits(self):
        self.assertEqual(sl.extrair(json.loads(_stdin(cinco=None, sete=None)), self.AGORA), {})

    def test_lixo(self):
        for d in (None, [], "x", 3, {"rate_limits": "x"}, {"rate_limits": {"five_hour": [1]}},
                  {"rate_limits": {"five_hour": {"used_percentage": "23", "resets_at": self.AGORA + 9}}},
                  {"rate_limits": {"five_hour": {"used_percentage": True, "resets_at": self.AGORA + 9}}},
                  {"rate_limits": {"five_hour": {"used_percentage": 3}}}):
            self.assertEqual(sl.extrair(d, self.AGORA), {}, d)

    def test_fora_da_faixa(self):
        ruins = [(-1, None), (100.5, None), (float("nan"), None), (10, 12),
                 (10, self.AGORA + 86400 * 30), (10, 1e30)]
        for c in ruins:
            d = json.loads(_stdin(cinco=c, sete=None, agora=self.AGORA))
            self.assertEqual(sl.extrair(d, self.AGORA), {}, c)
        d = json.loads(_stdin(cinco=(0, None), sete=(100, None), agora=self.AGORA))
        self.assertEqual(len(sl.extrair(d, self.AGORA)), 2)

    def test_linha(self):
        self.assertEqual(sl.linha({"five_hour": {"used_percentage": 23.4, "resets_at": 1},
                                   "seven_day": {"used_percentage": 41.6, "resets_at": 1}}),
                         "5h 23% · sem 42%")
        self.assertEqual(sl.linha({"seven_day": {"used_percentage": 5, "resets_at": 1}}), "sem 5%")
        self.assertEqual(sl.linha({}), "")


class TestHookProcesso(unittest.TestCase):
    """O hook de verdade, como o Claude Code o chama."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "cache" / "jarvis-claps"
        self.arq = self.dir / "uso_claude.json"

    def tearDown(self):
        self.tmp.cleanup()

    def _rodar(self, entrada):
        env = {"PATH": "/usr/bin:/bin", "JARVIS_USO_CLAUDE": str(self.arq)}
        r = subprocess.run([PY, "-I", str(HOOK)], input=entrada, capture_output=True,
                           text=True, env=env, timeout=10)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stderr, "")
        return r.stdout.strip()

    def test_grava_atomico_0600_so_os_numeros(self):
        out = self._rodar(_stdin())
        self.assertEqual(out, "5h 24% · sem 41%")
        self.assertEqual(stat.S_IMODE(self.arq.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)
        bruto = self.arq.read_text()
        self.assertNotIn(SEGREDO, bruto)
        self.assertNotIn("sessao-abc", bruto)
        d = json.loads(bruto)
        self.assertEqual(set(d), {"five_hour", "seven_day", "atualizado"})
        self.assertEqual(set(d["five_hour"]), {"used_percentage", "resets_at"})
        self.assertAlmostEqual(d["atualizado"], time.time(), delta=30)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["uso_claude.json"])  # sem tmp

    def test_json_invalido_nao_apaga(self):
        self._rodar(_stdin())
        antes = self.arq.read_text()
        for lixo in ("{", "", "nada", "[]", "\x00\xff", '{"rate_limits": 5}'):
            out = self._rodar(lixo)
            self.assertEqual(self.arq.read_text(), antes, lixo)
            self.assertEqual(out, "5h 24% · sem 41%", lixo)  # o último dado ainda vale

    def test_sem_dado_imprime_vazio(self):
        self.assertEqual(self._rodar("{"), "")
        self.assertEqual(self._rodar(_stdin(cinco=None, sete=None)), "")
        self.assertFalse(self.arq.exists())

    def test_mantem_janela_antiga_nao_expirada(self):
        self._rodar(_stdin(cinco=(10, None), sete=(30, None)))
        self._rodar(_stdin(cinco=(15, None), sete=None))
        d = json.loads(self.arq.read_text())
        self.assertEqual(d["five_hour"]["used_percentage"], 15)
        self.assertEqual(d["seven_day"]["used_percentage"], 30)

    def test_descarta_janela_antiga_expirada(self):
        self._rodar(_stdin(cinco=(10, None), sete=(30, None)))
        d = json.loads(self.arq.read_text())
        d["seven_day"]["resets_at"] = int(time.time()) - 5  # já passou
        self.arq.write_text(json.dumps(d))
        out = self._rodar(_stdin(cinco=(15, None), sete=None))
        self.assertEqual(out, "5h 15%")
        self.assertNotIn("seven_day", json.loads(self.arq.read_text()))

    def test_arquivo_antigo_corrompido_e_sobrescrito(self):
        self.dir.mkdir(parents=True)
        self.arq.write_text("lixo")
        self.assertEqual(self._rodar(_stdin(sete=None)), "5h 24%")
        self.assertEqual(json.loads(self.arq.read_text())["five_hour"]["used_percentage"], 23.5)

    def test_diretorio_sem_permissao_exit_0_vazio(self):
        if os.geteuid() == 0:
            self.skipTest("root ignora permissões")
        self.dir.mkdir(parents=True)
        os.chmod(self.dir, 0o500)
        try:
            self.assertEqual(self._rodar(_stdin()), "")
        finally:
            os.chmod(self.dir, 0o700)


TZ = ZoneInfo("America/Manaus")  # sem horário de verão


def _ts(dt: datetime) -> int:
    return int(dt.timestamp())


class TestFrase(unittest.TestCase):
    # quinta-feira, 3 de dezembro de 2026, 10:00 em Manaus
    AGORA = datetime(2026, 12, 3, 10, 0, tzinfo=TZ)

    def _dados(self, cinco=None, sete=None, idade_min=1):
        d = {"atualizado": self.AGORA.timestamp() - idade_min * 60}
        if cinco:
            d["five_hour"] = {"used_percentage": cinco[0], "resets_at": _ts(cinco[1])}
        if sete:
            d["seven_day"] = {"used_percentage": sete[0], "resets_at": _ts(sete[1])}
        return d

    def test_hoje_e_dia_da_semana(self):
        d = self._dados((23, datetime(2026, 12, 3, 14, 30, tzinfo=TZ)),
                        (41, datetime(2026, 12, 5, 9, 0, tzinfo=TZ)))
        self.assertEqual(uso_claude.frase_uso(d, self.AGORA),
                         "Você usou 23% do limite de 5 horas, que renova hoje às catorze e meia, "
                         "e 41% do semanal, que renova no sábado às nove horas, senhor.")

    def test_amanha(self):
        d = self._dados(sete=(7.6, datetime(2026, 12, 4, 1, 0, tzinfo=TZ)))
        self.assertEqual(uso_claude.frase_uso(d, self.AGORA),
                         "Você usou 8% do semanal, que renova amanhã à uma hora, senhor.")

    def test_semana_que_vem(self):
        d = self._dados(sete=(50, datetime(2026, 12, 10, 9, 0, tzinfo=TZ)))
        self.assertIn("renova na quinta-feira que vem às nove horas",
                      uso_claude.frase_uso(d, self.AGORA))

    def test_ja_renovou(self):
        d = self._dados((90, datetime(2026, 12, 3, 9, 0, tzinfo=TZ)),
                        (41, datetime(2026, 12, 5, 9, 0, tzinfo=TZ)))
        self.assertEqual(uso_claude.frase_uso(d, self.AGORA),
                         "O limite de 5 horas já renovou, e você usou 41% do semanal, "
                         "que renova no sábado às nove horas, senhor.")
        d = self._dados((90, datetime(2026, 12, 3, 9, 0, tzinfo=TZ)))
        self.assertEqual(uso_claude.frase_uso(d, self.AGORA),
                         "O limite de 5 horas já renovou, senhor.")

    def test_dado_velho(self):
        d = self._dados((23, datetime(2026, 12, 3, 14, 30, tzinfo=TZ)), idade_min=75)
        self.assertTrue(uso_claude.frase_uso(d, self.AGORA).endswith(
            "hoje às catorze e meia; dado de há 75 minutos, senhor."))
        d = self._dados((23, datetime(2026, 12, 3, 14, 30, tzinfo=TZ)), idade_min=60)
        self.assertNotIn("dado de há", uso_claude.frase_uso(d, self.AGORA))
        d = self._dados((23, datetime(2026, 12, 3, 14, 30, tzinfo=TZ)), idade_min=200)
        self.assertIn("dado de há 3 horas", uso_claude.frase_uso(d, self.AGORA))

    def test_sem_dado(self):
        for d in (None, {}, {"atualizado": 1.0}, {"five_hour": {"used_percentage": 3}}, []):
            self.assertEqual(uso_claude.frase_uso(d, self.AGORA), uso_claude.SEM_USO)
        self.assertEqual(uso_claude.SEM_USO,
                         "Ainda não tenho o uso; abra o Claude Code e mande uma mensagem, senhor.")

    def test_horario_de_verao_usa_fuso_do_agora(self):
        sp = ZoneInfo("America/New_York")
        agora = datetime(2026, 3, 7, 23, 0, tzinfo=sp)  # na madrugada seguinte começa o DST
        reset = datetime(2026, 3, 8, 9, 0, tzinfo=sp)
        d = {"atualizado": agora.timestamp(),
             "five_hour": {"used_percentage": 1, "resets_at": _ts(reset)}}
        self.assertIn("amanhã às nove horas", uso_claude.frase_uso(d, agora))

    def test_agora_ingenuo_usa_hora_local(self):
        agora = datetime.now().replace(microsecond=0)
        reset = agora + timedelta(hours=2)
        d = {"atualizado": agora.timestamp(),
             "five_hour": {"used_percentage": 1, "resets_at": _ts(reset)}}
        self.assertIn("renova", uso_claude.frase_uso(d, agora))


class TestLerUso(unittest.TestCase):
    def test_sem_arquivo_lixo_e_valido(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "uso.json"
            self.assertIsNone(uso_claude.ler_uso(arq))
            arq.write_text("{")
            self.assertIsNone(uso_claude.ler_uso(arq))
            arq.write_text("[1]")
            self.assertIsNone(uso_claude.ler_uso(arq))
            arq.write_text(json.dumps({"atualizado": 5.0, "five_hour":
                                       {"used_percentage": 3, "resets_at": 1_800_000_000}}))
            self.assertEqual(uso_claude.ler_uso(arq)["five_hour"]["used_percentage"], 3)

    def test_caminho_padrao_do_ambiente(self):
        with mock.patch.dict(os.environ, {"JARVIS_USO_CLAUDE": "/x/y.json"}):
            self.assertEqual(uso_claude.caminho_padrao(), Path("/x/y.json"))
        with mock.patch.dict(os.environ, {}, clear=True):
            os.environ["HOME"] = "/home/teste"
            self.assertEqual(uso_claude.caminho_padrao(),
                             Path("/home/teste/.cache/jarvis-claps/uso_claude.json"))


class TestSessaoUso(unittest.TestCase):
    """A pergunta de uso responde sem o LLM (microfone falso, como em test_pendentes)."""

    def test_pergunta_de_uso_nao_vai_ao_llm(self):
        from test_pendentes import TestSessaoPendentes
        t = TestSessaoPendentes()
        t.setUp()
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "uso.json"
            agora = datetime.now(timezone.utc)
            arq.write_text(json.dumps({
                "atualizado": agora.timestamp(),
                "five_hour": {"used_percentage": 23, "resets_at": _ts(agora) + 3600}}))
            with mock.patch.dict(os.environ, {"JARVIS_USO_CLAUDE": str(arq)}):
                log, falas, _, _ = t._rodar("Jarvis, quanto do limite eu usei?", [])
                self.assertIn("turno: uso", log)
                self.assertNotIn("Resposta do modelo.", falas)
                self.assertTrue(any(f.startswith("Você usou 23% do limite de 5 horas") for f in falas))
            with mock.patch.dict(os.environ, {"JARVIS_USO_CLAUDE": str(Path(tmp) / "nao.json")}):
                _, falas, _, _ = t._rodar("uso do claude", [], avisos=False)
                self.assertIn(uso_claude.SEM_USO, falas)
                self.assertNotIn("Resposta do modelo.", falas)


if __name__ == "__main__":
    unittest.main()


class TestRevisaoC7(unittest.TestCase):
    """Achados importantes da revisão do C7."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.arq = Path(self.tmp.name) / "cache" / "uso_claude.json"

    def tearDown(self):
        self.tmp.cleanup()

    def _rodar(self, entrada):
        env = {"PATH": "/usr/bin:/bin", "JARVIS_USO_CLAUDE": str(self.arq)}
        r = subprocess.run([PY, "-I", str(HOOK)], input=entrada, capture_output=True,
                           text=True, env=env, timeout=10)
        self.assertEqual(r.returncode, 0)
        return r.stdout.strip()

    def test_sessao_parada_nao_regride_o_uso(self):
        agora = time.time()
        r5, r7 = int(agora) + 3600, int(agora) + 86400 * 3
        self._rodar(_stdin(cinco=(60, r5), sete=(40, r7), agora=agora))
        gravado = json.loads(self.arq.read_text())
        out = self._rodar(_stdin(cinco=(10, r5), sete=(5, r7), agora=agora))  # sessão antiga
        self.assertEqual(out, "5h 60% · sem 40%")
        self.assertEqual(json.loads(self.arq.read_text()), gravado)  # nem o "atualizado" muda

    def test_janela_nova_vence_mesmo_com_uso_menor(self):
        agora = time.time()
        self._rodar(_stdin(cinco=(90, int(agora) + 60), sete=None, agora=agora))
        out = self._rodar(_stdin(cinco=(2, int(agora) + 5 * 3600), sete=None, agora=agora))
        self.assertEqual(out, "5h 2%")

    def test_cache_profundo_nao_trava_o_hook(self):
        self.arq.parent.mkdir(parents=True)
        self.arq.write_text("[" * 60000)
        self.assertEqual(self._rodar(_stdin()), "5h 24% · sem 41%")
        self.assertIn("five_hour", json.loads(self.arq.read_text()))

    def test_ler_uso_profundo_devolve_none(self):
        self.arq.parent.mkdir(parents=True)
        self.arq.write_text("[" * 60000)
        self.assertIsNone(uso_claude.ler_uso(self.arq))

    def test_resets_at_absurdo_nao_levanta(self):
        agora = datetime(2026, 12, 4, 12, 0, tzinfo=ZoneInfo("America/Manaus"))
        for r in (1e15, 1e30, 1e300):
            dados = {"atualizado": agora.timestamp(),
                     "five_hour": {"used_percentage": 5, "resets_at": r}}
            self.assertEqual(uso_claude.frase_uso(dados, agora), uso_claude.SEM_USO, r)
