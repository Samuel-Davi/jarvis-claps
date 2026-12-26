"""Testes de timers e lembretes (Bloco 6): parser, SQLite temporário, Disparador e sessão.
Sem microfone, sem voz real e sem tocar em lembretes.db da raiz do projeto.

Rodar: .venv/bin/python -I -m unittest discover -s tests -p "test_lembretes.py" -v
"""

import copy
import stat
import sys
import tempfile
import threading
import time
import unittest
import warnings
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps.acoes import acoes  # noqa: E402
from jarvis_claps import cli as claps  # noqa: E402
from jarvis_claps.acoes import lembretes  # noqa: E402
from jarvis_claps.integracoes import mcp_voz  # noqa: E402
from microfone_falso import trocar  # noqa: E402
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402

FUSO = ZoneInfo("America/Manaus")


class TestParserLembretes(unittest.TestCase):
    def setUp(self):
        # Quarta-feira 14:00 em Manaus
        self.agora = datetime(2026, 11, 25, 14, 0, 0, tzinfo=FUSO)

    def test_timers_e_cronometros_com_numeros_e_por_extenso(self):
        casos = [
            ("timer de 5 minutos", 300, "timer de 5 minutos"),
            ("Jarvis, coloca um timer de 1 minuto", 60, "timer de 1 minuto"),
            ("bota um cronômetro de trinta segundos", 30, "timer de 30 segundos"),
            ("temporizador de meia hora", 1800, "timer de 30 minutos"),
            ("timer de uma hora e meia", 5400, "timer de 1 hora e 30 minutos"),
            ("timer de 2 minutos e 30 segundos", 150, "timer de 2 minutos e 30 segundos"),
            ("timer de 10 minutos para o macarrão", 600, "o macarrão"),
            ("coloca um timer de vinte e cinco minutos pro café", 1500, "café"),
            ("timer 15 segundos, Jarvis", 15, "timer de 15 segundos"),
            ("timer de 15 segundos, por favor", 15, "timer de 15 segundos"),
            ("é... Timer de 15 segundos", 15, "timer de 15 segundos"),
            ("Boa noite Jarvis, timer de 15 segundos", 15, "timer de 15 segundos"),
        ]
        for frase, delta_s, texto_esp in casos:
            res = lembretes.intencao(frase, self.agora)
            self.assertIsNotNone(res, frase)
            quando, texto = res
            self.assertAlmostEqual(quando - self.agora.timestamp(), delta_s, places=2, msg=frase)
            self.assertEqual(texto, texto_esp, frase)

        self.assertIsNone(lembretes.intencao("timer de 0 segundos", self.agora))
        self.assertIsNone(lembretes.intencao("timer de zero minutos", self.agora))
        self.assertIsNone(lembretes.intencao("timer de -5 minutos", self.agora))
        self.assertIsNone(lembretes.intencao("timer de menos 5 minutos", self.agora))
        self.assertIsNone(lembretes.intencao("timer de 5 minutos para as 15h", self.agora))

    def test_daqui_a_e_em_relativo(self):
        casos = [
            ("me lembra daqui a 20 minutos de tirar o bolo", 1200, "tirar o bolo"),
            ("Jarvis, me lembre daqui a vinte e cinco minutos de desligar o forno, por favor",
             1500, "desligar o forno"),
            ("me avisa daqui a 1 hora para tomar o remédio", 3600, "tomar o remédio"),
            ("me lembra em meia hora de olhar o e-mail", 1800, "olhar o e-mail"),
            ("me lembra de tirar o bolo daqui a 20 minutos", 1200, "tirar o bolo"),
            ("me lembra de ligar pro João em 15 minutos", 900, "ligar pro João"),
            ("me lembra daqui a dois dias de pagar o boleto", 2 * 86400, "pagar o boleto"),
            ("me lembra daqui 1 minuto de beber água, Jarvis", 60, "beber água"),
            ("me lembra de beber água daqui 1 minuto, Jarvis", 60, "beber água"),
            ("Boa noite Jarvis, é, me lembro daqui um minuto de beber água", 60, "beber água"),
        ]
        for frase, delta_s, texto_esp in casos:
            res = lembretes.intencao(frase, self.agora)
            self.assertIsNotNone(res, frase)
            quando, texto = res
            self.assertAlmostEqual(quando - self.agora.timestamp(), delta_s, places=2, msg=frase)
            self.assertEqual(texto, texto_esp, frase)

    def test_horarios_absolutos_e_virada_para_dia_seguinte(self):
        casos = [
            ("me lembra às 15h de ligar pro João", (25, 15, 0), "ligar pro João"),
            ("me lembra às 15:10 de pegar a chave", (25, 15, 10), "pegar a chave"),
            ("me lembra às 18 horas e 40 de sair, Jarvis", (25, 18, 40), "sair"),
            ("me lembra às quinze e vinte de ligar pro João", (25, 15, 20), "ligar pro João"),
            ("me lembra às vinte e duas de dormir", (25, 22, 0), "dormir"),
            ("me lembra às vinte e duas e trinta de desligar o PC", (25, 22, 30), "desligar o PC"),
            ("me lembra às 3 da tarde de ligar pro João", (25, 15, 0), "ligar pro João"),
            ("me lembra às 8 da noite de estudar", (25, 20, 0), "estudar"),
            ("me lembra de ligar pro João às 15h30", (25, 15, 30), "ligar pro João"),
            # Horários já passados em 25/11 14:00 viram para o dia seguinte (26/11)
            ("me lembra às oito e meia de tomar café", (26, 8, 30), "tomar café"),
            ("me lembra ao meio-dia de almoçar", (26, 12, 0), "almoçar"),
            ("me lembra à meia-noite de dormir", (26, 0, 0), "dormir"),
            ("coloca um alarme para as 7h30", (26, 7, 30), "alarme"),
            ("me lembra amanhã às 9h de ir ao médico", (26, 9, 0), "ir ao médico"),
            ("me lembra amanhã às 18h de buscar a encomenda", (26, 18, 0), "buscar a encomenda"),
            ("me lembra de ir ao médico amanhã às 9h", (26, 9, 0), "ir ao médico"),
        ]
        for frase, (dia, hora, minu), texto_esp in casos:
            res = lembretes.intencao(frase, self.agora)
            self.assertIsNotNone(res, frase)
            quando, texto = res
            dt = datetime.fromtimestamp(quando, tz=FUSO)
            self.assertEqual((dt.day, dt.hour, dt.minute), (dia, hora, minu), frase)
            self.assertEqual(texto, texto_esp, frase)

        # Horários inválidos
        self.assertIsNone(lembretes.intencao("me lembra às 25h de sair", self.agora))
        self.assertIsNone(lembretes.intencao("me lembra às 15:70 de sair", self.agora))

    def test_negacoes_perguntas_e_nao_colisao_com_memoria_e_agenda(self):
        for frase in (
            "não me lembra daqui a 5 minutos de nada",
            "nunca coloca timer de 10 minutos",
            "como colocar um timer de 5 minutos?",
            "Lembra que eu prefiro café sem açúcar",
            "Me lembre as aulas de amanhã",
            "Adiciona uma reunião às 15h na agenda",
            "O que eu tenho às 15h?",
            "que horas são?",
            "eu me lembro de ontem",
            "me lembro que eu gosto de chá",
            "não me lembro às 15h",
            "Boa noite Jarvis, não me lembra daqui a 5 minutos",
        ):
            self.assertIsNone(lembretes.intencao(frase, self.agora), frase)

    def test_intencao_gerenciar_listar_e_cancelar(self):
        for f in ("quais lembretes eu tenho?", "Quais lembrates eu tenho Jarvis?",
                  "Jarvis, lista os meus lembretes",
                  "tenho algum lembrete?", "quais timers eu tenho, por favor?"):
            self.assertEqual(lembretes.intencao_gerenciar(f), "listar", f)
        for f in ("cancela os lembretes", "Jarvis, cancela todos os lembretes",
                  "apaga os lembretes, Jarvis", "limpa os lembretes"):
            self.assertEqual(lembretes.intencao_gerenciar(f), "cancelar_todos", f)
        for f in ("cancela o timer, Jarvis", "para o timer", "cancela o último timer"):
            self.assertEqual(lembretes.intencao_gerenciar(f), "cancelar_timer", f)
        for f in ("cancela o lembrete", "cancela o último lembrete"):
            self.assertEqual(lembretes.intencao_gerenciar(f), "cancelar_um", f)
        for f in ("não cancela os lembretes", "boa noite Jarvis, não cancela os lembretes",
                  "como cancelar lembretes?", "me lembra às 15h de sair"):
            self.assertIsNone(lembretes.intencao_gerenciar(f), f)
        # Privacidade e divisão de pedidos compostos
        self.assertTrue(lembretes.parece_lembrete("me lembra de ligar pro João"))
        self.assertTrue(lembretes.parece_lembrete("Boa noite Jarvis, é, me lembro daqui um minuto de beber água"))
        self.assertFalse(lembretes.parece_lembrete("Me lembre as aulas de amanhã"))
        self.assertFalse(lembretes.parece_lembrete("eu me lembro de ontem"))
        self.assertEqual(
            acoes.dividir_pedidos("abre o GitHub e timer de 5 minutos"),
            ["abre o GitHub", "timer de 5 minutos"],
        )


class TestRepositorioLembretes(unittest.TestCase):
    def test_sqlite_temporario_permissao_e_operacoes(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "lembretes.db"
            repo = lembretes.RepositorioLembretes(arq, max_pendentes=3)
            try:
                # Leitura antes da 1ª escrita não cria arquivo
                self.assertEqual(repo.listar_pendentes(), [])
                self.assertFalse(arq.exists())

                l1 = repo.adicionar(2000.0, "segundo")
                l2 = repo.adicionar(1000.0, "primeiro")
                self.assertTrue(arq.exists())
                self.assertEqual(stat.S_IMODE(arq.stat().st_mode), 0o600)
                self.assertEqual([x.id for x in repo.listar_pendentes()], [l2.id, l1.id])

                # Limite max_pendentes
                repo.adicionar(3000.0, "terceiro")
                with self.assertRaises(RuntimeError):
                    repo.adicionar(4000.0, "quarto")

                # Coletar vencidos marca feito=1 e não dispara de novo
                venc, desc = repo.coletar_vencidos(1500.0)
                self.assertEqual(([x.texto for x in venc], desc), (["primeiro"], 0))
                self.assertEqual(repo.coletar_vencidos(1500.0), ([], 0))

                # Cancelar restantes
                self.assertEqual(repo.cancelar_todos(), 2)
                self.assertEqual(repo.listar_pendentes(), [])
            finally:
                repo.fechar()


class TestDisparadorEAvisos(unittest.TestCase):
    def test_disparo_com_relogio_falso_e_recuperacao_ao_reiniciar(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "lembretes.db"
            repo = lembretes.RepositorioLembretes(arq)
            agora = [10_000.0]
            entregues: list[tuple[str, str]] = []

            class AvisosFalso:
                def receber(self, texto: str, prioridade: str = "normal"):
                    entregues.append((texto, prioridade))
                    return {"status": "falando", "fila": 1}

            try:
                # Antes de subir o Disparador (simulando serviço parado):
                # 1) atrasado há 2 h (> 1 h) -> descartado
                repo.adicionar(agora[0] - 7200.0, "antigo demais")
                # 2) atrasado há 20 min (<= 1 h) -> falado ao subir
                repo.adicionar(agora[0] - 1200.0, "tirar o bolo")
                # 3) futuro (+30 s) -> fica pendente até o relógio avançar
                repo.adicionar(agora[0] + 30.0, "ligar pro João")

                disp = lembretes.Disparador(
                    repo,
                    AvisosFalso().receber,
                    relogio=lambda: agora[0],
                    intervalo_s=0.05,
                )
                disp.iniciar()
                try:
                    # Recuperação imediata no iniciar()
                    self.assertEqual(
                        entregues,
                        [("Senhor, lembrete: tirar o bolo.", "urgente")],
                    )
                    self.assertEqual([x.texto for x in repo.listar_pendentes()], ["ligar pro João"])

                    # Avança o relógio falso para depois do 3º lembrete
                    agora[0] += 35.0
                    for _ in range(40):
                        if len(entregues) >= 2:
                            break
                        time.sleep(0.02)
                    self.assertEqual(
                        entregues,
                        [
                            ("Senhor, lembrete: tirar o bolo.", "urgente"),
                            ("Senhor, lembrete: ligar pro João.", "urgente"),
                        ],
                    )
                    self.assertEqual(repo.listar_pendentes(), [])
                finally:
                    disp.parar()
            finally:
                repo.fechar()

    def test_sessao_ativa_adia_aviso_e_fala_ao_terminar(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = lembretes.RepositorioLembretes(Path(tmp) / "lembretes.db")
            falados: list[str] = []
            falou_ev = threading.Event()
            sessao_ativa = threading.Event()
            sessao_ativa.set()  # sessão aberta: lembrete NÃO pode interromper!

            class VozFalsa:
                def falar(self, texto: str, ao_nivel=None, parar=None):
                    falados.append(texto)
                    falou_ev.set()
                    return False

            avisos = mcp_voz.ServidorAvisos(VozFalsa(), porta=0, em_sessao=sessao_ativa.is_set)
            agora = [5000.0]
            disp = lembretes.Disparador(
                repo, avisos.receber, relogio=lambda: agora[0], intervalo_s=0.05
            )
            try:
                repo.adicionar(5010.0, "beber água")
                agora[0] = 5015.0
                self.assertEqual(disp.verificar_uma_vez(), 1)
                time.sleep(0.15)
                # Enquanto a sessão está ativa, nada é falado por cima
                self.assertEqual(falados, [])

                # Encerra sessão e drena fila -> agora fala o lembrete urgente!
                sessao_ativa.clear()
                self.assertEqual(avisos.drenar_fila(), 1)
                self.assertTrue(falou_ev.wait(2.0))
                self.assertEqual(falados, ["Senhor, lembrete: beber água."])
            finally:
                disp.parar()
                avisos.parar()
                repo.fechar()

    def test_falha_ou_fila_cheia_nao_perde_lembrete_e_tenta_novamente(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = lembretes.RepositorioLembretes(Path(tmp) / "lembretes.db")
            agora = [1000.0]
            respostas = iter([
                {"status": "fila_cheia", "fila": 10},
                RuntimeError("falha temporária"),
                {"status": "falando", "fila": 1},
            ])
            entregues: list[str] = []

            def entregar_instavel(texto: str, _prio: str):
                r = next(respostas)
                if isinstance(r, Exception):
                    raise r
                if r.get("status") in ("falando", "enfileirado"):
                    entregues.append(texto)
                return r

            disp = lembretes.Disparador(
                repo, entregar_instavel, relogio=lambda: agora[0], backoff_base_s=0.0
            )
            try:
                repo.adicionar(990.0, "tomar remédio")
                # 1ª tentativa: fila_cheia -> continua pendente (feito = 0)!
                self.assertEqual(disp.verificar_uma_vez(), 0)
                self.assertEqual(len(repo.listar_pendentes()), 1)
                # 2ª tentativa: exceção -> continua pendente!
                self.assertEqual(disp.verificar_uma_vez(), 0)
                self.assertEqual(len(repo.listar_pendentes()), 1)
                # 3ª tentativa: sucesso -> agora marca feito = 1!
                self.assertEqual(disp.verificar_uma_vez(), 1)
                self.assertEqual(repo.listar_pendentes(), [])
                self.assertEqual(entregues, ["Senhor, lembrete: tomar remédio."])
            finally:
                repo.fechar()

    def test_falha_permanente_faz_backoff_e_descarta_apos_limite(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = lembretes.RepositorioLembretes(Path(tmp) / "lembretes.db")
            agora = [1000.0]
            mono = [100.0]
            chamadas = [0]

            def sempre_falha(_texto: str, _prio: str):
                chamadas[0] += 1
                raise RuntimeError("voz quebrada")

            disp = lembretes.Disparador(
                repo,
                sempre_falha,
                relogio=lambda: agora[0],
                relogio_mono=lambda: mono[0],
                max_tentativas=3,
                backoff_base_s=2.0,
            )
            try:
                repo.adicionar(990.0, "aviso teimoso")
                # Tentativa 1 em t=100 -> agenda próximo retry em t=102 (+2s)
                disp.verificar_uma_vez()
                self.assertEqual(chamadas[0], 1)
                # Em t=101 (dentro do backoff): NÃO tenta de novo nem spamma
                mono[0] = 101.0
                disp.verificar_uma_vez()
                self.assertEqual(chamadas[0], 1)
                # Tentativa 2 em t=102 -> próximo retry em t=106 (+4s)
                mono[0] = 102.0
                disp.verificar_uma_vez()
                self.assertEqual(chamadas[0], 2)
                mono[0] = 105.0
                disp.verificar_uma_vez()
                self.assertEqual(chamadas[0], 2)
                # Tentativa 3 em t=106 -> atinge max_tentativas=3 e descarta!
                mono[0] = 106.0
                disp.verificar_uma_vez()
                self.assertEqual(chamadas[0], 3)
                self.assertEqual(repo.listar_pendentes(), [])

                # fila_cheia NÃO conta como tentativa de erro: espera a fila esvaziar (até 1 h)
                fila_chamadas = [0]

                def fila_cheia_depois_ok(_texto: str, _prio: str):
                    fila_chamadas[0] += 1
                    if fila_chamadas[0] <= 5:
                        return {"status": "fila_cheia", "fila": 10}
                    return {"status": "falando", "fila": 1}

                disp2 = lembretes.Disparador(
                    repo,
                    fila_cheia_depois_ok,
                    relogio=lambda: agora[0],
                    relogio_mono=lambda: mono[0],
                    max_tentativas=2,
                    backoff_base_s=2.0,
                )
                repo.adicionar(995.0, "esperando fila")
                for _ in range(5):
                    mono[0] += 3.0
                    self.assertEqual(disp2.verificar_uma_vez(), 0)
                # Mesmo após 5x fila_cheia (> max_tentativas=2), continua pendente e entrega na 6ª!
                self.assertEqual(len(repo.listar_pendentes()), 1)
                mono[0] += 3.0
                self.assertEqual(disp2.verificar_uma_vez(), 1)
                self.assertEqual(repo.listar_pendentes(), [])
            finally:
                repo.fechar()

    def test_entregador_voz_reserva_sem_servidor_avisos(self):
        falados: list[str] = []
        falou_ev = threading.Event()
        sessao_ativa = threading.Event()
        sessao_ativa.set()

        class VozFalsa:
            def falar(self, texto: str):
                falados.append(texto)
                falou_ev.set()

        entregador = lembretes.EntregadorVoz(VozFalsa(), em_sessao=sessao_ativa.is_set)
        try:
            self.assertEqual(entregador.receber("Senhor, lembrete: café.")["status"], "enfileirado")
            time.sleep(0.1)
            self.assertEqual(falados, [])
            sessao_ativa.clear()
            self.assertEqual(entregador.drenar_fila(), 1)
            self.assertTrue(falou_ev.wait(2.0))
            self.assertEqual(falados, ["Senhor, lembrete: café."])
        finally:
            entregador.parar()


class TestLembretesNaSessao(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)

    def test_criar_listar_cancelar_e_privacidade_no_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "lembretes.db"
            cfg = copy.deepcopy(CFG)
            cfg["lembretes"] = {"ativo": True, "arquivo": str(arq)}
            agora_fixo = datetime(2026, 11, 25, 14, 0, 0, tzinfo=FUSO)

            with trocar("agora_no_fuso", return_value=agora_fixo):
                saida, _, ao_llm = rodar_sessao(
                    cfg,
                    [
                        "me lembra às 15:10 de ligar pro João",
                        "quais lembretes eu tenho?",
                        "cancela os lembretes",
                        "tchau",
                    ],
                )
            self.assertEqual(ao_llm, [])
            self.assertIn("Você: (pedido de lembrete; fora do log)", saida)
            self.assertIn("turno: lembrete criar", saida)
            self.assertIn("Jarvis: Lembrete para as 15h10, senhor.", saida)
            self.assertIn("turno: lembrete listar", saida)
            self.assertIn("turno: lembrete cancelar", saida)
            self.assertIn("Jarvis: Lembrete cancelado, senhor.", saida)
            # O conteúdo pessoal do lembrete NUNCA aparece no log!
            self.assertNotIn("ligar pro João", saida)

            repo = lembretes.RepositorioLembretes(arq)
            try:
                self.assertEqual(repo.listar_pendentes(), [])
            finally:
                repo.fechar()

    def test_cancelar_singular_vs_plural_com_confirmacao_e_limite(self):
        # Vocabulário próprio de confirmação de cancelamento
        for sim in ("sim", "cancela todos", "pode cancelar", "sim cancela", "apaga todos", "limpa tudo"):
            self.assertIs(lembretes.resposta_confirmacao_cancelar(sim), True, sim)
        for nao in ("não", "não cancela", "mantém", "deixa pra lá"):
            self.assertIs(lembretes.resposta_confirmacao_cancelar(nao), False, nao)
        for outro in ("que horas são?", "guarda", "pode fechar"):
            self.assertIsNone(lembretes.resposta_confirmacao_cancelar(outro), outro)

        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "lembretes.db"
            cfg = copy.deepcopy(CFG)
            cfg["lembretes"] = {"ativo": True, "arquivo": str(arq), "max_pendentes": 2}
            agora_fixo = datetime(2026, 11, 25, 14, 0, 0, tzinfo=FUSO)

            with trocar("agora_no_fuso", return_value=agora_fixo):
                saida, _, ao_llm = rodar_sessao(
                    cfg,
                    [
                        # Timer COM descrição ("café") criado ANTES de um lembrete comum ("pagar conta"):
                        # graças à coluna tipo='timer', "cancela o timer" apaga "café", não "pagar conta"!
                        "timer de 10 minutos pro café",
                        "me lembra às 15h de pagar conta",
                        "timer de 5 minutos",    # estoura limite max_pendentes=2
                        "cancela os lembretes",  # 2 pendentes -> pede confirmação!
                        "não",
                        "cancela o timer",       # singular -> apaga SÓ o timer ("café"), mantém "pagar conta"
                        "timer de 5 minutos",    # volta a ter 2 pendentes
                        "cancela os lembretes",
                        "cancela todos",         # resposta natural confirma e apaga ambos!
                        "tchau",
                    ],
                )
            self.assertEqual(ao_llm, [])
            self.assertIn("Você já atingiu o limite de lembretes pendentes, senhor.", saida)
            self.assertIn("Você tem 2 lembretes pendentes. Cancela todos, senhor?", saida)
            self.assertIn("Certo, mantive seus lembretes, senhor.", saida)
            self.assertIn("Jarvis: Timer cancelado, senhor.", saida)
            self.assertIn("Jarvis: Cancelei 2 lembretes, senhor.", saida)
            self.assertNotIn("pagar conta", saida)

            repo = lembretes.RepositorioLembretes(arq)
            try:
                self.assertEqual(repo.listar_pendentes(), [])
            finally:
                repo.fechar()

    def test_privacidade_em_composto_e_transcricao_incerta(self):
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "lembretes.db"
            cfg = copy.deepcopy(CFG)
            cfg["lembretes"] = {"ativo": True, "arquivo": str(arq)}
            agora_fixo = datetime(2026, 11, 25, 14, 0, 0, tzinfo=FUSO)

            # 1) Frase composta com lembrete incompleto e transcrição incerta (logprob baixo)
            #    NÃO vazam o texto do lembrete no log!
            with trocar("agora_no_fuso", return_value=agora_fixo):
                saida, _, _ = rodar_sessao(
                    cfg,
                    [
                        "me lembra de ligar pro segredo123 e pesquisa gatos",
                        {"text": "me lembra às 15h de senha_secreta_99", "logprob": -1.6},
                        "tchau",
                    ],
                )
            self.assertNotIn("segredo123", saida)
            self.assertNotIn("senha_secreta_99", saida)
            self.assertEqual(saida.count("Você: (pedido de lembrete; fora do log)"), 2)
            self.assertIn("turno: incerto", saida)

            # 2) Sem disparador ativo, recusa criar lembrete em vez de confirmar falsamente
            from microfone_falso import MicrofoneFalso

            cfg_m = copy.deepcopy(cfg)
            cfg_m["gravacao"]["descartar_abertura_s"] = 0.1
            restantes = ["timer de 5 minutos", "tchau"]
            buf2 = io.StringIO()
            with (trocar("agora_no_fuso", return_value=agora_fixo),
                  trocar("Microfone", lambda c: MicrofoneFalso(c, ritmo=0.05)),
                  trocar("tocar_bipe", lambda _c: None),
                  trocar("fone_conectado", lambda: False),
                  trocar("transcrever",
                                    lambda *_a: {"text": restantes.pop(0) if restantes else "tchau",
                                                 "language": "pt", "confidence": 1.0}),
                  redirect_stdout(buf2)):
                claps.executar_sessao(cfg_m, voz=None, tela=None, lembretes_disparador_ativo=False)
            self.assertIn("Não consigo disparar lembretes sem voz ativa, senhor.", buf2.getvalue())


class TestLembretesComoFerramentaDoLLM(unittest.TestCase):
    """O atalho tem prioridade; o que ele não pega vai ao LLM, que chama criar_lembrete."""

    FALAS = ("Tá, então eu quero um lembrete amanhã às 3h25 que vai ter jogo do Barcelona, por favor",
             "Salva um lembrete pra mim amanhã às 4h25 do jogo do Barcelona, por favor")

    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)

    def _rodar(self, falas, quando, texto="jogo do Barcelona"):
        import json
        enviadas = []
        retornos = []
        real = claps.ferramentas.executar

        def espiao(*a, **kw):
            r = real(*a, **kw)
            retornos.append(r)
            return r

        def llm(ferramentas):
            enviadas.append([t["function"]["name"] for t in (ferramentas or [])])
            if len(enviadas) > 1:
                return "ok"
            args = {"texto": texto, "quando": quando}
            return {"content": "", "tool_calls": [{"id": "1", "type": "function", "function": {
                "name": "criar_lembrete", "arguments": json.dumps(args)}}]}

        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "lembretes.db"
            cfg = copy.deepcopy(CFG)
            cfg["lembretes"] = {"ativo": True, "arquivo": str(arq)}
            agora_fixo = datetime(2026, 12, 1, 20, 0, 0, tzinfo=FUSO)
            with trocar("agora_no_fuso", return_value=agora_fixo), \
                    mock.patch.object(claps.ferramentas, "executar", espiao):
                saida, executados, ao_llm = rodar_sessao(cfg, list(falas) + ["tchau"],
                                                         resposta_llm=llm)
            repo = lembretes.RepositorioLembretes(arq)
            try:
                gravados = repo.listar_pendentes()
            finally:
                repo.fechar()
        return saida, ao_llm, enviadas, retornos, gravados

    def test_falas_reais_do_log_viram_lembrete_pela_ferramenta(self):
        for fala, quando, hora in ((self.FALAS[0], "2026-12-02T03:25", "3h25"),
                                   (self.FALAS[1], "2026-12-02T04:25", "4h25")):
            with self.subTest(fala=fala):
                saida, ao_llm, enviadas, retornos, gravados = self._rodar([fala], quando)
                self.assertEqual(len(ao_llm), 1)  # o atalho não pegou: foi ao LLM
                self.assertIn("criar_lembrete", enviadas[0])
                self.assertEqual(retornos[0],
                                 [("criar_lembrete", f"Lembrete para amanhã às {hora}, senhor.")])
                self.assertEqual([g.texto for g in gravados], ["jogo do Barcelona"])
                self.assertIn("turno: ferramenta criar_lembrete", saida)
                # privacidade: nem a fala nem o texto do lembrete aparecem no log
                self.assertIn("Você: (pedido de lembrete; fora do log)", saida)
                self.assertNotIn("Barcelona", saida)

    def test_me_lembra_de_desligar_o_computador_e_lembrete_e_nao_energia(self):
        saida, ao_llm, _, _, gravados = self._rodar(
            ["me lembra de desligar o computador às 22h"], "2026-12-01T22:00")
        self.assertEqual(ao_llm, [])  # o atalho de lembretes resolve, sem LLM
        self.assertEqual(len(gravados), 1)
        self.assertIn("turno: lembrete criar", saida)
        self.assertNotIn("pendente", saida)
        self.assertNotIn("Desligar", saida)


if __name__ == "__main__":
    unittest.main()
