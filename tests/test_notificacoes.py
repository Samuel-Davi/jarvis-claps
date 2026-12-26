"""Testes do parser de notificações do WhatsApp (GSConnect), sem busctl nem microfone."""

import contextlib
import io
import json
import subprocess
import sys
import threading
import time
import tomllib
import unittest
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.integracoes import notificacoes  # noqa: E402

PACOTES = ("com.whatsapp", "com.whatsapp.w4b")
APPS = ("WhatsApp", "WhatsApp Business")


def linha(app_id, nid, titulo, corpo, member="AddNotification"):
    """Monta a linha JSON como o busctl --json=short a imprime."""
    dados = {}
    if titulo is not None:
        dados["title"] = {"type": "s", "data": titulo}
    if corpo is not None:
        dados["body"] = {"type": "s", "data": corpo}
    return json.dumps({
        "type": "method_call", "member": member,
        "interface": "org.gtk.Notifications",
        "payload": {"type": "ssa{sv}", "data": [app_id, nid, dados]},
    })


def ext(app_id, nid, titulo, corpo, **kw):
    return notificacoes.extrair(linha(app_id, nid, titulo, corpo, **kw), PACOTES, APPS)


GS = notificacoes.APP_GSCONNECT


class TestExtrair(unittest.TestCase):
    def test_whatsapp_por_pacote(self):
        self.assertEqual(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "João: oi"), "João")

    def test_whatsapp_por_titulo_sem_pacote_no_id(self):
        self.assertEqual(ext(GS, "d|7", "WhatsApp", "João: oi"), "João")

    def test_business_so_pelo_pacote(self):
        self.assertEqual(ext(GS, "d|0|com.whatsapp.w4b|1|x", "Loja", "João: oi"), "João")

    def test_grupo_usa_nome_da_conversa(self):
        self.assertEqual(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "Família: Ana: oi"), "Família")

    def test_outro_app_ignorado(self):
        self.assertIsNone(ext(GS, "d|7", "Gmail", "João: oi"))

    def test_outro_app_id_ignorado(self):
        self.assertIsNone(ext("org.example.X", "d|0|com.whatsapp|1|x", "WhatsApp", "João: oi"))

    def test_member_diferente_ignorado(self):
        self.assertIsNone(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "João: oi",
                              member="RemoveNotification"))

    def test_resumos_ignorados(self):
        for corpo in ("5 mensagens novas", "WhatsApp: 3 new messages", "oi"):
            with self.subTest(corpo=corpo):
                self.assertIsNone(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", corpo))

    def test_titulo_ou_corpo_ausente_ou_nao_texto(self):
        self.assertIsNone(ext(GS, "d|0|com.whatsapp|1|x", None, "João: oi"))
        self.assertIsNone(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", None))
        self.assertIsNone(ext(GS, "d|0|com.whatsapp|1|x", 5, "João: oi"))
        self.assertIsNone(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", ["João: oi"]))

    def test_nome_so_espacos(self):
        self.assertIsNone(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "  : x"))

    def test_linha_invalida(self):
        for texto in ("", "não é json", '{"payload": 3}',
                      '{"member":"AddNotification","payload":{"data":["a","b"]}}'):
            with self.subTest(texto=texto):
                self.assertIsNone(notificacoes.extrair(texto, PACOTES, APPS))

    def test_nome_limpo(self):
        self.assertEqual(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "Jo\não 😀: x"), "Jo ão")
        self.assertEqual(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "Jo\x00ão‮: x"), "João")
        self.assertEqual(len(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "A" * 200 + ": x")), 40)

    def test_texto_nunca_volta(self):
        r = ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "João: SEGREDO")
        self.assertEqual(r, "João")
        self.assertNotIn("SEGREDO", repr(r))
        self.assertIsNone(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "SEGREDO"))


class TestLimparEResumo(unittest.TestCase):
    def test_espacos_recolapsados_apos_filtrar_nao_imprimiveis(self):
        self.assertEqual(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "a \x00 b: x"), "a b")

    def test_sufixo_de_contagem_removido(self):
        for corpo, esperado in (("Grupo (3 mensagens): x", "Grupo"), ("João (2 messages): x", "João"),
                                ("Ana (1 mensagem): x", "Ana"), ("Ana (4 MENSAGENS): x", "Ana")):
            with self.subTest(corpo=corpo):
                self.assertEqual(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", corpo), esperado)
        self.assertEqual(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "Pai (casa): x"), "Pai (casa)")

    def test_emojis_e_simbolos_removidos(self):
        self.assertEqual(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "🎉 Galera 🎉: oi"), "Galera")
        self.assertIsNone(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "🎉🎉: oi"))

    def test_resumo_em_ingles(self):
        self.assertIsNone(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "3 messages: x"))
        self.assertIsNone(ext(GS, "d|0|com.whatsapp|1|x", "3 messages", "3 messages: x"))

    def test_resumo_isolado(self):
        self.assertIsNone(ext(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "3 mensagens: x"))


class TestAgrupador(unittest.TestCase):
    def test_junta_mesma_conversa(self):
        a = notificacoes.Agrupador(juntar_s=20, max_por_minuto=3)
        for t in (0, 5, 10):
            a.adicionar("João", t)
        self.assertEqual(a.prontos(19), [])
        self.assertEqual(a.prontos(20), ["3 mensagens de João no WhatsApp."])
        self.assertEqual(a.prontos(21), [])

    def test_conversas_separadas(self):
        a = notificacoes.Agrupador(juntar_s=20, max_por_minuto=3)
        a.adicionar("João", 0)
        a.adicionar("Ana", 1)
        self.assertEqual(a.prontos(21), ["Mensagem de João no WhatsApp.",
                                         "Mensagem de Ana no WhatsApp."])

    def test_limite_por_minuto(self):
        a = notificacoes.Agrupador(juntar_s=20, max_por_minuto=3)
        nomes = ["A", "B", "C", "D", "E"]
        for n in nomes:
            a.adicionar(n, 0)
        self.assertEqual(a.prontos(20), [notificacoes.frase(n, 1) for n in nomes[:3]])
        self.assertEqual(a.descartados, 2)
        self.assertEqual(a.prontos(21), [])
        a.adicionar("F", 61)
        self.assertEqual(a.prontos(81), ["Mensagem de F no WhatsApp."])
        self.assertEqual(a.descartados, 2)

    def test_limite_janela_deslizante(self):
        a = notificacoes.Agrupador(juntar_s=20, max_por_minuto=1)
        a.adicionar("A", 0)
        self.assertEqual(len(a.prontos(20)), 1)
        a.adicionar("B", 30)
        self.assertEqual(a.prontos(50), [])  # 50 - 20 < 60
        self.assertEqual(a.descartados, 1)

    def test_nova_conversa_apos_entrega(self):
        a = notificacoes.Agrupador(juntar_s=20, max_por_minuto=3, silencio_s=0)
        a.adicionar("João", 0)
        self.assertEqual(a.prontos(20), ["Mensagem de João no WhatsApp."])
        a.adicionar("João", 25)
        self.assertEqual(a.prontos(44), [])
        self.assertEqual(a.prontos(45), ["Mensagem de João no WhatsApp."])

    def test_grupo_movimentado_fala_uma_vez(self):
        a = notificacoes.Agrupador(juntar_s=20, max_por_minuto=3, silencio_s=300)
        falas = []
        for t in range(0, 181, 5):
            a.adicionar("Grupo", t)
            falas += a.prontos(t)
        self.assertEqual(falas, ["5 mensagens de Grupo no WhatsApp."])  # t=0..20 juntas

    def test_silencio_libera_acumulado_e_reinicia(self):
        a = notificacoes.Agrupador(juntar_s=20, max_por_minuto=3, silencio_s=300)
        a.adicionar("Grupo", 0)
        self.assertEqual(len(a.prontos(20)), 1)
        for t in (25, 100, 200):
            a.adicionar("Grupo", t)
            self.assertEqual(a.prontos(t + 1), [])
        self.assertEqual(a.prontos(319), [])
        self.assertEqual(a.prontos(320), ["3 mensagens de Grupo no WhatsApp."])
        a.adicionar("Grupo", 330)  # silêncio reiniciou em 320
        self.assertEqual(a.prontos(619), [])
        self.assertEqual(a.prontos(620), ["Mensagem de Grupo no WhatsApp."])

    def test_silencio_nao_afeta_outro_nome(self):
        a = notificacoes.Agrupador(juntar_s=20, max_por_minuto=3, silencio_s=300)
        a.adicionar("Grupo", 0)
        a.prontos(20)
        a.adicionar("Grupo", 30)
        a.adicionar("Ana", 40)
        self.assertEqual(a.prontos(60), ["Mensagem de Ana no WhatsApp."])

    def test_silencio_expirado_sem_pendentes_esquece_o_nome(self):
        a = notificacoes.Agrupador(juntar_s=20, max_por_minuto=3, silencio_s=300)
        a.adicionar("João", 0)
        a.prontos(20)
        self.assertIn("João", a._ultimo)
        a.prontos(320)
        self.assertEqual(a._ultimo, {})
        a.adicionar("João", 400)  # volta ao comportamento normal
        self.assertEqual(a.prontos(420), ["Mensagem de João no WhatsApp."])

    def test_limite_exato_de_60s(self):
        a = notificacoes.Agrupador(juntar_s=20, max_por_minuto=1, silencio_s=0)
        a.adicionar("A", 0)
        self.assertEqual(len(a.prontos(20)), 1)
        a.adicionar("B", 59)
        self.assertEqual(a.prontos(79), [])  # 79 - 20 < 60: descartado
        self.assertEqual(a.descartados, 1)
        a.adicionar("C", 60)
        self.assertEqual(a.prontos(80), ["Mensagem de C no WhatsApp."])  # 80 - 20 >= 60 libera

    def test_frase(self):
        self.assertEqual(notificacoes.frase("João", 1), "Mensagem de João no WhatsApp.")
        self.assertEqual(notificacoes.frase("João", 4), "4 mensagens de João no WhatsApp.")


class FimDeLinhas:
    """stdout falso: entrega as linhas e depois bloqueia até `terminate()` (como o busctl vivo)."""

    def __init__(self, linhas, bloquear):
        self._linhas = list(linhas)
        self._bloquear = bloquear
        self.fim = threading.Event()
        self.fechado = False

    def __iter__(self):
        yield from self._linhas
        if self._bloquear:
            self.fim.wait(5)

    def close(self):
        self.fechado = True


class ProcFalso:
    def __init__(self, linhas=(), bloquear=True):
        self.stdout = FimDeLinhas(linhas, bloquear)
        self.terminado = 0
        self.mortos = 0

    def poll(self):
        return None

    def terminate(self):
        self.terminado += 1
        self.stdout.fim.set()

    def kill(self):
        self.mortos += 1
        self.stdout.fim.set()

    def wait(self, timeout=None):
        return 0


class Fabrica:
    """`abrir` falso: devolve os processos da lista; depois, processos vivos sem linhas."""

    def __init__(self, procs=(), erro=None):
        self.procs = list(procs)
        self.erro = erro
        self.chamadas = []
        self.todos = []
        self.evento = threading.Event()
        self.minimo = 2

    def __call__(self, argv, **kw):
        self.chamadas.append((argv, kw))
        if len(self.chamadas) >= self.minimo:
            self.evento.set()
        if self.erro:
            raise self.erro
        p = self.procs.pop(0) if self.procs else ProcFalso()
        self.todos.append(p)
        return p


class Relogio:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def esperar(cond, limite=3.0):
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


CFG = {"notificacoes": {"juntar_s": 20, "max_por_minuto": 3}}
L_JOAO = linha(GS, "d|0|com.whatsapp|1|x", "WhatsApp", "João: segredo do texto")


class TestMonitor(unittest.TestCase):
    def setUp(self):
        self.monitores = []
        self._redir = contextlib.redirect_stdout(io.StringIO())
        self._redir.__enter__()

    def tearDown(self):
        self.addCleanup(self._redir.__exit__, None, None, None)
        for m in self.monitores:
            m.parar()
        for m in self.monitores:
            for t in m._threads:
                self.assertFalse(t.is_alive())

    def criar(self, abrir, entregar=None, relogio=None, espera=(0,), cfg=CFG):
        m = notificacoes.Monitor(cfg, entregar or (lambda t, p: None), abrir=abrir,
                                 relogio=relogio or time.monotonic, espera_reinicio=espera)
        m.INTERVALO = 0.02
        self.monitores.append(m)
        return m

    def test_argv_fixo(self):
        fab = Fabrica()
        fab.minimo = 1
        self.criar(fab).iniciar()
        self.assertTrue(fab.evento.wait(3))
        argv, kw = fab.chamadas[0]
        self.assertEqual(argv, notificacoes.ARGV)
        self.assertEqual(argv[:4], ["busctl", "--user", "monitor", "--json=short"])
        self.assertEqual(argv[-1], notificacoes.MATCH)
        self.assertEqual(kw["stdin"], subprocess.DEVNULL)
        self.assertEqual(kw["stdout"], subprocess.PIPE)
        self.assertEqual(kw["stderr"], subprocess.DEVNULL)
        self.assertIs(kw["text"], True)
        self.assertEqual(kw["errors"], "replace")
        self.assertNotIn("shell", kw)

    def test_entrega_agrupada(self):
        rel = Relogio()
        chamadas = []
        feito = threading.Event()

        def entregar(texto, prio):
            chamadas.append((texto, prio))
            feito.set()

        fab = Fabrica([ProcFalso([L_JOAO, L_JOAO])])
        m = self.criar(fab, entregar, rel)
        m.iniciar()
        self.assertTrue(esperar(lambda: m._agrupador._conversas.get("João", [0, 0])[1] == 2))
        self.assertEqual(chamadas, [])
        rel.t = 100.0
        self.assertTrue(feito.wait(3))
        time.sleep(0.1)
        self.assertEqual(chamadas, [("2 mensagens de João no WhatsApp.", "normal")])

    def test_reinicia_quando_busctl_cai(self):
        fab = Fabrica([ProcFalso(bloquear=False)])
        self.criar(fab).iniciar()
        self.assertTrue(fab.evento.wait(3))
        self.assertGreaterEqual(len(fab.chamadas), 2)
        self.assertEqual(fab.todos[0].stdout.fechado, True)

    def test_entrega_sobrevive_ao_reinicio(self):
        rel = Relogio()
        chamadas = []
        fab = Fabrica([ProcFalso(bloquear=False), ProcFalso([L_JOAO])])
        m = self.criar(fab, lambda t, p: chamadas.append((t, p)), rel, espera=(0,))
        m.iniciar()
        self.assertTrue(esperar(lambda: m._agrupador._conversas.get("João", [0, 0])[1] == 1))
        self.assertGreaterEqual(len(fab.chamadas), 2)
        rel.t = 100.0
        self.assertTrue(esperar(lambda: chamadas))
        self.assertEqual(chamadas, [("Mensagem de João no WhatsApp.", "normal")])

    def test_linha_que_quebra_extrair_e_ignorada(self):
        original = notificacoes.extrair

        def quebrado(texto, pacotes, apps):
            if texto == "ruim":
                raise ValueError("falha")
            return original(texto, pacotes, apps)

        notificacoes.extrair = quebrado
        self.addCleanup(setattr, notificacoes, "extrair", original)
        fab = Fabrica([ProcFalso(["ruim", L_JOAO])])
        m = self.criar(fab, relogio=Relogio())
        m.iniciar()
        self.assertTrue(esperar(lambda: m._agrupador._conversas.get("João", [0, 0])[1] == 1))
        self.assertEqual(len(fab.chamadas), 1)

    def test_busctl_ausente(self):
        fab = Fabrica(erro=FileNotFoundError("busctl"))
        m = self.criar(fab)
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            m.iniciar()
            self.assertTrue(esperar(lambda: not any(t.is_alive() for t in m._threads)))
        linhas = saida.getvalue().splitlines()
        self.assertEqual(len(linhas), 1)
        self.assertIn("busctl ausente", linhas[0])
        self.assertEqual(len(fab.chamadas), 1)

    def test_log_sem_nome(self):
        feito = threading.Event()
        rel = Relogio()
        fab = Fabrica([ProcFalso([L_JOAO, "lixo {", L_JOAO])])
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            m = self.criar(fab, lambda t, p: feito.set(), rel)
            m.iniciar()
            self.assertTrue(esperar(lambda: m._agrupador._conversas.get("João", [0, 0])[1] == 2))
            rel.t = 100.0
            self.assertTrue(feito.wait(3))
            m.parar()
        texto = saida.getvalue()
        self.assertIn("aviso whatsapp", texto)
        self.assertNotIn("João", texto)
        self.assertNotIn("segredo", texto)

    def test_log_nao_vaza_excecao_na_entrega(self):
        rel = Relogio()
        tentou = threading.Event()

        def entregar(texto, prio):
            tentou.set()
            raise ValueError("João segredo")

        fab = Fabrica([ProcFalso([L_JOAO])])
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            m = self.criar(fab, entregar, rel)
            m.iniciar()
            self.assertTrue(esperar(lambda: "João" in m._agrupador._conversas))
            rel.t = 100.0
            self.assertTrue(tentou.wait(3))
            time.sleep(0.1)
            self.assertTrue(m._threads[1].is_alive())
            m.parar()
        texto = saida.getvalue()
        self.assertIn("ValueError", texto)
        self.assertNotIn("João", texto)
        self.assertNotIn("segredo", texto)

    def test_parar_encerra_processo(self):
        fab = Fabrica([ProcFalso()])
        fab.minimo = 1
        m = self.criar(fab)
        m.iniciar()
        self.assertTrue(fab.evento.wait(3))
        t0 = time.monotonic()
        m.parar()
        self.assertLess(time.monotonic() - t0, 2)
        self.assertFalse(any(t.is_alive() for t in m._threads))
        self.assertGreaterEqual(fab.todos[0].terminado, 1)
        self.assertTrue(fab.todos[0].stdout.fechado)
        m.parar()  # idempotente

    def test_parar_interrompe_backoff(self):
        fab = Fabrica(erro=OSError("x"))
        fab.minimo = 1
        with contextlib.redirect_stdout(io.StringIO()):
            m = self.criar(fab, espera=(60,))
            m.iniciar()
            self.assertTrue(fab.evento.wait(3))
            t0 = time.monotonic()
            m.parar()
        self.assertLess(time.monotonic() - t0, 2)
        self.assertFalse(any(t.is_alive() for t in m._threads))

    def test_log_de_queda_nao_inunda(self):
        fab = Fabrica(erro=OSError("x"))
        fab.minimo = 25
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            m = self.criar(fab)
            m.iniciar()
            self.assertTrue(fab.evento.wait(3))
            m.parar()
        n = len(fab.chamadas)
        logs = [l for l in saida.getvalue().splitlines() if "busctl caiu" in l]
        self.assertGreaterEqual(len(logs), 3)
        self.assertLessEqual(len(logs), 3 + n // 10)
        self.assertIn("OSError", logs[0])

    def test_encerrar_mata_se_nao_termina(self):
        class Teimoso(ProcFalso):
            def wait(self, timeout=None):
                if timeout is not None and not self.mortos:
                    raise subprocess.TimeoutExpired("busctl", timeout)
                return 0

        p = Teimoso()
        notificacoes._encerrar(p)
        notificacoes._encerrar(p)
        self.assertEqual(p.mortos, 1)
        self.assertTrue(p.stdout.fechado)


class TestMonitorConfig(unittest.TestCase):
    def novo(self, cfg):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            m = notificacoes.Monitor({"notificacoes": cfg}, lambda t, p: None)
        return m, buf.getvalue()

    def test_valores_validos(self):
        m, out = self.novo({"juntar_s": 5, "max_por_minuto": 2, "silencio_s": 0})
        self.assertEqual((m._agrupador.juntar_s, m._agrupador.max_por_minuto,
                          m._agrupador.silencio_s), (5, 2, 0))
        self.assertEqual(out, "")

    def test_invalidos_usam_padrao_e_avisam_uma_vez(self):
        casos = ({"juntar_s": -1}, {"juntar_s": "x"}, {"juntar_s": True}, {"max_por_minuto": 0},
                 {"max_por_minuto": 1.5}, {"max_por_minuto": "3"}, {"silencio_s": -5},
                 {"silencio_s": None})
        for cfg in casos:
            with self.subTest(cfg=cfg):
                m, out = self.novo(cfg)
                chave = next(iter(cfg))
                self.assertEqual((m._agrupador.juntar_s, m._agrupador.max_por_minuto,
                                  m._agrupador.silencio_s), (20, 3, 300))
                self.assertEqual(out, f"  ⚠ notificações: valor inválido em {chave}, usando o padrão\n")

    def test_pacotes_e_apps(self):
        m, _ = self.novo({"pacotes": "com.whatsapp", "apps": "WhatsApp"})
        self.assertEqual((m._pacotes, m._apps), (("com.whatsapp",), ("WhatsApp",)))
        m, _ = self.novo({"pacotes": 5, "apps": {"a": 1}})
        self.assertEqual(m._pacotes, ("com.whatsapp", "com.whatsapp.w4b"))
        self.assertEqual(m._apps, ("WhatsApp", "WhatsApp Business"))


class TestConfigPadrao(unittest.TestCase):
    def test_config_padrao_notificacoes(self):
        with open(PASTA / "config.toml", "rb") as f:
            c = tomllib.load(f)["notificacoes"]
        self.assertIsInstance(c["ativo"], bool)  # ligado ou não é escolha do config local
        self.assertEqual(c["pacotes"], ["com.whatsapp", "com.whatsapp.w4b"])
        self.assertEqual(c["apps"], ["WhatsApp", "WhatsApp Business"])
        self.assertEqual(c["juntar_s"], 20)
        self.assertEqual(c["max_por_minuto"], 3)
        self.assertEqual(c["silencio_s"], 300)


if __name__ == "__main__":
    unittest.main()
