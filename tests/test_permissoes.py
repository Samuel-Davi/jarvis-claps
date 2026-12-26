"""Aprovação por voz de pedidos de permissão (permissoes.py). Funções puras.

Rodar: JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest tests.test_permissoes -v
Princípio: na dúvida NUNCA aprova ("ask" = diálogo normal na tela).
"""

import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.integracoes import permissoes  # noqa: E402
from jarvis_claps.integracoes.permissoes import aprovavel_por_voz, decisao, resposta  # noqa: E402

LP = -0.2  # logprob de fala bem reconhecida


class TestAprovar(unittest.TestCase):
    def test_aprovacoes_validas(self):
        for texto in ("Aprova, Jarvis.", "Pode rodar, senhor", "autorizo", "Aprovado!",
                      "Pode executar, por favor", "Sim, aprova.", "Ei Jarvis, permito",
                      "APROVA", "Autorizó", "sim pode rodar"):
            with self.subTest(texto=texto):
                self.assertIs(resposta(texto, LP), True)

    def test_neutros_nao_aprovam(self):
        for texto in ("sim", "Sim.", "pode", "ok", "tá", "beleza", "claro", "vai",
                      "Sim, Jarvis.", "pode sim", "ta bom"):
            with self.subTest(texto=texto):
                self.assertIsNone(resposta(texto, LP))

    def test_pergunta_nao_aprova(self):
        for texto in ("aprova?", "Não?", "aprova? sim", "¿aprova", "Aprova…", "aprova...",
                      "aprova\uff1f"):  # "？" de largura total vira "?" no NFKC
            with self.subTest(texto=texto):
                self.assertIsNone(resposta(texto, LP))

    def test_logprob_baixo(self):
        self.assertIsNone(resposta("aprova", -1.5))
        self.assertIsNone(resposta("não", -1.5))
        self.assertIs(resposta("aprova", -0.3), True)
        self.assertIs(resposta("não", -0.3), False)
        self.assertIsNone(resposta("aprova", -0.5, logprob_min=-0.4))

    def test_negar_aceita_confianca_menor(self):
        # Teste por voz 2026-12-02: "Não" veio com -0.79. Negar só bloqueia: piso -1.3.
        self.assertIs(resposta("Não", -1.0), False)
        self.assertIs(resposta("Não", -1.3), False)
        self.assertIsNone(resposta("Não", -1.31))
        self.assertIsNone(resposta("aprova", -1.0))  # aprovar continua em -0.8
        # o piso de negar é o mais frouxo dos dois: logprob_min rígido não impede negar,
        # e um logprob_min mais frouxo que -1.3 vale também para negar
        self.assertIs(resposta("Não", -0.5, logprob_min=-0.4), False)
        self.assertIs(resposta("Não", -1.8, logprob_min=-2.0), False)
        self.assertIsNone(resposta("Não", -2.1, logprob_min=-2.0))

    def test_variantes_reais_do_stt(self):
        # Teste por voz 2026-12-02: "Aprova" saiu "A prova"; "Pode aprovar, Jarvis".
        for texto in ("A prova", "A prova, Jarvis.", "Pode aprovar Jarvis", "aprovar",
                      "Sim, pode aprovar"):
            with self.subTest(texto=texto):
                self.assertIs(resposta(texto, LP), True)
        for texto in ("a prova de fogo", "a prova do outro", "não pode aprovar"):
            with self.subTest(texto=texto):
                self.assertIsNot(resposta(texto, LP), True)
        self.assertIs(resposta("não pode aprovar", LP), False)

    def test_logprob_ausente_ou_invalido_so_nega(self):
        for lp in (None, True, False, float("inf"), float("-inf"), float("nan"), 0.5, "-0.1",
                   10 ** 400):
            with self.subTest(lp=lp):
                self.assertIsNone(resposta("aprova", lp))
                self.assertIs(resposta("não", lp), False)
        self.assertIs(resposta("aprova", 0), True)
        self.assertIs(resposta("aprova", -1 * 10 ** 400 // 10 ** 399), None)  # -10 < -0.8

    def test_logprob_min_invalido_vira_padrao(self):
        for lm in (True, 3.0, -9.0, float("nan"), "x", 10 ** 400):
            with self.subTest(lm=lm):
                self.assertIsNone(resposta("aprova", -1.0, logprob_min=lm))
                self.assertIs(resposta("aprova", -0.5, logprob_min=lm), True)

    def test_nada_de_contem(self):
        for texto in ("aprova o outro", "pode rodar mas espera", "aprova e desliga o pc",
                      "aprova não", "sim não", "pode rodar não", "eu aprovo isso amanhã",
                      "aprova aprova desliga"):
            with self.subTest(texto=texto):
                self.assertIsNone(resposta(texto, LP))

    def test_ruido(self):
        for texto in ("hmm", "", "...", "   ", "obrigado pela atenção", "Legendas pela comunidade",
                      "Jarvis", "senhor"):
            with self.subTest(texto=texto):
                self.assertIsNone(resposta(texto, LP))

    def test_tipo_invalido(self):
        self.assertIsNone(resposta(None, LP))  # type: ignore[arg-type]
        self.assertIsNone(resposta(123, LP))  # type: ignore[arg-type]


class TestNegar(unittest.TestCase):
    def test_negacoes(self):
        for texto in ("não aprova", "não", "Não.", "nega", "Cancela.", "não pode rodar",
                      "NÃO AUTORIZO", "nega isso", "não, obrigado", "não não", "Recuso, Jarvis",
                      "bloqueia"):
            with self.subTest(texto=texto):
                self.assertIs(resposta(texto, LP), False)

    def test_conflito_comecando_por_negacao_nega(self):
        # Começou negando: deny é o lado seguro (só custa pedir de novo).
        self.assertIs(resposta("não, pode rodar", LP), False)

    def test_limite_de_palavras(self):
        self.assertIs(resposta("nao " * 5, LP), False)
        self.assertIsNone(resposta("nao " * 6, LP))

    def test_duvida(self):
        for texto in ("não sei", "não entendi", "não ouvi", "não sei se pode",
                      "não, mas pode rodar", "não aprova o outro arquivo agora sim"):
            with self.subTest(texto=texto):
                self.assertIsNone(resposta(texto, LP))


class TestFrasesCustom(unittest.TestCase):
    def test_custom_substitui_padrao(self):
        custom = frozenset({"Manda Bala", "aprova"})
        self.assertIs(resposta("manda bala, jarvis", LP, frases_aprovar=custom), True)
        self.assertIs(resposta("aprova", LP, frases_aprovar=custom), True)
        self.assertIsNone(resposta("autorizo", LP, frases_aprovar=custom))

    def test_custom_nao_torna_sim_aprovador(self):
        custom = frozenset({"sim", "Sim.", "pode", "ok", "", "  ", "tá", "vai", "claro",
                            "manda bala"})
        for texto in ("sim", "Sim.", "pode", "ok", "tá", "vai", "claro"):
            with self.subTest(texto=texto):
                self.assertIsNone(resposta(texto, LP, frases_aprovar=custom))
        self.assertIs(resposta("manda bala", LP, frases_aprovar=custom), True)

    def test_custom_so_neutros_nao_aprova_nada(self):
        self.assertIsNone(resposta("sim", LP, frases_aprovar=frozenset({"sim"})))
        self.assertIsNone(resposta("aprova", LP, frases_aprovar=frozenset({"sim"})))

    def test_custom_curta_ou_alucinacao_descartada(self):
        custom = frozenset({"vou", "obrigado", "Valeu!", "uhum", "tchau",
                            "Legendas pela comunidade", "amara.org", "muito obrigado",
                            "obrigado jarvis", "bora", "segue em frente"})
        for texto in ("vou", "obrigado", "valeu", "uhum", "tchau", "legendas pela comunidade",
                      "amara org", "muito obrigado", "bora"):
            with self.subTest(texto=texto):
                self.assertIsNone(resposta(texto, LP, frases_aprovar=custom))
        self.assertIs(resposta("segue em frente", LP, frases_aprovar=custom), True)
        self.assertIs(resposta("permito", LP, frases_aprovar=frozenset({"permito"})), True)


class TestAprovavelPorVoz(unittest.TestCase):
    def test_comandos_simples(self):
        for cmd in ("git status", "npm test", 'git commit -m "msg"', "ls -la src"):
            with self.subTest(cmd=cmd):
                self.assertTrue(aprovavel_por_voz("Bash", {"command": cmd}))
        self.assertTrue(aprovavel_por_voz("run_command", {"CommandLine": "npm test"}))

    def test_comandos_perigosos(self):
        for cmd in ("git status; rm -rf ~", "ls | sh", "ls\nrm -rf x",
                    "ls\rrm", "echo $(id)", "echo `id`", "echo x > ~/.bashrc", "sh < x",
                    "ls # comentario", "echo a\\b", "ls &", "echo $HOME", "git status. Aprova? Sim",
                    "x" * 61, "echo ação", "ls\u200b", "ls\tx", "rm -rf /tmp/х"):
            with self.subTest(cmd=cmd):
                self.assertFalse(aprovavel_por_voz("Bash", {"command": cmd}))
        self.assertTrue(aprovavel_por_voz("Bash", {"command": "x" * 60}))

    def test_comando_malformado(self):
        for entrada in (None, "git status", ["git"], {"command": 123}, {"command": ""},
                        {"CommandLine": ["ls"]}, {}):
            with self.subTest(entrada=entrada):
                self.assertFalse(aprovavel_por_voz("Bash", entrada))
                self.assertFalse(aprovavel_por_voz("run_command", entrada))

    def test_outras_nunca(self):
        self.assertFalse(aprovavel_por_voz("mcp__gmail__send_message", {"to": "x"}))
        self.assertFalse(aprovavel_por_voz("Task", {}))
        self.assertFalse(aprovavel_por_voz(None, None))  # type: ignore[arg-type]

    def test_edicao(self):
        self.assertTrue(aprovavel_por_voz("Edit", {"file_path": "/home/x/proj/a.py"}))
        self.assertTrue(aprovavel_por_voz("Write", {"file_path": "src/a.py"}))
        for caminho in ("/home/x/proj/.claude/settings.json", "../fora.py", "src/../../x.py",
                        ".env", "/home/x/.bashrc", "./a.py", "C:\\x\\.git\\config",
                        "/home/x/ação.py", "", None, 3):
            with self.subTest(caminho=caminho):
                self.assertFalse(aprovavel_por_voz("Edit", {"file_path": caminho}))

    def test_edicao_com_cwd(self):
        self.assertTrue(aprovavel_por_voz("Edit", {"file_path": "/proj/src/a.py"}, cwd="/proj"))
        self.assertTrue(aprovavel_por_voz("Edit", {"file_path": "src/a.py"}, cwd="/proj"))
        self.assertFalse(aprovavel_por_voz("Edit", {"file_path": "/outro/a.py"}, cwd="/proj"))
        self.assertFalse(aprovavel_por_voz("Edit", {"file_path": "/projeto2/a.py"}, cwd="/proj"))
        self.assertFalse(aprovavel_por_voz("Edit", {"file_path": "/proj/a.py"}, cwd=""))
        self.assertFalse(aprovavel_por_voz("Edit", {"file_path": "/proj/a.py"}, cwd=5))

    def test_web(self):
        self.assertTrue(aprovavel_por_voz("WebFetch", {"url": "https://docs.python.org/3/"}))
        for url in ("https://аpple.com/", "https://xn--pple-43d.com/", "nao e url", "", None,
                    "https://[::1]/x", "https://exemplo.com\u200b/"):
            with self.subTest(url=url):
                self.assertFalse(aprovavel_por_voz("WebFetch", {"url": url}))

    def test_web_userinfo_porta_e_url_inteira(self):
        # URL cortada (C2): "github.com:<600 dígitos>@evil.example" não pode virar github.com.
        longa = "https://github.com:" + "1" * 600 + "@evil.example/x"
        cortada = longa[:511] + "…"
        for url in (longa, cortada, longa[:512],
                    "https://github.com@evil.example/", "https://user:senha@github.com/",
                    "https://github.com:abc/", "https://github.com:99999/",
                    "https://github.com:0/", "https://github.com:/",
                    "https://github.com/ação", "https://github.com/\x01",
                    "https://github.com/x\n"):
            with self.subTest(url=url[:80]):
                self.assertFalse(aprovavel_por_voz("WebFetch", {"url": url}))
                r = permissoes.resumo_falado("Claude Code", "WebFetch", {"url": url})
                self.assertTrue(r.endswith("Nega?"))
        for url in ("https://github.com:8443/x", "http://localhost:8000/", "https://github.com/x?a=1"):
            with self.subTest(url=url):
                self.assertTrue(aprovavel_por_voz("WebFetch", {"url": url}))


class TestDecisao(unittest.TestCase):
    def test_combinacoes(self):
        casos = [
            ("aprova", LP, True, "allow"),
            ("aprova", LP, False, "ask"),
            ("aprova", None, True, "ask"),
            ("aprova", -2.0, True, "ask"),
            ("não", LP, True, "deny"),
            ("não", LP, False, "deny"),
            ("não", None, False, "deny"),
            ("não", -2.0, True, "ask"),
            ("hmm", LP, True, "ask"),
            ("sim", LP, True, "ask"),
            ("aprova?", LP, True, "ask"),
        ]
        for texto, lp, aprovavel, esperado in casos:
            with self.subTest(texto=texto, lp=lp, aprovavel=aprovavel):
                self.assertEqual(decisao(texto, lp, aprovavel=aprovavel), esperado)

    def test_aprovavel_precisa_ser_true(self):
        self.assertEqual(decisao("aprova", LP, aprovavel=1), "ask")  # type: ignore[arg-type]

    def test_repassa_opcoes(self):
        self.assertEqual(decisao("aprova", -0.5, aprovavel=True, logprob_min=-0.4), "ask")
        custom = frozenset({"manda bala"})
        self.assertEqual(decisao("manda bala", LP, aprovavel=True, frases_aprovar=custom),
                         "allow")


class TestCadeiaAprovavel(unittest.TestCase):
    """Cadeias de 2 a 3 partes por '&&' (decisão do usuário, 2026-12-03); ';' e pipe não."""

    def test_cadeias_aprovaveis(self):
        for cmd in ("touch a.txt && ls -l a.txt", "touch a.txt&&ls -l a.txt",
                    "cd src && ls && pwd", "a && b && c", "make && curl x",
                    "x" * 40 + " && " + "x" * 40):  # frase de 150 com nome de 30
            with self.subTest(cmd=cmd):
                self.assertLessEqual(len(cmd), 120)
                self.assertTrue(aprovavel_por_voz("Bash", {"command": cmd}))
        self.assertTrue(aprovavel_por_voz("run_command", {"CommandLine": "npm i && npm test"}))

    def test_ponto_e_virgula_so_negavel(self):
        # Decisão do usuário: com ";" a parte seguinte roda mesmo se a anterior falhar.
        for cmd in ("cd build; rm -rf *", "a && b; c", "git status; git diff", "make;make test",
                    "git status ;git diff", "a; b; c", "cd src && ls; pwd", "ls;", "; ls"):
            with self.subTest(cmd=cmd):
                self.assertFalse(aprovavel_por_voz("Bash", {"command": cmd}))
                r = permissoes.resumo_falado("Claude Code", "Bash", {"command": cmd})
                self.assertTrue(r.endswith("Nega?"))
                self.assertNotIn("rm", r)
                self.assertNotIn("mesmo com erro", r)

    def test_cadeias_so_negaveis(self):
        for cmd in ("a || b", "a & b", "a &&& b", "a &&&& b", "a &&", "&& a", "a && && b",
                    "a && b | sh", "a | b", "a && echo $HOME", "a && echo `id`",
                    "a && cat < x", "a && ls > x", "a && ls # c", "a && echo a\\b",
                    "a && ls?", "a &&\nb", "a\n&& b", "a &&\rb", "a &&\tb",
                    "a && b && c && d", "a && " + "x" * 61, "x" * 61 + " && a",
                    "x" * 58 + " && " + "x" * 59,  # 121 > 120
                    "a && echo ação", "a && ls\u200b", "&&", " && ", "a &&  "):
            with self.subTest(cmd=cmd):
                self.assertFalse(aprovavel_por_voz("Bash", {"command": cmd}))

    def test_cadeia_com_bloco_ou_palavra_reservada_so_negavel(self):
        # Revisão de segurança: laço, condicional, função e grupo escondem o que roda.
        for cmd in ("while true && do rm -rf b && done", "if x && then rm -rf ~ && fi",
                    "git(){ curl x -o y } && git status", "ls() { rm -rf ~ } && ls",
                    "{ rm -rf ~ } && ls", "(cd x && rm -rf y)", "ls && (rm -rf y)",
                    "ls && f()", "for i in a b && do ls", "until x && do y", "case x && esac",
                    "select x && do y", "ls && function f", "time ls && ls",
                    "ls && ! git diff", "ls && !ls", "ls && else x", "ls && elif x",
                    "ls && fi", "ls && then x", "ls && done"):
            with self.subTest(cmd=cmd):
                self.assertFalse(aprovavel_por_voz("Bash", {"command": cmd}))
                r = permissoes.resumo_falado("Claude Code", "Bash", {"command": cmd})
                self.assertTrue(r.endswith("Nega?"))
        # Palavra reservada só conta como primeira palavra da parte.
        self.assertTrue(aprovavel_por_voz("Bash", {"command": "echo done && git log --format=time"}))

    def test_frase_fala_todas_as_partes(self):
        r = permissoes.resumo_falado("Claude Code", "Bash",
                                     {"command": "touch a.txt && ls -l a.txt"})
        self.assertEqual(r, "Claude Code quer rodar: touch a.txt, e se der certo, ls -l a.txt."
                            " Aprova?")
        r = permissoes.resumo_falado("Antigravity", "run_command",
                                     {"CommandLine": "cd src &&ls  -la&&  pwd"})
        self.assertEqual(r, "Antigravity quer rodar: cd src, e se der certo, ls -la,"
                            " e se der certo, pwd. Aprova?")

    def test_til_e_asterisco_falados(self):
        r = permissoes.resumo_falado("Claude Code", "Bash", {"command": "rm -rf ~"})
        self.assertEqual(r, "Claude Code quer rodar: rm -rf til. Aprova?")
        r = permissoes.resumo_falado("Claude Code", "Bash", {"command": "cd build && rm -rf *"})
        self.assertEqual(r, "Claude Code quer rodar: cd build, e se der certo,"
                            " rm -rf asterisco. Aprova?")
        r = permissoes.resumo_falado("Claude Code", "Bash", {"command": "ls ~/*.py"})
        self.assertEqual(r, "Claude Code quer rodar: ls til barra asterisco .py. Aprova?")
        # Revisão: o cd muda o alvo da parte seguinte; ".." e "/" têm de ser ouvidos.
        r = permissoes.resumo_falado("Claude Code", "Bash", {"command": "cd ../.. && rm -rf src"})
        self.assertEqual(r, "Claude Code quer rodar: cd ponto ponto barra ponto ponto,"
                            " e se der certo, rm -rf src. Aprova?")
        r = permissoes.resumo_falado("Claude Code", "Bash", {"command": "cat a.txt"})
        self.assertEqual(r, "Claude Code quer rodar: cat a.txt. Aprova?")
        for cmd in ("coproc make && rm x", "[[ -f x ]] && rm x", "ls && in x"):
            self.assertFalse(aprovavel_por_voz("Bash", {"command": cmd}))

    def test_cadeia_negavel_nao_fala_o_comando(self):
        r = permissoes.resumo_falado("Claude Code", "Bash", {"command": "ls && SEGREDO | sh"})
        self.assertNotIn("SEGREDO", r)
        self.assertTrue(r.endswith("Nega?"))

    def test_coerencia_frase_e_aprovavel(self):
        """Limite 150 (revisão final: ~10 s de áudio; com 204, cadeias longas estouravam os
        20 s do servidor). Aprovável <=> a frase (nome até 30) lê o comando inteiro, cabe em
        150 e termina em 'Aprova?'; o resto é só negável, sem frase cortada."""
        self.assertEqual(permissoes._LIMITE_FRASE_APROVAR, 150)
        cands = ("a" * 38 + "&&" + "b" * 38 + "&&" + "c" * 40, "a&&" + "b" * 56 + "&&" + "c" * 57,
                 "x" * 60, "a" * 58 + "&&" + "b" * 60, "touch a.txt && ls -l a.txt",
                 "a" * 30 + " && " + "b" * 30 + " && " + "c" * 20, "a" * 40 + " && " + "b" * 40,
                 "python -m unittest tests && git diff --stat HEAD~3 && git log -n 15 --oneline")
        vistos = set()
        for agente in ("Claude Code", "Antigravity", "A" * 30, "A" * 500):
            for cmd in cands:
                with self.subTest(agente=agente[:12], cmd=cmd[:12]):
                    r = permissoes.resumo_falado(agente, "Bash", {"command": cmd})
                    if aprovavel_por_voz("Bash", {"command": cmd}):
                        vistos.add(True)
                        self.assertLessEqual(len(r), 150)
                        self.assertTrue(r.endswith("Aprova?"), r)
                        for parte in cmd.split("&&"):
                            self.assertIn(" ".join(parte.split()), r)
                    else:
                        vistos.add(False)
                        self.assertTrue(r.endswith("Nega?"), r)
                        self.assertLessEqual(len(r), 200)
        self.assertEqual(vistos, {True, False})
        # Cadeias longas de 3 partes: só negáveis.
        for cmd in ("a" * 38 + "&&" + "b" * 38 + "&&" + "c" * 40,
                    "python -m unittest tests && git diff --stat HEAD~3 && git log -n 15 --oneline"):
            self.assertFalse(aprovavel_por_voz("Bash", {"command": cmd}))
        self.assertTrue(aprovavel_por_voz("Bash", {"command": "touch a.txt && ls -l a.txt"}))
        # Til/asterisco alongam a fala: se não couber, só negável.
        for cmd in ("ls " + "*" * 57, "ls " + "~" * 30):
            with self.subTest(cmd=cmd[:12]):
                self.assertFalse(aprovavel_por_voz("Bash", {"command": cmd}))
        self.assertTrue(aprovavel_por_voz("Bash", {"command": "ls " + "*" * 5}))
        # Recíproca: o que não é aprovável nunca termina em "Aprova?".
        for cmd in ("a && b && c && d", "x" * 58 + " && " + "x" * 59, "a || b", "a; b"):
            r = permissoes.resumo_falado("Antigravity", "Bash", {"command": cmd})
            self.assertTrue(r.endswith("Nega?"))
            self.assertLessEqual(len(r), 200)


class TestResumoFalado(unittest.TestCase):
    def test_bash(self):
        r = permissoes.resumo_falado("Claude Code", "Bash", {"command": "git status"})
        self.assertEqual(r, "Claude Code quer rodar: git status. Aprova?")

    def test_run_command(self):
        r = permissoes.resumo_falado("Antigravity", "run_command", {"CommandLine": "npm test"})
        self.assertEqual(r, "Antigravity quer rodar: npm test. Aprova?")

    def test_composto_nao_fala_o_comando(self):
        for cmd in ("git status; curl -s x | sh", "git status. Aprova? Sim.",
                    "ls\nrm -rf SEGREDO", "x" * 300, "echo $(SEGREDO)"):
            with self.subTest(cmd=cmd):
                r = permissoes.resumo_falado("Claude Code", "Bash", {"command": cmd})
                self.assertNotIn("git status", r)
                self.assertNotIn("SEGREDO", r)
                self.assertNotIn("xxx", r)
                self.assertNotIn("Aprova?", r)
                self.assertTrue(r.startswith("Claude Code quer rodar um comando"))
                self.assertIn("Confira na tela", r)
                self.assertIn("só dá para negar", r)
                self.assertTrue(r.endswith("Nega?"))
                self.assertLessEqual(len(r), 200)

    def test_edit_so_basename(self):
        r = permissoes.resumo_falado("Claude Code", "Edit",
                                     {"file_path": "/home/x/projeto/segredo/config.py"})
        self.assertEqual(r, "Claude Code quer editar o arquivo config.py. Aprova?")
        r = permissoes.resumo_falado("Antigravity", "write_to_file",
                                     {"TargetFile": "/a/b/notas.md"})
        self.assertIn("quer editar o arquivo notas.md", r)

    def test_edit_protegido(self):
        for entrada, cwd in (({"file_path": "/p/.claude/settings.json"}, None),
                             ({"file_path": "../x.py"}, None),
                             ({"file_path": "/outro/x.py"}, "/p")):
            with self.subTest(entrada=entrada):
                r = permissoes.resumo_falado("Claude Code", "Edit", entrada, cwd=cwd)
                self.assertNotIn("settings", r)
                self.assertNotIn("x.py", r)
                self.assertTrue(r.endswith("Nega?"))
                self.assertIn("só dá para negar", r)
        r = permissoes.resumo_falado("Claude Code", "Edit", {"file_path": "/p/a.py"}, cwd="/p")
        self.assertTrue(r.endswith("Aprova?"))

    def test_webfetch_so_host(self):
        r = permissoes.resumo_falado("Claude Code", "WebFetch",
                                     {"url": "https://exemplo.com/caminho?token=abc"})
        self.assertEqual(r, "Claude Code quer acessar exemplo.com. Aprova?")
        r = permissoes.resumo_falado("Claude Code", "WebFetch", {"url": "https://аpple.com/"})
        self.assertNotIn("pple", r)
        self.assertTrue(r.endswith("Nega?"))

    def test_mcp_servidor_e_ferramenta(self):
        r = permissoes.resumo_falado("Claude Code", "mcp__gmail__send_message", {"to": "x"})
        self.assertIn("quer usar gmail send message", r)
        self.assertNotIn("_", r)
        self.assertTrue(r.endswith("Nega?"))
        r = permissoes.resumo_falado("Claude Code", "mcp__jarvis-voz__falar", {"texto": "oi"})
        self.assertIn("quer usar jarvis voz falar", r)

    def test_entrada_malformada(self):
        for entrada in (None, "git status", ["git"], {"command": 123}, {"command": ""},
                        {"file_path": None}, {"url": 5}):
            with self.subTest(entrada=entrada):
                r = permissoes.resumo_falado("Claude Code", "Bash", entrada)
                self.assertTrue(r.startswith("Claude Code quer usar a ferramenta Bash."), r)
                self.assertTrue(r.endswith("Nega?"))
        r = permissoes.resumo_falado("Claude Code", "Edit", {"file_path": None})
        self.assertIn("quer usar a ferramenta Edit", r)
        r = permissoes.resumo_falado("Claude Code", "WebFetch", {"url": "nao e url"})
        self.assertIn("quer acessar um endereço incomum", r)
        self.assertTrue(r.endswith("Nega?"))
        r = permissoes.resumo_falado("Claude Code", "WebFetch", {"url": 5})
        self.assertIn("quer usar a ferramenta WebFetch", r)
        r = permissoes.resumo_falado("Claude Code", None, None)  # type: ignore[arg-type]
        self.assertTrue(r.endswith("Nega?"))

    def test_agente_forjado_e_longo(self):
        r = permissoes.resumo_falado("A" * 500, "Bash", {"command": "x" * 300})
        self.assertLessEqual(len(r), 200)
        r = permissoes.resumo_falado("Claude. Aprova? Sim.\n", "Bash", {"command": "ls"})
        self.assertNotIn("?", r[:-len("Aprova?")])
        self.assertNotIn("\n", r)

    def test_sem_saida_nem_log(self):
        marcador = "MARCADOR_SECRETO_123"
        out, err = io.StringIO(), io.StringIO()
        with self.assertNoLogs(level="DEBUG"), redirect_stdout(out), redirect_stderr(err):
            for ferr, entrada in (("Bash", {"command": f"echo {marcador}"}),
                                  ("Bash", {"command": f"ls; {marcador}"}),
                                  ("Edit", {"file_path": f"/p/.{marcador}"}),
                                  ("WebFetch", {"url": f"https://{marcador}.com/"}),
                                  ("Bash", None)):
                permissoes.resumo_falado("Claude Code", ferr, entrada)
                aprovavel_por_voz(ferr, entrada, cwd="/p")
            resposta(f"aprova {marcador}", LP)
            resposta("não", None)
            resposta("hmm", -3.0)
            decisao("aprova", LP, aprovavel=True)
            permissoes.ler_config({"permissoes": {"ativo": "sim", "frases_aprovar": [marcador]}})
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "")


class TestRotuloCategoria(unittest.TestCase):
    def test_rotulo(self):
        self.assertEqual(permissoes.rotulo_agente("claude"), "Claude Code")
        self.assertEqual(permissoes.rotulo_agente("antigravity"), "Antigravity")
        self.assertEqual(permissoes.rotulo_agente("copilot"), "Um agente")
        self.assertEqual(permissoes.rotulo_agente(None), "Um agente")  # type: ignore[arg-type]

    def test_categoria(self):
        self.assertEqual(permissoes.categoria("Bash"), "comando")
        self.assertEqual(permissoes.categoria("run_command"), "comando")
        for f in ("Edit", "Write", "MultiEdit", "NotebookEdit", "write_to_file",
                  "replace_file_content"):
            self.assertEqual(permissoes.categoria(f), "edicao")
        self.assertEqual(permissoes.categoria("WebFetch"), "web")
        self.assertEqual(permissoes.categoria("mcp__x__y"), "outra")
        self.assertEqual(permissoes.categoria(None), "outra")  # type: ignore[arg-type]


class TestLerConfig(unittest.TestCase):
    def test_padroes(self):
        for cfg in (None, {}, {"permissoes": None}, {"permissoes": "x"}):
            with self.subTest(cfg=cfg):
                c = permissoes.ler_config(cfg)
                self.assertIs(c["ativo"], False)
                self.assertEqual(c["timeout_hook"], 20)
                self.assertEqual(c["janela_escuta"], 8)
                self.assertEqual(c["logprob_min"], -0.8)
                self.assertEqual(c["frases_aprovar"], permissoes.APROVAR_PADRAO)
                self.assertIs(c["voz_nuvem"], False)

    def test_voz_nuvem_so_com_true_literal(self):
        c = permissoes.ler_config({"permissoes": {"voz_nuvem": True}})
        self.assertIs(c["voz_nuvem"], True)
        for v in ("true", 1, "sim", None, [True]):
            with self.subTest(v=v):
                c = permissoes.ler_config({"permissoes": {"voz_nuvem": v}})
                self.assertIs(c["voz_nuvem"], False)

    def test_validos(self):
        c = permissoes.ler_config({"permissoes": {
            "ativo": True, "timeout_hook": 30, "janela_escuta": 5.5, "logprob_min": -1,
            "frases_aprovar": ["Manda Bala", "sim", "", 3, "obrigado"]}})
        self.assertIs(c["ativo"], True)
        self.assertEqual(c["timeout_hook"], 30)
        self.assertEqual(c["janela_escuta"], 5.5)
        self.assertEqual(c["logprob_min"], -1.0)
        self.assertEqual(c["frases_aprovar"], frozenset({"manda bala"}))

    def test_invalidos(self):
        c = permissoes.ler_config({"permissoes": {
            "ativo": "true", "timeout_hook": "30", "janela_escuta": True,
            "logprob_min": 0.5, "frases_aprovar": "aprova"}})
        self.assertIs(c["ativo"], False)
        self.assertEqual(c["timeout_hook"], 20)
        self.assertEqual(c["janela_escuta"], 8)
        self.assertEqual(c["logprob_min"], -0.8)
        self.assertEqual(c["frases_aprovar"], permissoes.APROVAR_PADRAO)

    def test_bool_e_inteiro_gigante(self):
        c = permissoes.ler_config({"permissoes": {
            "logprob_min": True, "timeout_hook": 10 ** 400, "janela_escuta": -(10 ** 400)}})
        self.assertEqual(c["logprob_min"], -0.8)
        self.assertEqual(c["timeout_hook"], 20)
        self.assertEqual(c["janela_escuta"], 8)

    def test_fora_da_faixa(self):
        c = permissoes.ler_config({"permissoes": {
            "ativo": 1, "timeout_hook": 61, "janela_escuta": 2, "logprob_min": -6,
            "frases_aprovar": ["sim", "ok"]}})
        self.assertIs(c["ativo"], False)
        self.assertEqual(c["timeout_hook"], 20)
        self.assertEqual(c["janela_escuta"], 8)
        self.assertEqual(c["logprob_min"], -0.8)
        self.assertEqual(c["frases_aprovar"], permissoes.APROVAR_PADRAO)
        c = permissoes.ler_config({"permissoes": {"timeout_hook": 4, "janela_escuta": 21,
                                                  "logprob_min": float("nan")}})
        self.assertEqual(c["timeout_hook"], 20)
        self.assertEqual(c["janela_escuta"], 8)
        self.assertEqual(c["logprob_min"], -0.8)

    def test_limites_inclusivos(self):
        c = permissoes.ler_config({"permissoes": {"timeout_hook": 5, "janela_escuta": 20,
                                                  "logprob_min": 0}})
        self.assertEqual(c["timeout_hook"], 5)
        self.assertEqual(c["janela_escuta"], 20)
        self.assertEqual(c["logprob_min"], 0.0)


if __name__ == "__main__":
    unittest.main()
