"""Testes do RAG local com SQLite FTS5 (rag_fts.py + integração com skills/sessão)."""

import copy
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps.llm import ferramentas  # noqa: E402
from jarvis_claps.llm import rag_fts  # noqa: E402
from jarvis_claps.sessao import skills  # noqa: E402
from test_sessao_fluxo import CFG  # noqa: E402


class TestIndiceRAG(unittest.TestCase):
    def test_indexacao_incremental_busca_acentos_e_privacidade(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            notas = base / "notas"
            notas.mkdir()
            (notas / "jarvis.md").write_text(
                "# Arquitetura do Jarvis\n\n"
                "O roteador de skills filtra ferramentas para o modelo 4B.\n\n"
                "## Memória\n\n"
                "A memória persistente usa JSONL com gravação atômica.\n",
                encoding="utf-8",
            )
            (notas / "redes.md").write_text(
                "# Redes\n\nDNS traduz nomes de domínio em endereços IP.\n",
                encoding="utf-8",
            )
            # Arquivos sensíveis NUNCA podem entrar no índice
            (notas / ".env").write_text("GEMINI_API_KEY=segredo_super_secreto\n", encoding="utf-8")
            (notas / "perfil.md").write_text("Dados pessoais sigilosos\n", encoding="utf-8")
            (notas / "memoria.jsonl").write_text('{"texto":"segredo"}\n', encoding="utf-8")

            idx = rag_fts.IndiceRAG(base / "rag.db")
            st1 = idx.indexar([notas])
            self.assertEqual(st1["indexados"], 2)
            self.assertEqual(st1["inalterados"], 0)
            self.assertGreaterEqual(st1["trechos"], 3)

            # 2ª indexação sem mudanças é 100% incremental
            st2 = idx.indexar([notas])
            self.assertEqual(st2["indexados"], 0)
            self.assertEqual(st2["inalterados"], 2)

            # Busca sem acento encontra "Memória" e "gravação atômica"
            achados = idx.buscar("como funciona a memoria atomica?")
            self.assertTrue(achados)
            self.assertEqual(achados[0].arquivo, "jarvis.md")
            self.assertIn("JSONL", achados[0].texto)

            # Arquivos proibidos não foram indexados
            self.assertEqual(idx.buscar("segredo_super_secreto"), [])
            self.assertEqual(idx.buscar("sigilosos"), [])

            # Remover arquivo remove os trechos do índice
            (notas / "redes.md").unlink()
            st3 = idx.indexar([notas])
            self.assertEqual(st3["removidos"], 1)
            self.assertEqual(idx.buscar("enderecos IP"), [])

    def test_formatar_contexto_respeita_limite(self):
        trechos = [
            rag_fts.Trecho("a.md", "Secao 1", "x" * 300, -1.0),
            rag_fts.Trecho("b.md", "Secao 2", "y" * 300, -0.5),
            rag_fts.Trecho("c.md", "Secao 3", "z" * 300, -0.2),
        ]
        bloco = rag_fts.formatar_contexto(trechos, max_chars=500)
        self.assertIn("a.md", bloco)
        self.assertNotIn("c.md", bloco)

    def test_skill_notas_ativa_sem_enviar_ferramentas(self):
        cfg = copy.deepcopy(CFG)
        tools = ferramentas.definicoes(cfg)
        rota = skills.rotear(cfg, "o que eu anotei sobre a arquitetura do projeto?", tools)
        self.assertIn("notas", rota.skills)
        # Pergunta sobre notas não deve disparar ferramentas de ação por engano
        self.assertEqual(rota.ferramentas, [])

    def test_carregar_sem_indexar_nao_varre_pastas(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            notas = base / "notas"
            notas.mkdir()
            (notas / "a.md").write_text("# Nota\nconteudo", encoding="utf-8")
            cfg = {"rag": {"ativo": True, "banco": str(base / "rag.db"), "pastas": [str(notas)]}}
            with mock.patch.object(rag_fts.IndiceRAG, "indexar") as m_idx:
                rag_fts.carregar(cfg, base, indexar=False)
                self.assertEqual(m_idx.call_count, 0)
                rag_fts.carregar(cfg, base)
                self.assertEqual(m_idx.call_count, 1)

    def test_indexacao_em_segundo_plano(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            notas = base / "notas"
            notas.mkdir()
            (notas / "a.md").write_text("# Piper\nvoz local rapida", encoding="utf-8")
            cfg = {"rag": {"ativo": True, "banco": str(base / "rag.db"), "pastas": [str(notas)]}}
            with mock.patch("builtins.print"):
                t = rag_fts.iniciar_indexacao(cfg, base, espera=lambda s: True)
                self.assertIsNotNone(t)
                t.join(5)
                self.assertFalse(t.is_alive())
            indice = rag_fts.carregar(cfg, base, indexar=False)
            self.assertIsNotNone(indice)
            achados = indice.buscar("piper")
            self.assertEqual(len(achados), 1)

    def test_wal_ligado(self):
        with tempfile.TemporaryDirectory() as tmp:
            banco = Path(tmp) / "x.db"
            rag_fts.IndiceRAG(banco)
            con = sqlite3.connect(banco)
            try:
                modo = con.execute("PRAGMA journal_mode").fetchone()[0]
            finally:
                con.close()
            self.assertEqual(modo, "wal")

    def test_cobertura_minima(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            notas = base / "notas"
            notas.mkdir()
            (notas / "piper.md").write_text("# Piper\nvoz local do piper rapida\n", encoding="utf-8")
            (notas / "outra.md").write_text("# Outra\nvoz de outra coisa\n", encoding="utf-8")
            idx = rag_fts.IndiceRAG(base / "rag.db")
            idx.indexar([notas])

            so_piper = idx.buscar("piper voz rapida")
            self.assertEqual([t.arquivo for t in so_piper], ["piper.md"])

            ambas = idx.buscar("piper voz rapida", min_cobertura=0.0)
            self.assertEqual({t.arquivo for t in ambas}, {"piper.md", "outra.md"})

    def test_ignorar_padrao(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            notas = base / "notas"
            (notas / "diario").mkdir(parents=True)
            (notas / "senhas.md").write_text("# Senhas\nsegredo um\n", encoding="utf-8")
            (notas / "diario" / "hoje.md").write_text("# Hoje\nsegredo dois\n", encoding="utf-8")
            (notas / "ok.md").write_text("# Ok\nsegredo publico\n", encoding="utf-8")
            idx = rag_fts.IndiceRAG(base / "rag.db")

            idx.indexar([notas], ignorar=("*senha*", "diario/*"))
            self.assertEqual([t.arquivo for t in idx.buscar("segredo", limite=5)], ["ok.md"])

            idx.indexar([notas], ignorar=())
            self.assertEqual(
                {t.arquivo for t in idx.buscar("segredo", limite=5)},
                {"senhas.md", "hoje.md", "ok.md"},
            )

            idx.indexar([notas], ignorar=("*senha*", "diario/*"))
            self.assertEqual([t.arquivo for t in idx.buscar("segredo", limite=5)], ["ok.md"])

    def test_consulta_so_com_stopwords_nao_retorna_ruido(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            notas = base / "notas"
            notas.mkdir()
            (notas / "a.md").write_text("# Notas\nEu anotei que isso funciona bem.\n", encoding="utf-8")
            idx = rag_fts.IndiceRAG(base / "rag.db")
            idx.indexar([notas])
            self.assertEqual(rag_fts._termos("O que eu anotei?"), [])
            self.assertEqual(idx.buscar("O que eu anotei?"), [])

    def test_busca_and_encontra_trecho_com_ambos_entre_muito_ruido(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            notas = base / "notas"
            notas.mkdir()
            # 30 trechos só com termo A, 80 só com termo B (passam de limite*10 = 30 no OR)
            for i in range(30):
                (notas / f"so_a_{i:02d}.md").write_text("# Xilofone\nxilofone\n", encoding="utf-8")
            for i in range(80):
                (notas / f"so_b_{i:02d}.md").write_text("# Partitura\npartitura\n", encoding="utf-8")
            # 1 trecho maior contendo ambos os termos
            encher = "texto generico de preenchimento " * 15
            (notas / "alvo.md").write_text(
                f"# Guia\n{encher}xilofone e partitura completa.\n", encoding="utf-8"
            )
            idx = rag_fts.IndiceRAG(base / "rag.db")
            idx.indexar([notas])
            achados = idx.buscar("xilofone partitura", limite=3, min_cobertura=1.0)
            self.assertEqual([t.arquivo for t in achados], ["alvo.md"])

    def test_ignorar_como_string_no_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            notas = base / "notas"
            notas.mkdir()
            (notas / "senhas.md").write_text("# Senhas\nsegredo um\n", encoding="utf-8")
            (notas / "ok.md").write_text("# Ok\nsegredo publico\n", encoding="utf-8")
            padroes = rag_fts.padroes_ignorar({"rag": {"ignorar": "*senha*"}})
            self.assertEqual(padroes, ("*senha*",))
            idx = rag_fts.IndiceRAG(base / "rag.db")
            idx.indexar([notas], ignorar=padroes)
            self.assertEqual([t.arquivo for t in idx.buscar("segredo", limite=5)], ["ok.md"])

    def test_eh_continuacao(self):
        ctx = ("Trechos encontrados: Resumo do que o Jarvis já faz hoje. "
               "Fase 1 do roadmap lista wake-word, mídia e clima.")
        for sim in ("Quais são esses itens?", "Quais são esses sete itens?",
                    "Me explica melhor isso", "Pode detalhar?", "E o resto?",
                    "me fala dessa fase", "o que tem nesse roadmap?",
                    "Me explica melhor esse roadmap da fase 1"):
            self.assertTrue(rag_fts.eh_continuacao(sim, ctx), sim)
        for nao in ("como está o tempo hoje?", "onde está meu celular",
                    "qual o primeiro presidente do brasil", "quais são as notícias de hoje",
                    "fala mais de futebol", "esse jogo de hoje foi bom?",
                    "me fala desse jogo de hoje", "esse filme é bom?",
                    "Me conta uma piada", ""):
            self.assertFalse(rag_fts.eh_continuacao(nao, ctx), nao)

    def test_rag_continua_so_em_acompanhamento_sem_forcar_nuvem(self):
        from jarvis_claps import cli as claps
        from test_sessao_fluxo import rodar_sessao
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            notas = base / "notas"
            notas.mkdir()
            (notas / "roadmap.md").write_text(
                "# Fase 1\nOs itens da fase 1 sao wake-word, midia e clima.\n",
                encoding="utf-8",
            )
            banco = base / "rag.db"
            rag_fts.IndiceRAG(banco).indexar([notas])
            cfg = copy.deepcopy(CFG)
            cfg["rag"].update({"ativo": True, "banco": str(banco), "pastas": [str(notas)],
                               "turnos_continuacao": 2})
            registro: list[dict] = []
            extras: list[str] = []
            aplicar_real = skills.aplicar_instrucao

            def capturar_extra(msgs, extra):
                extras.append(extra)
                return aplicar_real(msgs, extra)

            with mock.patch.object(claps.skills, "aplicar_instrucao", capturar_extra):
                rodar_sessao(
                    cfg,
                    [
                        "O que tem na fase 1 do roadmap?",
                        "Quais são esses itens?",
                        "Me conta uma piada",
                        "Me explica isso melhor",
                        "tchau",
                    ],
                    registro_kw=registro,
                )
            self.assertEqual(len(registro), 4)
            # 1) Busca inicial: injeta notas e marca motivo "rag"
            self.assertIn("rag", registro[0]["motivos"])
            self.assertIn("roadmap.md", extras[0])
            # 2) Acompanhamento: injeta notas, mas NÃO força nuvem (sem "rag" em motivos)
            self.assertNotIn("rag", registro[1]["motivos"])
            self.assertIn("roadmap.md", extras[1])
            # 3) Turno sem relação: sem notas, sem "rag" e limpa o contexto anterior
            self.assertNotIn("rag", registro[2]["motivos"])
            self.assertEqual(extras[2], "")
            # 4) Após mudar de assunto, anáfora não vaza notas antigas
            self.assertNotIn("rag", registro[3]["motivos"])
            self.assertEqual(extras[3], "")


if __name__ == "__main__":
    unittest.main()
