"""Testes do roteador de skills (skills.py) e integração na sessão."""

import copy
import sys
import unittest
import warnings
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ferramentas  # noqa: E402
import skills  # noqa: E402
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
