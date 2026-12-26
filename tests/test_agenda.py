"""Agenda determinística com os dados FICTÍCIOS de agenda.exemplo.toml.

Rodar: .venv/bin/python -I -m unittest discover -s tests -v
"""

import copy
import sys
import unittest
from datetime import datetime, time
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps.acoes import agenda  # noqa: E402
from jarvis_claps import cli as claps  # noqa: E402
from microfone_falso import trocar  # noqa: E402
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402

MANAUS = ZoneInfo("America/Manaus")
AULAS = agenda.carregar_agenda(PASTA / "config" / "agenda.exemplo.toml")
QUARTA_15H = datetime(2026, 10, 28, 15, 0, tzinfo=MANAUS)  # quarta-feira
DOMINGO_10H = datetime(2026, 11, 1, 10, 0, tzinfo=MANAUS)


class TestIntencao(unittest.TestCase):
    def test_frases(self):
        casos = {
            "O que eu tenho hoje?": "hoje",
            "o que eu tenho amanhã": "amanha",
            "Qual minha próxima aula?": "proxima",
            "Que horas é minha aula?": "hora_aula",
            "Quais são os meus compromissos de hoje?": "hoje",
            "Jarvis, que horas são?": None,
            "abre o terminal": None,
            "hoje eu não tenho aula": None,
        }
        for texto, esperado in casos.items():
            self.assertEqual(agenda.intencao(texto), esperado, texto)


class TestNaoNoInicio(unittest.TestCase):
    def test_nao_que_responde_ao_jarvis(self):
        for t in ("Não, mas me lembre quais são as aulas de amanhã.", "Não. Quais as aulas de amanhã?",
                  "não mas quais as aulas de amanhã"):
            self.assertEqual(agenda.intencao(t), "amanha", t)

    def test_negacao_continua_valendo(self):
        for t in ("não quero saber das aulas de amanhã", "hoje eu não tenho aula"):
            self.assertIsNone(agenda.intencao(t), t)


class TestHora(unittest.TestCase):
    def test_pergunta(self):
        for t in ("Que horas são, Jarvis?", "Verifique o horário pra mim, por favor",
                  "me diz a hora"):
            self.assertTrue(agenda.pergunta_hora(t), t)
        for t in ("que horas é a aula hoje", "não precisa ver o horário", "que dia é hoje"):
            self.assertFalse(agenda.pergunta_hora(t), t)

    def test_resposta(self):
        from datetime import datetime
        casos = {(18, 50): "São dezoito e cinquenta, senhor.", (1, 0): "É uma hora, senhor.",
                 (12, 0): "É meio-dia, senhor.", (13, 5): "São treze e cinco, senhor."}
        for (h, m), esperado in casos.items():
            self.assertEqual(agenda.responder_hora(datetime(2026, 11, 23, h, m)), esperado)


class TestExtenso(unittest.TestCase):
    def test_horas(self):
        self.assertEqual(agenda.hora_extenso(time(14, 0)), "catorze horas")
        self.assertEqual(agenda.hora_extenso(time(19, 15)), "dezenove e quinze")
        self.assertEqual(agenda.hora_extenso(time(13, 30)), "treze e meia")
        self.assertEqual(agenda.hora_extenso(time(21, 45)), "vinte e uma e quarenta e cinco")
        self.assertEqual(agenda.hora_extenso(time(1, 0)), "uma hora")
        self.assertEqual(agenda.hora_extenso(time(12, 0)), "meio-dia")
        self.assertEqual(agenda.hora_extenso(time(0, 0)), "meia-noite")
        self.assertEqual(agenda.hora_extenso(time(22, 1)), "vinte e duas e um")


class TestRespostas(unittest.TestCase):
    def r(self, intencao, agora):
        return agenda.responder(intencao, AULAS, agora)

    def test_quarta_15h(self):
        self.assertEqual(
            self.r("hoje", QUARTA_15H),
            "Hoje, quarta-feira, o senhor tem duas aulas: Estruturas de Dados, das catorze "
            "horas às dezesseis horas; e Redes de Computadores, das dezesseis horas às "
            "dezoito horas.")
        self.assertEqual(
            self.r("proxima", QUARTA_15H),
            "O senhor está na aula de Estruturas de Dados, até as dezesseis horas. "
            "A próxima é Redes de Computadores, hoje às dezesseis horas.")
        self.assertEqual(
            self.r("hora_aula", QUARTA_15H),
            "A aula de Estruturas de Dados começou às catorze horas e vai até as dezesseis "
            "horas. A próxima é Redes de Computadores, hoje às dezesseis horas.")
        self.assertEqual(
            self.r("amanha", QUARTA_15H),
            "Amanhã, quinta-feira, o senhor tem uma aula: Banco de Dados, das dezenove e "
            "quinze às vinte e uma e quarenta e cinco.")

    def test_domingo(self):
        self.assertEqual(self.r("hoje", DOMINGO_10H),
                         "Hoje, domingo, o senhor não tem aulas.")
        self.assertEqual(self.r("proxima", DOMINGO_10H),
                         "A próxima aula é Cálculo I, amanhã às oito horas.")
        self.assertEqual(self.r("hora_aula", DOMINGO_10H),
                         "Hoje não há mais aulas. A próxima é Cálculo I, amanhã às oito horas.")

    def test_fim_de_semana_e_semana_seguinte(self):
        sexta_13h = datetime(2026, 10, 30, 13, 0, tzinfo=MANAUS)
        self.assertEqual(self.r("proxima", sexta_13h),
                         "A próxima aula é Cálculo I, na segunda-feira às oito horas.")

    def test_agenda_vazia(self):
        self.assertEqual(agenda.responder("proxima", [], QUARTA_15H),
                         "Não há aulas na agenda, senhor.")
        self.assertEqual(agenda.responder("hoje", [], QUARTA_15H),
                         "Hoje, quarta-feira, o senhor não tem aulas.")

    def test_erros_de_formato(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "agenda.toml"
            p.write_text('[[aula]]\nnome = "X"\ndia = "feriado"\ninicio = "08:00"\nfim = "09:00"\n',
                         encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "aula 1: dia inválido"):
                agenda.carregar_agenda(p)
        self.assertIsNone(agenda.carregar_agenda(Path("/nao/existe/agenda.toml")))

    def test_varios_dias(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "agenda.toml"
            for dia in ('"segunda e quarta"', '"Segunda-feira, quarta-feira"', '["segunda", "quarta"]'):
                p.write_text(f'[[aula]]\nnome = "X"\ndia = {dia}\ninicio = "08:00"\nfim = "09:00"\n',
                             encoding="utf-8")
                self.assertEqual([a.dia for a in agenda.carregar_agenda(p)], [0, 2], dia)
            for dia in ('"segunda e feriado"', '""', '"e"'):
                p.write_text(f'[[aula]]\nnome = "X"\ndia = {dia}\ninicio = "08:00"\nfim = "09:00"\n',
                             encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "aula 1: dia inválido"):
                    agenda.carregar_agenda(p)


class TestAgendaNaSessao(unittest.TestCase):
    """Fluxo completo com o microfone falso: a pergunta não chega ao LLM."""

    def test_pergunta_respondida_sem_llm(self):
        cfg = copy.deepcopy(CFG)
        cfg["agenda"] = {"arquivo": "config/agenda.exemplo.toml"}
        with trocar("agora_no_fuso", lambda fuso: QUARTA_15H):
            saida, executados, ao_llm = rodar_sessao(cfg, ["Jarvis, qual minha próxima aula?",
                                                           "tchau"])
        self.assertEqual((executados, ao_llm), ([], []))
        self.assertIn("turno: agenda", saida)
        self.assertIn("Jarvis: O senhor está na aula de Estruturas de Dados", saida)


if __name__ == "__main__":
    unittest.main()
