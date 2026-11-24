"""Testes do RAG local com SQLite FTS5 (rag_fts.py + integração com skills/sessão)."""

import copy
import sys
import tempfile
import unittest
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ferramentas  # noqa: E402
import rag_fts  # noqa: E402
import skills  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
