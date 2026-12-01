"""Desligar/reiniciar o notebook (pc.py + claps.py): confirmação obrigatória, atraso cancelável,
modo simulado e o [pc.bluetooth] do comandos.local.toml.

Rodar: JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest tests.test_pc_fluxo -v
Nada aqui desliga nada: `pc.subprocess.run` e `pc.shutil.which` ficam sempre mockados e o
timer do atraso é falso (disparado à mão), exceto num teste com Timer real e modo simulado.
"""

import contextlib
import copy
import io
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import claps  # noqa: E402
import midia  # noqa: E402
import pc  # noqa: E402
from microfone_falso import trocar  # noqa: E402
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402

MAC = "AA:BB:CC:DD:EE:FF"  # valor fictício de teste
GDBUS = "/usr/bin/gdbus"
_METODO = {"poweroff": "RequestShutdown", "reboot": "RequestReboot"}


def argv_gnome(verbo):
    """argv esperado: pede ao gnome-session (o systemctl sem terminal é barrado pelo inibidor)."""
    return [GDBUS, "call", "--session", "--dest", "org.gnome.SessionManager",
            "--object-path", "/org/gnome/SessionManager",
            "--method", f"org.gnome.SessionManager.{_METODO[verbo]}"]


class TimerFalso:
    """Mesma interface de threading.Timer usada pelo pc.py; só dispara com disparar()."""
    criados: list["TimerFalso"] = []

    def __init__(self, intervalo, funcao, args=(), kwargs=None):
        self.intervalo, self.funcao = intervalo, funcao
        self.args, self.kwargs = tuple(args), dict(kwargs or {})
        self.iniciado = self.cancelado = False
        self.daemon = False
        TimerFalso.criados.append(self)

    def start(self):
        self.iniciado = True

    def cancel(self):
        self.cancelado = True

    def disparar(self):
        # Como o threading.Timer: cancel() antes do prazo impede a chamada.
        if self.iniciado and not self.cancelado:
            self.funcao(*self.args, **self.kwargs)


class BaseEnergia(unittest.TestCase):
    def setUp(self):
        TimerFalso.criados = []
        pilha = contextlib.ExitStack()
        self.addCleanup(pilha.close)
        pilha.enter_context(mock.patch.object(pc, "_criar_timer", TimerFalso))
        self.which = pilha.enter_context(mock.patch("pc.shutil.which", return_value=GDBUS))
        self.run = pilha.enter_context(mock.patch("pc.subprocess.run"))
        # A trava JARVIS_SEM_MICROFONE=1 força o simulado; aqui o ambiente do pc.py é
        # injetado sem ela para provar o argv (o run continua mockado).
        pilha.enter_context(mock.patch.object(pc, "_ambiente", {}))
        self.addCleanup(self._limpar)
        self._limpar()

    @staticmethod
    def _limpar():
        with contextlib.redirect_stdout(io.StringIO()):
            pc.cancelar_desligamento()

    def disparar_todos(self, saida=None):
        buf = saida if saida is not None else io.StringIO()
        with contextlib.redirect_stdout(buf):
            for t in list(TimerFalso.criados):
                t.disparar()
        return buf.getvalue()


class TestConfirmacaoEnergia(unittest.TestCase):
    def test_sim_e_verbo_da_propria_acao_confirmam(self):
        for frase in ("sim", "Sim, senhor", "sim, desliga", "pode desligar", "desliga",
                      "desligar", "sim, pode desligar o notebook", "Jarvis, sim"):
            with self.subTest(frase=frase):
                self.assertIs(pc.confirmacao_energia(frase, "desligar"), True)
        for frase in ("sim", "reinicia", "pode reiniciar", "sim, reinicia"):
            with self.subTest(frase=frase):
                self.assertIs(pc.confirmacao_energia(frase, "reiniciar"), True)

    def test_verbo_da_outra_acao_nao_confirma(self):
        for frase in ("reinicia", "pode reiniciar", "sim, reinicia"):
            with self.subTest(frase=frase):
                self.assertIsNot(pc.confirmacao_energia(frase, "desligar"), True)
        for frase in ("desliga", "pode desligar", "sim, desliga"):
            with self.subTest(frase=frase):
                self.assertIsNot(pc.confirmacao_energia(frase, "reiniciar"), True)

    def test_neutros_ambiguos_e_ruido_nao_confirmam(self):
        for frase in ("ok", "beleza", "pode", "claro", "isso", "tá", "que horas são?",
                      "", "hã", "ah, sim?", "é sério?", "desliga a música", "fechar", "guarda"):
            with self.subTest(frase=frase):
                self.assertIsNot(pc.confirmacao_energia(frase, "desligar"), True)

    def test_negacoes_cancelam(self):
        for frase in ("não", "cancela", "não desliga", "sim, não desliga", "nem pensar"):
            with self.subTest(frase=frase):
                self.assertIs(pc.confirmacao_energia(frase, "desligar"), False)

    def test_outro_alvo_nao_confirma(self):  # F1.7: "sim" + verbo com outro alvo NÃO desliga
        for frase in ("Sim, desliga a música", "sim, desliga a música e o pc",
                      "sim, desliga o pc e a música", "Sim, desliga a máquina de lavar",
                      "sim, desliga o vídeo", "pode desligar a luz", "sim, desliga a tv",
                      "sim, desliga o notebook depois", "sim, desliga isso"):
            with self.subTest(frase=frase):
                self.assertIsNone(pc.confirmacao_energia(frase, "desligar"))
        for frase in ("sim, reinicia o roteador", "Sim, reinicia a máquina de lavar"):
            with self.subTest(frase=frase):
                self.assertIsNone(pc.confirmacao_energia(frase, "reiniciar"))

    def test_so_alvo_do_pc_cortesia_e_vocativo_confirmam(self):  # F1.7: não pode regredir
        for frase in ("sim, desliga o notebook", "desliga", "sim", "Sim?",
                      "Jarvis, sim, pode desligar", "Sim, desliga a máquina",
                      "sim, desliga o computador, por favor", "sim, senhor, desliga o pc",
                      "sim, com certeza", "sim, desliga meu notebook"):
            with self.subTest(frase=frase):
                self.assertIs(pc.confirmacao_energia(frase, "desligar"), True)
        for frase in ("sim, reinicia o computador", "Jarvis, pode reiniciar a máquina"):
            with self.subTest(frase=frase):
                self.assertIs(pc.confirmacao_energia(frase, "reiniciar"), True)


class TestMaquinaSoComoAlvoFinal(unittest.TestCase):
    """F1.8: "máquina" só é o PC no fim da frase. pc.intencao já exige a frase inteira
    (só extras em volta), então "máquina de lavar" nunca casa; estes testes travam isso."""

    def test_maquina_de_lavar_nao_e_o_pc(self):
        for frase in ("desliga a máquina de lavar", "reinicia a máquina de lavar",
                      "bloqueia a máquina de lavar", "desliga a máquina de café",
                      "Jarvis, desliga a máquina de lavar, por favor"):
            with self.subTest(frase=frase):
                self.assertIsNone(pc.intencao(frase))

    def test_maquina_no_fim_e_o_pc(self):
        for frase, acao in (("desliga a máquina", "desligar"), ("reinicia a máquina", "reiniciar"),
                            ("bloqueia a máquina", "bloquear"),
                            ("Jarvis, desliga a máquina, por favor", "desligar")):
            with self.subTest(frase=frase):
                self.assertEqual(pc.intencao(frase), acao)


class TestReconheceCancelamento(unittest.TestCase):
    def test_positivos(self):
        for frase in ("cancela", "Cancelar!", "Jarvis, cancela", "não desliga", "não",
                      "não reinicia", "para", "espera", "espera aí", "pare", "cancela isso",
                      "cancela por favor", "não desliga o notebook", "pode parar",
                      "pode cancelar", "opa, cancela", "peraí cancela", "eu disse cancela",
                      "melhor não", "mudei de ideia", "agora não", "desliga não", "chega",
                      "esquece isso"):
            with self.subTest(frase=frase):
                self.assertTrue(pc.eh_cancelar_desligamento(frase))

    def test_negativos(self):
        # "que horas são" saiu daqui na revisão F1: "que" no prazo agora cancela (na dúvida).
        for frase in ("sim", "tchau", "abre o chrome", "", "desliga"):
            with self.subTest(frase=frase):
                self.assertFalse(pc.eh_cancelar_desligamento(frase))


class TestCancelaComDuvidaNoAtraso(unittest.TestCase):  # revisão F1: na dúvida cancela
    def test_pergunta_ou_espanto_cancela(self):
        for frase in ("O quê?", "Hã?", "Que?", "Como?", "Hein", "Oi", "ha", "tudo certo?",
                      "que horas são"):
            with self.subTest(frase=frase):
                self.assertTrue(pc.eh_cancelar_desligamento(frase))

    def test_sem_duvida_nao_cancela(self):
        for frase in ("sim", "tchau", "valeu"):
            with self.subTest(frase=frase):
                self.assertFalse(pc.eh_cancelar_desligamento(frase))


class TestTravaPadrao(unittest.TestCase):
    def test_ambiente_padrao_e_o_do_processo(self):
        import os
        self.assertIs(pc._ambiente, os.environ)  # a trava lê o JARVIS_SEM_MICROFONE real
        self.assertEqual(os.environ.get("JARVIS_SEM_MICROFONE"), "1")  # suíte roda travada
        self.assertTrue(pc._travado())


class TestAgendamento(BaseEnergia):
    def test_trava_sem_microfone_forca_simulado(self):
        with mock.patch.object(pc, "_ambiente", {"JARVIS_SEM_MICROFONE": "1"}):
            with contextlib.redirect_stdout(io.StringIO()):
                pc.agendar_desligamento("desligar", {"simular_desligar": False})
            saida = self.disparar_todos()
        self.run.assert_not_called()
        self.assertIn("simulado: poweroff", saida)

    def test_simulado_por_padrao_nunca_chama_subprocess(self):
        for cfg_pc in ({}, {"atraso_desligar": 10}, {"simular_desligar": True},
                       {"simular_desligar": "não"}, None):
            with self.subTest(cfg_pc=cfg_pc):
                TimerFalso.criados = []
                with contextlib.redirect_stdout(io.StringIO()):
                    pc.agendar_desligamento("desligar", cfg_pc)
                saida = self.disparar_todos()
                self.assertIn("simulado: poweroff", saida)
        self.run.assert_not_called()

    def test_fala_e_atraso(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(pc.aviso_desligamento("desligar", {"atraso_desligar": 10}),
                             "Desligando em 10 segundos, diga cancelar, senhor.")
            self.assertEqual(pc.aviso_desligamento("reiniciar", {"atraso_desligar": 7}),
                             "Reiniciando em 7 segundos, diga cancelar, senhor.")
            pc.agendar_desligamento("desligar", {"atraso_desligar": 10})
        self.assertEqual(TimerFalso.criados[-1].intervalo, 10)
        self.assertTrue(TimerFalso.criados[-1].iniciado)
        self.assertEqual(pc.desligamento_pendente(), "desligar")
        for invalido in (0, -1, "10", True, 10_000):
            with self.subTest(atraso=invalido), contextlib.redirect_stdout(io.StringIO()):
                pc.agendar_desligamento("desligar", {"atraso_desligar": invalido})
                self.assertEqual(TimerFalso.criados[-1].intervalo, pc.ATRASO_PADRAO_S)

    def test_real_executa_argv_fixo_sem_shell(self):
        for acao, verbo in (("desligar", "poweroff"), ("reiniciar", "reboot")):
            with self.subTest(acao=acao):
                self.run.reset_mock()
                TimerFalso.criados = []
                with contextlib.redirect_stdout(io.StringIO()):
                    pc.agendar_desligamento(acao, {"simular_desligar": False})
                self.run.assert_not_called()  # só depois do atraso
                self.disparar_todos()
                self.run.assert_called_once()
                self.which.assert_called_with("gdbus")
                self.assertEqual(self.run.call_args.args[0], argv_gnome(verbo))
                self.assertFalse(self.run.call_args.kwargs.get("shell", False))
                self.assertIn("timeout", self.run.call_args.kwargs)
                self.assertIsNone(pc.desligamento_pendente())

    def test_cancelar_no_prazo_nao_executa(self):
        with contextlib.redirect_stdout(io.StringIO()):
            pc.agendar_desligamento("desligar", {"simular_desligar": False})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(pc.cancelar_desligamento())
            self.assertFalse(pc.cancelar_desligamento())  # nada mais pendente
        self.assertTrue(TimerFalso.criados[-1].cancelado)
        # Mesmo que o timer dispare (corrida com o cancel), o id não bate e nada roda.
        TimerFalso.criados[-1].cancelado = False
        self.disparar_todos()
        self.run.assert_not_called()
        self.assertIsNone(pc.desligamento_pendente())

    def test_reagendar_substitui_o_anterior(self):
        with contextlib.redirect_stdout(io.StringIO()):
            pc.agendar_desligamento("desligar", {"simular_desligar": False})
            pc.agendar_desligamento("reiniciar", {"simular_desligar": False})
        self.assertTrue(TimerFalso.criados[0].cancelado)
        TimerFalso.criados[0].cancelado = False
        self.disparar_todos()
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[0], argv_gnome("reboot"))

    def test_gdbus_ausente_nao_quebra(self):
        self.which.return_value = None
        with contextlib.redirect_stdout(io.StringIO()):
            pc.agendar_desligamento("desligar", {"simular_desligar": False})
        self.disparar_todos()
        self.run.assert_not_called()

    def test_timer_real_simulado(self):
        with mock.patch.object(pc, "_criar_timer", pc.threading.Timer):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                pc.agendar_desligamento("desligar", {"atraso_desligar": 0.05})
                fim = time.monotonic() + 2
                while pc.desligamento_pendente() is not None and time.monotonic() < fim:
                    time.sleep(0.01)
                time.sleep(0.05)
        self.assertIsNone(pc.desligamento_pendente())
        self.assertIn("simulado: poweroff", buf.getvalue())
        self.run.assert_not_called()


class TestFluxoSessao(BaseEnergia):
    def setUp(self):
        super().setUp()
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["pc"] = {"ativo": True, "atraso_desligar": 10, "simular_desligar": False,
                          "bluetooth": {"fone": MAC}}

    def _rodar(self, falas):
        saida, _, ao_llm = rodar_sessao(self.cfg, falas)
        saida += self.disparar_todos()  # o prazo "acaba" depois da sessão
        return saida, ao_llm

    def test_confirmado_sem_cancelamento_executa_poweroff(self):
        saida, ao_llm = self._rodar(["desliga o notebook", "sim", "tchau"])
        self.assertIn("Jarvis: Quer mesmo desligar o notebook, senhor?", saida)
        self.assertIn("Jarvis: Desligando em 10 segundos, diga cancelar, senhor.", saida)
        self.assertIn("turno: pc desligar pendente", saida)
        self.assertIn("turno: pc desligar confirmado", saida)
        self.assertEqual(ao_llm, [])
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[0], argv_gnome("poweroff"))

    def test_reiniciar_confirmado(self):
        self._rodar(["Jarvis, reinicia o computador", "pode reiniciar", "tchau"])
        self.assertEqual(self.run.call_args.args[0], argv_gnome("reboot"))

    def test_confirmacao_negada_nao_executa(self):
        for resposta in ("não", "cancela", "não desliga"):
            with self.subTest(resposta=resposta):
                TimerFalso.criados = []
                saida, _ = self._rodar(["desliga o notebook", resposta, "tchau"])
                self.assertEqual(TimerFalso.criados, [])
                self.assertNotIn("Desligando em", saida)
        self.run.assert_not_called()

    def test_ambiguo_ruido_ou_outro_assunto_nao_executa(self):
        for resposta in ("ok", "beleza", "pode", "que horas são", "hã", "reinicia",
                         "conta uma piada"):
            with self.subTest(resposta=resposta):
                TimerFalso.criados = []
                saida, _ = self._rodar(["desliga o notebook", resposta, "sim", "tchau"])
                self.assertEqual(TimerFalso.criados, [])
                self.assertNotIn("Desligando em", saida)
        self.run.assert_not_called()

    def test_sim_com_outro_alvo_nao_agenda(self):  # F1.7 (log 2026-11-30)
        for resposta in ("sim, desliga a música", "sim, desliga a música e o pc",
                         "sim, desliga a máquina de lavar"):
            with self.subTest(resposta=resposta):
                TimerFalso.criados = []
                saida, _ = self._rodar(["desliga o notebook", resposta, "tchau"])
                self.assertIn("turno: pc desligar descartado", saida)
                self.assertNotIn("turno: pc desligar confirmado", saida)
                self.assertNotIn("Desligando em", saida)
                self.assertEqual(TimerFalso.criados, [])
        self.run.assert_not_called()

    def test_sim_com_stt_incerto_nao_confirma(self):
        saida, _ = self._rodar(["desliga o notebook", {"text": "sim", "logprob": -9.0}, "sim",
                                "tchau"])
        self.assertIn("turno: incerto", saida)
        self.assertIn("turno: pc pendente descartado", saida)
        self.assertEqual(TimerFalso.criados, [])
        self.run.assert_not_called()

    def test_silencio_ate_o_fim_nao_executa(self):
        saida, _ = self._rodar(["desliga o notebook", "tchau"])
        self.assertEqual(TimerFalso.criados, [])
        self.run.assert_not_called()

    def test_confirmado_e_cancelado_no_atraso_nao_executa(self):
        for cancelamento in ("cancela", "não desliga", "para", "espera", "Jarvis, cancelar",
                             "pode parar", "mudei de ideia"):
            with self.subTest(cancelamento=cancelamento):
                saida, ao_llm = self._rodar(["desliga o notebook", "sim", cancelamento, "tchau"])
                self.assertIn("turno: pc desligamento cancelado", saida)
                self.assertNotIn("turno: parar", saida)  # o cancelamento vem antes do "para"
                self.assertIn("Jarvis: Cancelado, não vou desligar, senhor.", saida)
                self.assertEqual(ao_llm, [])
        self.run.assert_not_called()

    def test_pergunta_no_atraso_cancela(self):  # revisão F1 (e2e)
        for duvida in ("O quê?", "Hã?"):
            with self.subTest(duvida=duvida):
                TimerFalso.criados = []
                saida, _ = self._rodar(["desliga o notebook", "Sim?", duvida, "tchau"])
                self.assertIn("turno: pc desligar confirmado", saida)
                self.assertIn("turno: pc desligamento cancelado", saida)
                self.assertIn("Jarvis: Cancelado, não vou desligar, senhor.", saida)
        self.run.assert_not_called()

    def test_fala_filtrada_ou_incerta_no_atraso_cancela(self):
        for ruido in ("a", {"text": "cancela", "logprob": -9.0}):
            with self.subTest(ruido=ruido):
                saida, _ = self._rodar(["desliga o notebook", "sim", ruido, "tchau"])
                self.assertIn("turno: pc desligamento cancelado", saida)
                self.assertIn("Jarvis: Cancelado, não vou desligar, senhor.", saida)
        self.run.assert_not_called()

    def test_filtrado_na_pergunta_limpa_pendencia(self):
        saida, _ = self._rodar(["desliga o notebook", "a", "sim", "tchau"])
        self.assertIn("turno: filtrado", saida)
        self.assertIn("turno: pc pendente descartado", saida)
        self.assertEqual(TimerFalso.criados, [])

    def test_cancelar_armado_limpa_outras_pendencias(self):
        # Armado (desligar) -> pede reiniciar (pergunta) -> "não" cancela o armado e
        # TAMBÉM a pergunta de reiniciar: o "sim" seguinte não agenda reboot.
        saida, _ = self._rodar(["desliga o notebook", "sim", "reinicia o computador", "não",
                                "sim", "tchau"])
        self.assertIn("turno: pc desligamento cancelado", saida)
        self.assertEqual(len(TimerFalso.criados), 1)  # só o desligar original
        self.run.assert_not_called()

    def test_para_depois_da_pergunta_limpa(self):
        saida, _ = self._rodar(["desliga o notebook", "para", "sim", "tchau"])
        self.assertIn("turno: pc pendente descartado", saida)
        self.assertEqual(TimerFalso.criados, [])

    def test_duas_perguntas_na_mesma_fala_nunca_desliga(self):
        # Com 2+ lembretes, "cancela todos" pergunta também: um "sim" serviria às duas.
        # Mais seguro: a pergunta de desligar é retirada e o senhor pede de novo, sozinho.
        repo = mock.MagicMock()
        repo.listar_pendentes.return_value = [object(), object()]
        repo.cancelar_todos.return_value = 2
        # A ordem inversa hoje vai inteira ao LLM (não pergunta nada): também não desliga.
        for fala, retirada in (("desliga o pc e cancela todos os lembretes", True),
                               ("cancela todos os lembretes e desliga o pc", False)):
            with self.subTest(fala=fala), mock.patch.object(claps.lembretes, "abrir",
                                                            return_value=repo):
                TimerFalso.criados = []
                saida, _ = self._rodar([fala, "sim", "tchau"])
                self.assertEqual(TimerFalso.criados, [])
                self.assertNotIn("Quer mesmo desligar", saida)
                if retirada:
                    self.assertIn(claps.PC_UM_DE_CADA_VEZ, saida)
                    self.assertIn("turno: lembrete cancelar confirmado", saida)  # o "sim" foi dela
        self.run.assert_not_called()

    def _rodar_com_gravacoes(self, falas, roteiro, inatividade=None):
        """`roteiro`: lista de PALMAS/None/"fala"; cada "fala" é uma gravação real (não vazia)
        do microfone falso, que vira a próxima de `falas`; PALMAS/None saem na hora."""
        cfg = copy.deepcopy(self.cfg)
        if inatividade is not None:
            cfg["sessao"]["inatividade_s"] = inatividade
        real = claps.gravar_fala
        itens = list(roteiro)

        def gravar(*a, **kw):
            item = itens[0] if itens else "fala"
            if item == "fala":
                wav = real(*a, **kw)
                if wav is not None and itens:
                    itens.pop(0)
                return wav
            itens.pop(0)
            time.sleep(0.05)
            return item

        with trocar("gravar_fala", gravar):
            saida, _, _ = rodar_sessao(cfg, falas)
        return saida

    def test_palmas_no_atraso_cancela(self):
        saida = self._rodar_com_gravacoes(["desliga o notebook", "sim", "tchau"],
                                          ["fala", "fala", claps.PALMAS])
        self.assertIn("turno: pc desligamento cancelado", saida)
        self.assertIn("Jarvis: Cancelado, não vou desligar, senhor.", saida)
        self.assertIsNone(pc.desligamento_pendente())
        self.disparar_todos()
        self.run.assert_not_called()

    def test_fim_da_sessao_com_timer_armado_avisa_e_continua(self):
        saida = self._rodar_com_gravacoes(["desliga o notebook", "sim"],
                                          ["fala", "fala"] + [None] * 200, inatividade=1.0)
        self.assertIn("O desligamento continua, senhor.", saida)
        self.assertEqual(pc.desligamento_pendente(), "desligar")
        saida, _ = self._rodar(["desliga o notebook", "sim", "tchau"])
        self.assertIn("O desligamento continua, senhor.", saida)
        self.run.assert_called_once()  # disparado pelo _rodar: continuou depois do fim

    def test_desliga_a_musica_nao_e_pc(self):
        with mock.patch.object(midia, "executar", return_value="Pausado, senhor.") as m_exec:
            saida, ao_llm = self._rodar(["desliga a música", "pausa a música", "tchau"])
        self.assertNotIn("turno: pc", saida)
        self.assertEqual(TimerFalso.criados, [])
        self.assertIn("turno: midia", saida)  # "pausa a música" segue na mídia
        self.assertEqual(m_exec.call_count, 2)  # F1.6: "desliga a música" agora pausa (mídia)
        self.assertEqual(ao_llm, [])  # e não vai ao LLM nem é ação de PC
        self.run.assert_not_called()

    def test_pc_inativo_nao_intercepta(self):
        self.cfg["pc"]["ativo"] = False
        saida, ao_llm = self._rodar(["desliga o notebook", "sim", "tchau"])
        self.assertNotIn("turno: pc", saida)
        self.assertEqual(ao_llm, ["desliga o notebook", "sim"])
        self.run.assert_not_called()

    def test_acao_simples_usa_cfg_pc_e_nao_vaza_mac(self):
        self.run.return_value = mock.Mock(returncode=0, stdout="Connection successful", stderr="")
        saida, _ = self._rodar(["conecta o fone", "tchau"])
        self.assertIn("turno: pc fone_conectar", saida)
        self.assertIn("Jarvis: Fone conectado, senhor.", saida)
        self.assertEqual(self.run.call_args.args[0][1:], ["connect", MAC])
        self.assertNotIn(MAC, saida)
        self.assertNotIn(MAC.lower(), saida)


class TestCarregadorLocal(unittest.TestCase):
    BASE = (
        '[servidor]\nporta = 8000\n\n'
        '[pc]\nativo = true\natraso_desligar = 10\n\n'
        '[comandos.terminal]\n'
        'frases = ["abrir o terminal"]\n'
        'cmd = ["ptyxis"]\n'
    )

    def _carregar(self, texto_local: str) -> tuple[dict, str]:
        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            cfg_path = pasta / "config.toml"
            cfg_path.write_text(self.BASE, encoding="utf-8")
            (pasta / "comandos.local.toml").write_text(texto_local, encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cfg = claps.carregar_config(cfg_path)
            return cfg, buf.getvalue()

    def test_aceita_pc_bluetooth_e_mescla(self):
        cfg, saida = self._carregar(f'[pc.bluetooth]\nfone = "{MAC}"\n')
        self.assertEqual(cfg["pc"]["bluetooth"], {"fone": MAC})
        self.assertIs(cfg["pc"]["ativo"], True)  # o resto do [pc] do config fica
        self.assertEqual(cfg["pc"]["atraso_desligar"], 10)
        self.assertNotIn(MAC, saida)

    def test_aceita_junto_com_comandos(self):
        cfg, _ = self._carregar(
            f'[pc.bluetooth]\nfone = "{MAC}"\n\n'
            '[comandos.notas]\nfrases = ["abrir notas"]\ncmd = ["true"]\n')
        self.assertIn("notas", cfg["comandos"])
        self.assertEqual(cfg["pc"]["bluetooth"]["fone"], MAC)

    def test_recusa_outras_tabelas_sem_vazar_mac(self):
        for texto in (
            '[outra]\nx = 1\n',
            '[servidor]\nporta = 9999\n',
            f'[pc]\nativo = false\n\n[pc.bluetooth]\nfone = "{MAC}"\n',
            '[pc]\nsimular_desligar = false\n',
            f'[pc.bluetooth]\nfone = "{MAC}"\noutro = "{MAC}"\n',
            '[pc.bluetooth]\nfone = 123\n',
            f'[pc.wifi]\nrede = "{MAC}"\n',
            f'pc = "{MAC}"\n',
            f'[pc]\nbluetooth = "{MAC}"\n',
        ):
            with self.subTest(texto=texto):
                buf = io.StringIO()
                with self.assertRaises(ValueError) as ctx, contextlib.redirect_stdout(buf):
                    self._carregar(texto)
                self.assertNotIn(MAC, str(ctx.exception))
                self.assertNotIn(MAC, buf.getvalue())


if __name__ == "__main__":
    unittest.main()
