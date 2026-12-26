"""C6: "tem confirmação pendente?" (registro dos pedidos que caíram na tela, frase falada,
gatilho acoes.pergunta_status e pedido ativo pelo caminho de atender_permissao).

Sem microfone real: MicrofoneFalso, transcrever e voz falsos; ServidorAvisos real na porta 0.

Rodar: JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest tests.test_pendentes -v
"""

import contextlib
import io
import sys
import threading
import unittest
import warnings
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps.acoes import acoes  # noqa: E402
from jarvis_claps import cli as claps  # noqa: E402
from jarvis_claps.integracoes import mcp_voz  # noqa: E402
from jarvis_claps.integracoes import permissoes  # noqa: E402
from microfone_falso import MicrofoneFalso, trocar  # noqa: E402
from test_permissao_fluxo import (  # noqa: E402
    FALA_MARCADA, MARCADOR, _Cliente, _cfg_rapido, _pcfg, _stt, _VozFalsa)


class _Relogio:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def _servidor(relogio=None, **pcfg_kw) -> mcp_voz.ServidorAvisos:
    srv = mcp_voz.ServidorAvisos(None, porta=0, permissoes_cfg=_pcfg(**pcfg_kw),
                                 timeout_permissao=0.05, relogio=relogio or _Relogio())
    srv.registrar_consumidor(True)
    return srv


class TestRegistroTela(unittest.TestCase):
    def setUp(self):
        self.saida = io.StringIO()
        self._redir = contextlib.redirect_stdout(self.saida)
        self._redir.__enter__()
        self.addCleanup(self._redir.__exit__, None, None, None)
        self.relogio = _Relogio()
        self.srv = _servidor(self.relogio)
        self.addCleanup(self.srv.parar)

    def _timeout(self, origem="claude", ferramenta="Bash"):
        r = self.srv.solicitar(origem, ferramenta, {"command": f"git status {MARCADOR}"}, "/x")
        self.assertEqual(r["decisao"], "ask")

    def test_timeout_registra_sem_texto_do_comando(self):
        self._timeout()
        regs = self.srv.pendentes_tela()
        self.assertEqual(regs, [{"origem": "claude", "categoria": "comando", "criado": 1000.0}])
        self.assertNotIn(MARCADOR, repr(regs))
        self.assertNotIn(MARCADOR, repr(vars(self.srv)))
        self.assertNotIn(MARCADOR, self.saida.getvalue())

    def test_ask_por_voz_registra_e_allow_deny_nao(self):
        for dec in ("allow", "deny", "ask"):
            srv = mcp_voz.ServidorAvisos(None, porta=0, permissoes_cfg=_pcfg(),
                                         timeout_permissao=10, relogio=self.relogio)
            self.addCleanup(srv.parar)
            srv.registrar_consumidor(True)
            cli = _Cliente(srv)
            self.assertTrue(srv.tem_pedido.wait(3))
            srv.responder(srv.pedido_pendente().id, dec)
            cli.decisao()
            self.assertEqual(len(srv.pendentes_tela()), 1 if dec == "ask" else 0, dec)

    def test_ocupado_registra(self):
        srv = mcp_voz.ServidorAvisos(None, porta=0, permissoes_cfg=_pcfg(),
                                     timeout_permissao=10, relogio=self.relogio)
        self.addCleanup(srv.parar)
        srv.registrar_consumidor(True)
        cli = _Cliente(srv)
        self.assertTrue(srv.tem_pedido.wait(3))
        r = srv.solicitar("antigravity", "run_command", {"CommandLine": "ls"}, None)
        self.assertEqual(r["motivo"], "ocupado")
        self.assertEqual(srv.pendentes_tela(),
                         [{"origem": "antigravity", "categoria": "comando", "criado": 1000.0}])
        srv.responder(srv.pedido_pendente().id, "deny")
        cli.decisao()

    def test_sem_consumidor_e_desativado_nao_registram(self):
        self.srv.registrar_consumidor(False)
        self.srv.solicitar("claude", "Bash", {"command": "ls"}, None)
        desligado = mcp_voz.ServidorAvisos(None, porta=0, permissoes_cfg=_pcfg(ativo=False))
        self.addCleanup(desligado.parar)
        desligado.solicitar("claude", "Bash", {"command": "ls"}, None)
        self.assertEqual(self.srv.pendentes_tela(), [])
        self.assertEqual(desligado.pendentes_tela(), [])

    def test_origem_desconhecida_vira_outro(self):
        self._timeout(origem=f"agente {MARCADOR}")
        self.assertEqual(self.srv.pendentes_tela()[0]["origem"], "outro")

    def test_ttl_padrao_600_e_expira(self):
        self._timeout()
        self.relogio.t += 599
        self.assertEqual(len(self.srv.pendentes_tela()), 1)
        self.relogio.t += 2
        self.assertEqual(self.srv.pendentes_tela(), [])

    def test_ttl_configuravel(self):
        srv = _servidor(self.relogio, pendentes_ttl_s=60)
        self.addCleanup(srv.parar)
        srv.solicitar("claude", "Bash", {"command": "ls"}, None)
        self.relogio.t += 61
        self.assertEqual(srv.pendentes_tela(), [])

    def test_limite_de_10_guarda_os_mais_recentes(self):
        for i in range(13):
            self.relogio.t = 1000.0 + i
            self._timeout()
        regs = self.srv.pendentes_tela()
        self.assertEqual(len(regs), 10)
        self.assertEqual([r["criado"] for r in regs], [1000.0 + i for i in range(3, 13)])

    def test_registro_devolvido_e_copia(self):
        self._timeout()
        self.srv.pendentes_tela()[0]["origem"] = "x"
        self.assertEqual(self.srv.pendentes_tela()[0]["origem"], "claude")


class TestConfig(unittest.TestCase):
    def test_pendentes_ttl_s(self):
        ler = permissoes.ler_config
        self.assertEqual(ler({})["pendentes_ttl_s"], 600)
        self.assertEqual(ler({"permissoes": {"pendentes_ttl_s": 120}})["pendentes_ttl_s"], 120)
        for ruim in (59, 3601, "300", True, float("nan")):
            self.assertEqual(ler({"permissoes": {"pendentes_ttl_s": ruim}})["pendentes_ttl_s"],
                             600, ruim)


def _reg(origem, criado, categoria="comando"):
    return {"origem": origem, "categoria": categoria, "criado": criado}


class TestFrasePendentes(unittest.TestCase):
    frase = staticmethod(permissoes.frase_pendentes)

    def test_nenhum(self):
        self.assertEqual(self.frase([], 0), "Nenhuma confirmação pendente, senhor.")

    def test_um(self):
        self.assertEqual(self.frase([_reg("claude", 100)], 100 + 130),
                         "Tem um pedido do Claude Code na tela, há dois minutos; "
                         "responda por lá, senhor.")

    def test_varios_do_plano(self):
        regs = [_reg("antigravity", 10), _reg("claude", 50), _reg("antigravity", 100)]
        self.assertEqual(self.frase(regs, 100 + 125),
                         "Tem um pedido do Claude Code e dois do Antigravity na tela, "
                         "o mais recente há dois minutos; responda por lá, senhor.")

    def test_plural_no_primeiro_grupo_e_outro_agente(self):
        regs = [_reg("claude", 1), _reg("claude", 2), _reg("outro", 3)]
        self.assertEqual(self.frase(regs, 3 + 61),
                         "Tem dois pedidos do Claude Code e um de outro agente na tela, "
                         "o mais recente há um minuto; responda por lá, senhor.")

    def test_menos_de_um_minuto_e_minutos_altos(self):
        self.assertIn("há menos de um minuto", self.frase([_reg("claude", 0)], 59))
        self.assertIn("há 15 minutos", self.frase([_reg("claude", 0)], 15 * 60 + 5))

    def test_tres_grupos(self):
        regs = [_reg("claude", 1), _reg("antigravity", 2), _reg("outro", 3)]
        self.assertTrue(self.frase(regs, 3).startswith(
            "Tem um pedido do Claude Code, um do Antigravity e um de outro agente na tela"))


class TestPerguntaStatus(unittest.TestCase):
    POSITIVAS_PENDENTES = [
        "Tem confirmação pendente?", "tem alguma confirmação pendente", "Jarvis, tem confirmação pendente?",
        "Algum pedido pendente?", "Tem algum pedido pendente, Jarvis?",
        "O que está esperando aprovação?", "o que tá esperando confirmação",
        "Tem alguma permissão pendente?", "Quais pedidos estão pendentes?",
        "Tem pedido na tela?", "Confirmações pendentes", "Tem alguma coisa esperando aprovação?",
        "Tem algum pedido esperando aprovação?",
    ]
    POSITIVAS_USO = [
        "Quanto do limite eu usei?", "quanto do meu limite eu já usei", "Uso do Claude",
        "qual o uso do Claude", "Quanto de token?", "quanto de token eu gastei",
        "Quando renova o limite?",
    ]
    NEGATIVAS = [
        "", "tem lembrete pendente", "quais lembretes estão pendentes", "tem alguma tarefa pendente",
        "o que tem na agenda hoje", "quanto é 2 mais 2", "abre o Chrome", "aprova",
        "pode aprovar", "não", "que horas são", "tem confirmação", "pedido de pizza pendente",
        "o que está esperando", "quanto custa o Claude", "qual o limite de velocidade",
        "Não tem confirmação pendente nenhuma, pode aprovar",
    ]

    def test_positivas_pendentes(self):
        for f in self.POSITIVAS_PENDENTES:
            self.assertEqual(acoes.pergunta_status(f), "pendentes", f)

    def test_positivas_uso(self):
        for f in self.POSITIVAS_USO:
            self.assertEqual(acoes.pergunta_status(f), "uso", f)

    def test_negativas(self):
        for f in self.NEGATIVAS:
            self.assertIsNone(acoes.pergunta_status(f), f)

    def test_tipos_ruins(self):
        for v in (None, 3, b"tem confirmacao pendente"):
            self.assertIsNone(acoes.pergunta_status(v))

    def test_frases_do_eval_do_roteador_nao_casam(self):
        sys.path.insert(0, str(PASTA / "evals"))
        import eval_roteador  # só leitura dos casos
        for _grupo, entrada, _esp in eval_roteador.CASOS:
            texto = entrada.get("text", "") if isinstance(entrada, dict) else entrada
            self.assertIsNone(acoes.pergunta_status(texto), texto)


class TestSessaoPendentes(unittest.TestCase):
    """A pergunta como 1º turno (pedido_inicial do despertar; palmas + pergunta dá no mesmo
    processar_texto)."""

    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)

    def _rodar(self, pergunta, falas_stt, *, cliente=False, avisos=True, relogio=None,
               pre=None):
        cfg = _cfg_rapido()
        cfg["interrupcao"] = {"ativo": False}
        pcfg = _pcfg()
        srv = (mcp_voz.ServidorAvisos(None, porta=0, permissoes_cfg=pcfg, timeout_permissao=15,
                                      relogio=relogio or _Relogio())
               if avisos else None)
        cli = None
        if srv is not None:
            srv.registrar_consumidor(True)
            if pre is not None:
                pre(srv)
            if cliente:
                cli = _Cliente(srv)
                self.assertTrue(srv.tem_pedido.wait(3))
        restantes = list(falas_stt)
        chamadas = []
        atender_real = claps.atender_permissao

        def atender(*a, **kw):
            chamadas.append(1)
            return atender_real(*a, **kw)

        voz = _VozFalsa()
        saida = io.StringIO()
        try:
            with contextlib.ExitStack() as pilha:
                for cm in (trocar("Microfone", lambda c: MicrofoneFalso(c, silencio_s=0.4,
                                                                        fala_s=0.5, ritmo=0.2)),
                           trocar("tocar_bipe", lambda c: None),
                           trocar("transcrever", lambda c, w: restantes.pop(0) if restantes
                                  else _stt("tchau", -0.1)),
                           trocar("conversar", lambda *a, **k: "Resposta do modelo."),
                           trocar("fone_conectado", lambda: False),
                           trocar("atender_permissao", atender),
                           contextlib.redirect_stdout(saida)):
                    pilha.enter_context(cm)
                claps.executar_sessao(cfg, voz=voz, tela=None, avisos=srv,
                                      pcfg=pcfg if srv is not None else None,
                                      pedido_inicial=pergunta)
        finally:
            if srv is not None:
                srv.parar()
        return saida.getvalue(), voz.falas, chamadas, cli.decisao() if cli else None

    def test_pedido_ativo_repete_e_aprova_pelo_mesmo_caminho(self):
        log, falas, chamadas, dec = self._rodar(
            "Jarvis, tem confirmação pendente?", [_stt(FALA_MARCADA, -0.3)], cliente=True)
        self.assertEqual(dec, "allow")
        self.assertEqual(len(chamadas), 1)
        self.assertEqual(len([f for f in falas if MARCADOR in f]), 1)
        self.assertIn("Aprovado, senhor.", falas)
        self.assertIn("turno: pendentes", log)
        self.assertNotIn(MARCADOR, log)
        self.assertNotIn(FALA_MARCADA, log)

    def test_pedido_ativo_com_sim_sozinho_e_ask(self):
        _, falas, _, dec = self._rodar("tem confirmação pendente", [_stt("sim", -0.1)],
                                       cliente=True)
        self.assertEqual(dec, "ask")
        self.assertIn("Deixei para confirmar na tela, senhor.", falas)

    def test_sem_pedido_ativo_fala_os_da_tela(self):
        relogio = _Relogio()

        def pre(srv):  # dois pedidos já caíram na tela (timeout curto)
            srv.timeout_permissao = 0.05
            srv.solicitar("claude", "Bash", {"command": f"ls {MARCADOR}"}, None)
            srv.solicitar("antigravity", "run_command", {"CommandLine": "ls"}, None)
            srv.timeout_permissao = 15
            relogio.t += 130

        log, falas, chamadas, _ = self._rodar("tem algum pedido pendente?", [],
                                              relogio=relogio, pre=pre)
        self.assertEqual(chamadas, [])
        self.assertIn("Tem um pedido do Claude Code e um do Antigravity na tela, o mais "
                      "recente há dois minutos; responda por lá, senhor.", falas)
        self.assertNotIn(MARCADOR, log)

    def test_nenhum_pendente(self):
        _, falas, chamadas, _ = self._rodar("tem confirmação pendente", [])
        self.assertEqual(chamadas, [])
        self.assertIn("Nenhuma confirmação pendente, senhor.", falas)

    def test_sem_servidor_avisa_desligado(self):
        _, falas, _, _ = self._rodar("tem confirmação pendente", [], avisos=False)
        self.assertIn(claps.PENDENTES_DESLIGADO, falas)

    def test_pergunta_de_uso_nao_e_pendentes(self):  # o turno "uso" (C7) está em test_uso_claude
        log, _, chamadas, _ = self._rodar("quanto do limite eu usei", [])
        self.assertNotIn("turno: pendentes", log)
        self.assertIn("turno: uso", log)
        self.assertEqual(chamadas, [])


if __name__ == "__main__":
    unittest.main()
