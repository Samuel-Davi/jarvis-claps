"""Comandos e encerramento (sessao.py), sem áudio.

Rodar: .venv/bin/python -I -m unittest discover -s tests -v
"""

import contextlib
import io
import os
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps import cli as claps  # noqa: E402
from jarvis_claps.llm import ferramentas  # noqa: E402
from jarvis_claps.sessao import skills  # noqa: E402
from jarvis_claps.sessao.regras import achar_comando, afirma_acao, carregar_comandos, eh_encerramento, tokens  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))


class TestTokens(unittest.TestCase):
    def test_mesma_forma_para_config_e_fala(self):
        self.assertEqual(tokens("Abra o projeto de Jarvis!"), tokens("abrir o projeto do jarvis"))

    def test_para_pare_parar_nao_somem(self):
        for p in ("para", "pare", "parar"):
            self.assertIn(p, tokens(f"pode {p}"))


class TestComandos(unittest.TestCase):
    cmds = carregar_comandos(CFG)

    def nome(self, texto):
        c = achar_comando(self.cmds, texto)
        return c.nome if c else None

    def test_frase_exata_e_variacoes(self):
        self.assertEqual(self.nome("Abre o Chrome."), "chrome")
        self.assertEqual(self.nome("abra o chrome"), "chrome")
        self.assertEqual(self.nome("abre a calculadora"), "calculadora")

    def test_extras_da_lista_nas_pontas(self):
        self.assertEqual(self.nome("Jarvis, abre o chrome, por favor"), "chrome")
        self.assertEqual(self.nome("Pode abrir a calculadora também"), "calculadora")
        self.assertEqual(self.nome("Abre a calculadora pra mim"), "calculadora")
        self.assertEqual(self.nome("jarvis agora abre o terminal jarvis"), "terminal")

    def test_jarvis_dentro_da_frase_do_comando(self):
        # A frase do config termina em "jarvis": comparada inteira, sem tirar vocativos.
        self.assertEqual(self.nome("abrir o projeto do jarvis"), "projeto")
        self.assertEqual(self.nome("Jarvis, abra o projeto de Jarvis pra mim"), "projeto")
        self.assertIsNone(self.nome("abrir o projeto do"))

    def test_palavras_fora_da_lista_nao_disparam(self):
        self.assertIsNone(self.nome("eu queria abrir o chrome"))
        self.assertIsNone(self.nome("abre o chrome e o terminal"))
        self.assertIsNone(self.nome("como eu abro o chrome"))

    def test_negacao(self):
        self.assertIsNone(self.nome("não abre o chrome"))
        self.assertIsNone(self.nome("jarvis nunca abra o terminal"))

    def test_til_expandido_so_no_cmd(self):
        cfg = {"comandos": {"p": {"frases": ["abrir pasta ~"], "cmd": ["code", "~/x", "a~b"]}}}
        cmd = achar_comando(carregar_comandos(cfg), "abrir pasta ~")
        self.assertEqual(cmd.argv, ("code", os.path.expanduser("~/x"), "a~b"))
        projeto = carregar_comandos(CFG)[tokens("abrir o projeto do jarvis")]
        self.assertTrue(os.path.isabs(projeto.argv[1]))  # config usa "~/...", expandido

    def test_frase_so_com_extras_e_recusada(self):
        with self.assertRaises(ValueError):
            carregar_comandos({"comandos": {"x": {"frases": ["jarvis por favor"], "cmd": ["true"]}}})


class TestComandosLocais(unittest.TestCase):
    BASE = (
        '[servidor]\nporta = 8000\n\n'
        '[comandos.terminal]\n'
        'frases = ["abrir o terminal"]\n'
        'cmd = ["ptyxis"]\n'
        'resposta = "Abrindo o terminal, senhor."\n'
    )

    def _carregar(self, texto_local: str | None) -> tuple[dict, str]:
        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            cfg_path = pasta / "config.toml"
            cfg_path.write_text(self.BASE, encoding="utf-8")
            if texto_local is not None:
                (pasta / "comandos.local.toml").write_text(texto_local, encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cfg = claps.carregar_config(cfg_path)
            return cfg, buf.getvalue()

    def test_mescla_local_em_comandos_ferramentas_e_skills(self):
        cfg, saida = self._carregar(
            '[comandos.obsidian]\n'
            'frases = ["abrir o obsidian"]\n'
            'cmd = ["true", "~/Notas"]\n'
            'resposta = "Abrindo o Obsidian, senhor."\n'
        )
        self.assertEqual(saida, "")
        cmds = carregar_comandos(cfg)
        self.assertEqual(achar_comando(cmds, "abre o obsidian").nome, "obsidian")
        self.assertEqual(achar_comando(cmds, "abre o terminal").nome, "terminal")
        tools = {t["function"]["name"]: t["function"] for t in ferramentas.definicoes(cfg)}
        self.assertIn("obsidian", tools["abrir_programa"]["parameters"]["properties"]["programa"]["enum"])
        apps = next(sk for sk in skills.catalogo(cfg) if sk.nome == "apps")
        self.assertIn("obsidian", apps.termos)

    def test_sobrescrita_prefere_local_e_loga_so_nome(self):
        cfg, saida = self._carregar(
            '[comandos.terminal]\n'
            'frases = ["abrir o terminal secreto"]\n'
            'cmd = ["true", "--secreto"]\n'
            'resposta = "Abrindo terminal local, senhor."\n'
        )
        self.assertIn("terminal", saida)
        self.assertNotIn("secreto", saida)
        cmds = carregar_comandos(cfg)
        self.assertEqual(achar_comando(cmds, "abrir o terminal secreto").argv, ("true", "--secreto"))
        self.assertIsNone(achar_comando(cmds, "abrir o terminal"))

    def test_chave_fora_de_comandos_da_erro_claro(self):
        with self.assertRaisesRegex(ValueError, "comandos"):
            self._carregar('[servidor]\nporta = 9999\n')

    def test_toml_malformado_identifica_arquivo(self):
        with self.assertRaisesRegex(ValueError, "comandos\\.local\\.toml"):
            self._carregar('[comandos.x\nfrases = ["a"]\n')
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text("[servidor\nporta = 8000\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "config\\.toml"):
                claps.carregar_config(cfg_path)

    def test_frase_duplicada_entre_arquivos_continua_dando_erro(self):
        cfg, _ = self._carregar(
            '[comandos.outro]\n'
            'frases = ["abrir o terminal"]\n'
            'cmd = ["true"]\n'
        )
        with self.assertRaisesRegex(ValueError, "dois comandos"):
            carregar_comandos(cfg)


class TestAfirmaAcao(unittest.TestCase):
    """F3: resposta do LLM SEM tool_calls que afirma ter feito uma ação é mentira."""

    def test_afirmacoes_de_acao(self):
        for t in ("Modo não perturbe ativado, senhor.", "Música pausada, senhor.",
                  "Abrindo o player de música, senhor.", "Fechando o player de música, senhor.",
                  "Tela bloqueada.", "Lembrete criado para amanhã, senhor.",
                  "Desligando o computador, senhor.", "Fone desconectado.",
                  "Vou te lembrar às 8h, senhor.", "Anotei, senhor.", "Agendei para as 9h.",
                  "Pesquisando no Google, senhor.", "Comando ativado.", "Tocando agora, senhor.",
                  "Feito, senhor.", "Pronto, senhor.", "Feito.", "Pronto!"):
            with self.subTest(t=t):
                self.assertTrue(afirma_acao(t))

    def test_mentiras_da_revisao(self):
        for t in ("Pronto, senhor, desativei o não perturbe.", "Certo, senhor, o volume foi aumentado.",
                  "Coloquei um lembrete para amanhã.", "Vou abrir o Chrome, senhor.",
                  "Já fechei o player.", "Senhor, desliguei o bluetooth.", "Música retomada.",
                  "Pesquisa feita.", "Deixei o volume em 50%.", "Feito, senhor. Mais algo?",
                  "Tudo pronto, senhor.", "Volume aumentado e música pausada.",
                  "Tocando Coldplay agora, senhor.", "Liguei o Wi-Fi.", "Abaixei o volume.",
                  "O volume foi diminuído.", "Certo, abrindo o Chrome.", "Silenciei, senhor.",
                  "Reiniciei o computador.", "Vou pausar a música."):
            with self.subTest(t=t):
                self.assertTrue(afirma_acao(t))

    def test_falsos_positivos_da_revisao(self):
        for t in ("O Bluetooth precisa estar ligado.", "Deixe o Wi-Fi ligado.",
                  "Pode deixar ligado.", "Você tem cálculo amanhã, agendado às 10h.",
                  "Abrindo parênteses, isso é curioso.",
                  "Pesquisando rapidamente: Paris é a capital da França.",
                  "A conta foi bloqueada pelo banco.", "Neymar foi ligado ao PSG.",
                  "A música não foi pausada.", "Vou ver, senhor.", "O Wi-Fi não foi ativado."):
            with self.subTest(t=t):
                self.assertFalse(afirma_acao(t))

    def test_limites_conhecidos(self):
        # Escapa de propósito: "está" explicativo (conservador com conversa).
        self.assertFalse(afirma_acao("O modo não perturbe está ativado, senhor."))
        # Falso positivo aceito: "Fechando o ano" no começo da frase parece ação.
        self.assertTrue(afirma_acao("Fechando o ano, o PIB cresceu."))
        # A conjunção "e" (sem acento) não é explicação; "é" (com acento) é.
        self.assertTrue(afirma_acao("Tela bloqueada e música pausada."))
        self.assertFalse(afirma_acao("O Chrome é ativado pelo menu."))

    def test_conversa_e_explicacao_passam(self):
        for t in ("O GitHub é uma plataforma de hospedagem de código.", "De nada, senhor.",
                  "Pois não, senhor.", "O modo avião deixa o celular desligado.",
                  "Quando a tela fica bloqueada, as notificações somem.",
                  "Senhor, ainda não sei fazer isso.",
                  "O modo não perturbe silencia as notificações.",
                  "Senhor, não consigo adicionar compromissos à agenda.",
                  "Feito de madeira, senhor.", "Pronto para ajudar, senhor.", ""):
            with self.subTest(t=t):
                self.assertFalse(afirma_acao(t))


class TestEncurtarResposta(unittest.TestCase):
    def test_corta_nas_primeiras_frases(self):
        from jarvis_claps.sessao.regras import encurtar_resposta
        t = "Primeira frase. Segunda frase! Terceira frase? Quarta."
        self.assertEqual(encurtar_resposta(t, 2), "Primeira frase. Segunda frase!")
        self.assertEqual(encurtar_resposta(t, 0), t)

    def test_tira_frase_truncada_e_colchetes(self):
        from jarvis_claps.sessao.regras import encurtar_resposta
        self.assertEqual(encurtar_resposta("Uma frase completa. E outra que foi cort", 2),
                         "Uma frase completa.")
        self.assertEqual(encurtar_resposta("[23/11/2026, 22:25] senhor, sim.", 2), "Senhor, sim.")
        self.assertEqual(encurtar_resposta("Sem pontuação nenhuma", 2), "Sem pontuação nenhuma")
        self.assertEqual(encurtar_resposta("Versão 3.5 do modelo. Ok.", 1), "Versão 3.5 do modelo.")


class TestEncerramento(unittest.TestCase):
    def enc(self, texto):
        return eh_encerramento(CFG, texto)

    def test_formas(self):
        for t in ("Tchau", "tchau, Jarvis", "Encerra", "encerrar", "Pode encerrar.",
                  "Até logo", "até mais", "Valeu, Jarvis!", "Obrigado, Jarvis.", "Pode parar"):
            self.assertTrue(self.enc(t), t)

    def test_qualquer_coisa_antes(self):
        for t in ("Beleza, tchau!", "Certo, pode encerrar", "Vai encerrar",
                  "Eu disse que pode encerrar", "Pode fechar, Jarvis, até logo"):
            self.assertTrue(self.enc(t), t)

    def test_frases_novas(self):
        for t in ("Só isso, Jarvis.", "É só isso", "era só isso, obrigado", "Só isso, valeu!",
                  "Por hoje é só.", "Beleza, por enquanto é só", "Falou, Jarvis",
                  "Brigado, Jarvis", "Pode desligar", "até amanhã, Jarvis"):
            self.assertTrue(self.enc(t), t)

    def test_nao_encerra_frases_novas(self):
        for t in ("Só isso?", "é só isso que você sabe fazer", "não é só isso",
                  "só isso não, abre o terminal também"):
            self.assertFalse(self.enc(t), t)

    def test_nao_encerra(self):
        for t in ("não encerra", "Nunca pode parar", "como encerrar a sessão",
                  "Posso dizer tchau?", "tchau é uma palavra italiana", "valeu",
                  "obrigado", "para", "Jarvis"):
            self.assertFalse(self.enc(t), t)


class TestFiltroMuletas(unittest.TestCase):
    def test_so_muleta_e_recusada(self):
        from jarvis_claps.sessao.regras import FiltroTranscricao
        f = FiltroTranscricao(CFG)
        for t in ("Ahm...", "Hum.", "Ahn, hum", "Então..."):
            self.assertIsNotNone(f.avaliar({"text": t}), t)
        for t in ("Jarvis?", "Ahm, abre o terminal", "tipo assim, quanto é 2 mais 2"):
            self.assertIsNone(f.avaliar({"text": t}), t)


if __name__ == "__main__":
    unittest.main()
