"""Testes do roteador de skills (skills.py) e integração na sessão."""

import copy
import sys
import unittest
import warnings
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps.llm import ferramentas  # noqa: E402
from jarvis_claps.sessao import skills  # noqa: E402
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402


class TestRoteadorSkills(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(CFG)
        self.tools = ferramentas.definicoes(self.cfg)

    def tearDown(self):
        skills.limpar_extras()

    def test_roteia_por_dominio(self):
        r_pc = skills.rotear(self.cfg, "como tá a bateria?", self.tools)
        self.assertEqual(r_pc.skills, ("pc",))
        self.assertEqual([t["function"]["name"] for t in r_pc.ferramentas], ["estado_do_pc"])

        r_audio = skills.rotear(self.cfg, "tá muito alto esse som", self.tools)
        self.assertEqual(r_audio.skills, ("audio",))
        self.assertEqual([t["function"]["name"] for t in r_audio.ferramentas], ["volume"])

        r_apps = skills.rotear(self.cfg, "dá pra abrir aquele editor de código?", self.tools)
        self.assertIn("apps", r_apps.skills)
        self.assertIn("abrir_programa", [t["function"]["name"] for t in r_apps.ferramentas])

        r_pesq = skills.rotear(self.cfg, "qual a cotação do dólar hoje?", self.tools)
        self.assertIn("pesquisa", r_pesq.skills)
        self.assertIn("pesquisar_na_internet", [t["function"]["name"] for t in r_pesq.ferramentas])

    def test_rotas_das_falas_do_log_pc_e_midia(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["pc"] = {"ativo": True}
        tools = ferramentas.definicoes(cfg)
        casos = {
            "Desativo não perturbe": ("sistema", "nao_perturbe"),
            "Ativa o não": ("sistema", "nao_perturbe"),
            "Liga a música": ("midia", "midia"),
            "bloqueia a tela": ("sistema", "bloquear_tela"),
            "conecta o fone": ("sistema", "fone_bluetooth"),
            "desliga a música": ("midia", "midia"),
        }
        for fala, (skill, tool) in casos.items():
            r = skills.rotear(cfg, fala, tools)
            self.assertIn(skill, r.skills, fala)
            self.assertIn(tool, [t["function"]["name"] for t in r.ferramentas], fala)

    def test_max_skills_corta_de_verdade(self):
        # Três skills empatadas (midia, sistema, energia, 2 pontos cada): só max_skills entram.
        fala = "pausa a música, bloqueia a tela e desliga o computador"
        cfg = copy.deepcopy(self.cfg)
        cfg["pc"] = {"ativo": True}
        tools = ferramentas.definicoes(cfg)
        for maximo in (1, 2, 3):
            with self.subTest(maximo=maximo):
                cfg["skills"]["max_skills"] = maximo
                r = skills.rotear(cfg, fala, tools)
                self.assertEqual(len(r.skills), maximo)

    def test_energia_so_com_alvo_do_pc(self):  # revisão F2, item 1a
        cfg = copy.deepcopy(self.cfg)
        cfg["pc"] = {"ativo": True}
        tools = ferramentas.definicoes(cfg)
        for fala in ("desliga a música", "desliga a luz", "desliga o alarme", "desliga a tv",
                     "desliga o despertador", "reinicia o timer", "desliga o som",
                     "reinicia a música", "desliga o youtube"):
            with self.subTest(fala=fala):
                r = skills.rotear(cfg, fala, tools)
                self.assertNotIn("energia", r.skills)
                self.assertNotIn("energia", [t["function"]["name"] for t in r.ferramentas])
        for fala in ("desliga o computador e me conta uma piada", "reinicia o pc",
                     "desliga a máquina", "desliga o notebook"):
            with self.subTest(fala=fala):
                r = skills.rotear(cfg, fala, tools)
                self.assertIn("energia", [t["function"]["name"] for t in r.ferramentas])

    def test_energia_envia_so_a_ferramenta_energia(self):  # F2.4
        r = skills.rotear(self.cfg, "desliga o notebook", self.tools)
        self.assertEqual(r.skills, ("energia",))
        self.assertEqual([t["function"]["name"] for t in r.ferramentas], ["energia"])
        self.assertIn("pede confirmação", r.instrucao)

    def test_energia_sem_pc_ativo_nao_envia_nada(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["pc"] = {"ativo": False}
        r = skills.rotear(cfg, "desliga o notebook", ferramentas.definicoes(cfg))
        self.assertEqual(r.ferramentas, [])

    def test_lembretes_falas_reais_do_log(self):  # lembretes como ferramenta do LLM
        import tempfile

        from jarvis_claps.acoes import lembretes
        with tempfile.TemporaryDirectory() as tmp:
            repo = lembretes.RepositorioLembretes(Path(tmp) / "l.db")
            tools = ferramentas.definicoes(self.cfg, repo_lembretes=repo)
            nomes_l = {"criar_lembrete", "listar_lembretes", "cancelar_lembrete"}
            for fala in (
                "Tá, então eu quero um lembrete amanhã às 3h25 que vai ter jogo do Barcelona, por favor",
                "Salva um lembrete pra mim amanhã às 4h25 do jogo do Barcelona, por favor",
                "quais lembretes eu tenho?", "cancela o último lembrete",
            ):
                with self.subTest(fala=fala):
                    r = skills.rotear(self.cfg, fala, tools)
                    self.assertEqual(r.skills, ("lembretes",))
                    self.assertEqual({t["function"]["name"] for t in r.ferramentas}, nomes_l)
                    self.assertIn("Lembrete não é compromisso da agenda", r.instrucao)

    def test_desliga_o_alarme_nao_vira_lembrete(self):
        # Eval F4 (qwen): "desliga o alarme" chegou a criar um lembrete de 7 dias.
        import tempfile

        from jarvis_claps.acoes import lembretes
        with tempfile.TemporaryDirectory() as tmp:
            repo = lembretes.RepositorioLembretes(Path(tmp) / "l.db")
            tools = ferramentas.definicoes(self.cfg, repo_lembretes=repo)
            for fala in ("desliga o alarme", "desliga o despertador", "para o timer"):
                with self.subTest(fala=fala):
                    r = skills.rotear(self.cfg, fala, tools)
                    self.assertNotIn("lembretes", r.skills)

    def test_me_lembra_de_desligar_o_computador_lembretes_ganha_de_energia(self):
        import tempfile

        from jarvis_claps.acoes import lembretes
        cfg = copy.deepcopy(self.cfg)
        cfg["pc"] = {"ativo": True}
        with tempfile.TemporaryDirectory() as tmp:
            repo = lembretes.RepositorioLembretes(Path(tmp) / "l.db")
            tools = ferramentas.definicoes(cfg, repo_lembretes=repo)
            for fala in ("me lembra de desligar o computador às 22h",
                         "cria um lembrete pra reiniciar o notebook amanhã às 8h"):
                with self.subTest(fala=fala):
                    r = skills.rotear(cfg, fala, tools)
                    self.assertEqual(r.skills, ("lembretes",))
                    self.assertNotIn("energia", [t["function"]["name"] for t in r.ferramentas])
            # sem lembrete na fala, energia continua valendo
            r = skills.rotear(cfg, "desliga o computador", tools)
            self.assertIn("energia", r.skills)
            self.assertNotIn("lembretes", r.skills)

    def test_sem_repositorio_lembretes_nao_envia_ferramenta(self):
        r = skills.rotear(self.cfg, "me lembra de ligar pro João amanhã", self.tools)
        self.assertEqual(r.ferramentas, [])

    def test_skills_citam_ferramentas_existentes(self):
        for sk in skills.SKILLS_PADRAO:
            self.assertTrue(set(sk.ferramentas) <= set(ferramentas.NOMES), sk.nome)

    def test_conversa_pura_envia_zero_ferramentas(self):
        for frase in ("me explica o que é DNS", "conta uma piada",
                      "qual a capital da França?", "obrigado pela ajuda"):
            r = skills.rotear(self.cfg, frase, self.tools)
            self.assertEqual(r.skills, ("conversa",), frase)
            self.assertEqual(r.ferramentas, [], frase)

    def test_desativado_envia_todas(self):
        self.cfg["skills"] = {"ativo": False}
        r = skills.rotear(self.cfg, "conta uma piada", self.tools)
        self.assertEqual(r.skills, ("todas",))
        self.assertEqual(len(r.ferramentas), len(self.tools))

    def test_skill_registrada_dinamicamente_e_comando_customizado(self):
        self.cfg["comandos"]["spotify"] = {
            "frases": ["abre o spotify"], "cmd": ["true"], "resposta": "Abrindo Spotify."
        }
        tools_ext = ferramentas.definicoes(self.cfg)
        r_spot = skills.rotear(self.cfg, "bota o spotify aí", tools_ext)
        self.assertIn("apps", r_spot.skills)

        skills.registrar(skills.Skill(
            nome="notas",
            descricao="Busca nas notas locais.",
            ferramentas=("buscar_notas",),
            termos=frozenset({"nota", "notas", "markdown", "anotacao"}),
            instrucao="Use buscar_notas para responder sobre projetos.",
        ))
        tools_com_notas = tools_ext + [{"type": "function", "function": {"name": "buscar_notas"}}]
        r_notas = skills.rotear(self.cfg, "procura nas minhas notas sobre FTS5", tools_com_notas)
        self.assertIn("notas", r_notas.skills)
        self.assertIn("buscar_notas", [t["function"]["name"] for t in r_notas.ferramentas])
        self.assertIn("buscar_notas", r_notas.instrucao)

    def test_aplicar_instrucao_nao_muta_original(self):
        orig = [{"role": "system", "content": "Base."}, {"role": "user", "content": "Oi"}]
        novo = skills.aplicar_instrucao(orig, "Extra.")
        self.assertEqual(orig[0]["content"], "Base.")
        self.assertEqual(novo[0]["content"], "Base.\nExtra.")

    def test_integracao_na_sessao(self):
        warnings.simplefilter("ignore", ResourceWarning)
        recebidas: list[list[str] | None] = []

        def fake_llm(tools_passadas):
            if tools_passadas is None:
                recebidas.append(None)
                return "DNS traduz nomes em IPs, senhor."
            recebidas.append([t["function"]["name"] for t in tools_passadas])
            return {"content": "Resposta com tool.", "tool_calls": []}

        rodar_sessao(
            self.cfg,
            ["me explica o que é DNS", "como tá a bateria?", "tchau"],
            resposta_llm=fake_llm,
        )
        self.assertEqual(recebidas, [None, ["estado_do_pc"]])

    def test_sem_ferramentas_ainda_classifica(self):
        r_notas = skills.rotear(self.cfg, "o que eu anotei sobre o piper", None)
        self.assertIn("notas", r_notas.skills)
        self.assertEqual(r_notas.ferramentas, [])
        self.assertEqual(skills.rotear(self.cfg, "como ta a bateria", None).instrucao, "")


if __name__ == "__main__":
    unittest.main()
