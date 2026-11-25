#!/usr/bin/env python3
"""RAG local com SQLite FTS5 sobre projetos, notas Markdown e (opcionalmente) vault do Obsidian.

Custo zero, sem dependências externas (usa sqlite3 da stdlib com FTS5 + BM25) e consumo
de RAM mínimo. Vetores ficam para depois, só se os evals mostrarem necessidade.

Privacidade:
- Nunca indexa arquivos sensíveis (.env, perfil.md, USER.md, vocabulario.txt, memoria.jsonl).
- Os trechos recuperados entram no prompt apenas no turno em que a consulta for sobre
  notas/projetos (e vão ao Gemini se [llm_nuvem] estiver ativo).

Uso pela linha de comando:
    .venv/bin/python -I rag_fts.py --indexar
    .venv/bin/python -I rag_fts.py --buscar "como funciona o roteador de skills"
"""

from __future__ import annotations

import argparse
import fnmatch
import math
import os
import re
import sqlite3
import sys
import threading
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

PASTA = Path(__file__).resolve().parent
if str(PASTA) not in sys.path:
    sys.path.insert(0, str(PASTA))

from sessao import STOPWORDS, normalizar  # noqa: E402

EXTENSOES_PADRAO = (".md", ".txt")
PASTAS_IGNORADAS = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".playwright-mcp",
    "voices", "debug_audio", ".chrome-tela", ".obsidian", "graphify-out",
})
ARQUIVOS_PROIBIDOS = frozenset({
    ".env", "perfil.md", "user.md", "vocabulario.txt", "memoria.jsonl",
})
MAX_TAMANHO_ARQUIVO = 512 * 1024  # 512 KB por nota
MAX_TRECHO_CHARS = 700

_STOPWORDS = STOPWORDS | {  # mais as muletas de quem pede uma busca nas notas
    "fala", "fale", "diz", "diga", "olha", "ve", "veja", "busca", "buscar", "procura",
    "procurar", "nota", "notas", "anotei", "anotacao", "anotacoes", "documento",
    "documentos", "arquivo", "arquivos",
}


@dataclass(frozen=True)
class Trecho:
    arquivo: str
    titulo: str
    texto: str
    score: float


def fatiar_markdown(texto: str, titulo_padrao: str,
                    max_chars: int = MAX_TRECHO_CHARS) -> list[tuple[str, str]]:
    """Divide um texto Markdown em (titulo_secao, trecho) respeitando cabeçalhos e parágrafos."""
    blocos: list[tuple[str, str]] = []
    titulo = titulo_padrao
    atual: list[str] = []

    def descarregar() -> None:
        if not atual:
            return
        bruto = "\n".join(atual).strip()
        atual.clear()
        if not bruto:
            return
        # Se a seção for grande, quebra por parágrafos em blocos <= max_chars.
        buf = ""
        for paragrafo in re.split(r"\n\s*\n", bruto):
            p = re.sub(r"\s+", " ", paragrafo).strip()
            if not p:
                continue
            if len(p) > max_chars:
                if buf:
                    blocos.append((titulo, buf))
                    buf = ""
                for i in range(0, len(p), max_chars):
                    blocos.append((titulo, p[i:i + max_chars].strip()))
            elif buf and len(buf) + 1 + len(p) > max_chars:
                blocos.append((titulo, buf))
                buf = p
            else:
                buf = f"{buf} {p}".strip() if buf else p
        if buf:
            blocos.append((titulo, buf))

    for linha in texto.splitlines():
        m = re.match(r"^\s*#{1,4}\s+(.+?)\s*#*\s*$", linha)
        if m:
            descarregar()
            titulo = m.group(1).strip()
        else:
            atual.append(linha)
    descarregar()
    return blocos


def padroes_ignorar(cfg: dict) -> tuple[str, ...]:
    bruto = cfg.get("rag", {}).get("ignorar", [])
    if isinstance(bruto, str):
        bruto = [bruto]
    return tuple(str(p).lower() for p in bruto if str(p).strip())


def _ignorado(p: Path, origem: Path, padroes: tuple[str, ...]) -> bool:
    if not padroes:
        return False
    nome = p.name.lower()
    try:
        rel = p.relative_to(origem).as_posix().lower()
    except ValueError:
        rel = nome
    return any(fnmatch.fnmatch(nome, pd) or fnmatch.fnmatch(rel, pd) for pd in padroes)


def _coletar_arquivos(origens: list[Path],
                      extensoes: tuple[str, ...] = EXTENSOES_PADRAO,
                      ignorar: tuple[str, ...] = ()) -> list[Path]:
    achados: list[Path] = []
    vistos: set[Path] = set()
    for origem in origens:
        if not origem.exists():
            continue
        if origem.is_file():
            candidatos = [origem]
        else:
            candidatos = []
            for raiz, dirs, arqs in os.walk(origem):
                dirs[:] = sorted(d for d in dirs if d not in PASTAS_IGNORADAS)
                for nome in sorted(arqs):
                    candidatos.append(Path(raiz) / nome)
        for p in candidatos:
            if p.name.lower() in ARQUIVOS_PROIBIDOS:
                continue
            if _ignorado(p, origem, ignorar):
                continue
            if p.suffix.lower() not in extensoes:
                continue
            try:
                res = p.resolve()
                if res in vistos or res.stat().st_size > MAX_TAMANHO_ARQUIVO:
                    continue
            except OSError:
                continue
            vistos.add(res)
            achados.append(res)
    return achados


def _termos(consulta: str) -> list[str]:
    """Termos relevantes da consulta (sem stopwords), na ordem, sem repetição, até 12."""
    termos = [t for t in normalizar(consulta).split() if len(t) >= 2 and t not in _STOPWORDS]
    return list(dict.fromkeys(termos))[:12]


def _query_fts(consulta: str) -> str:
    """Converte frase livre em consulta FTS5 segura (OR entre termos relevantes)."""
    termos = _termos(consulta)
    return " OR ".join(f'"{t}"' for t in termos) if termos else ""


def _palavras(texto: str) -> set[str]:
    # Mesmo corte do tokenizer unicode61: "_" e pontuação separam palavras.
    return set(re.findall(r"[^\W_]+", normalizar(texto)))


class IndiceRAG:
    """Índice SQLite FTS5 incremental (BM25) para notas e documentos locais."""

    def __init__(self, caminho_banco: Path):
        self.caminho = Path(caminho_banco)
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _conectar(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.caminho, timeout=5.0)
        con.row_factory = sqlite3.Row
        return con

    def _init_schema(self) -> None:
        con = self._conectar()
        try:
            con.execute("PRAGMA journal_mode=WAL")
        finally:
            con.close()
        with self._conectar() as con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS arquivos (
                    caminho TEXT PRIMARY KEY,
                    mtime REAL NOT NULL,
                    tamanho INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trechos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    caminho TEXT NOT NULL,
                    titulo TEXT NOT NULL,
                    texto TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS trechos_fts USING fts5(
                    titulo, texto,
                    content='trechos',
                    content_rowid='id',
                    tokenize='unicode61 remove_diacritics 2'
                );
                CREATE TRIGGER IF NOT EXISTS trechos_ai AFTER INSERT ON trechos BEGIN
                    INSERT INTO trechos_fts(rowid, titulo, texto)
                    VALUES (new.id, new.titulo, new.texto);
                END;
                CREATE TRIGGER IF NOT EXISTS trechos_ad AFTER DELETE ON trechos BEGIN
                    INSERT INTO trechos_fts(trechos_fts, rowid, titulo, texto)
                    VALUES ('delete', old.id, old.titulo, old.texto);
                END;
            """)
        try:
            os.chmod(self.caminho, 0o600)
        except OSError:
            pass

    def indexar(self, origens: list[Path],
                extensoes: tuple[str, ...] = EXTENSOES_PADRAO,
                ignorar: tuple[str, ...] = ()) -> dict[str, int]:
        """Indexa incrementalmente: só relê arquivos novos ou modificados e limpa removidos."""
        arquivos = _coletar_arquivos(origens, extensoes, ignorar)
        ativos = {str(p): p for p in arquivos}
        stats = {"indexados": 0, "inalterados": 0, "removidos": 0, "trechos": 0}

        with self._conectar() as con:
            existentes = {
                row["caminho"]: (row["mtime"], row["tamanho"])
                for row in con.execute("SELECT caminho, mtime, tamanho FROM arquivos")
            }
            for caminho in set(existentes) - set(ativos):
                con.execute("DELETE FROM trechos WHERE caminho = ?", (caminho,))
                con.execute("DELETE FROM arquivos WHERE caminho = ?", (caminho,))
                stats["removidos"] += 1

            for caminho, path in ativos.items():
                try:
                    st = path.stat()
                except OSError:
                    continue
                if existentes.get(caminho) == (st.st_mtime, st.st_size):
                    stats["inalterados"] += 1
                    continue
                try:
                    conteudo = path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                con.execute("DELETE FROM trechos WHERE caminho = ?", (caminho,))
                blocos = fatiar_markdown(conteudo, path.stem)
                if blocos:
                    con.executemany(
                        "INSERT INTO trechos (caminho, titulo, texto) VALUES (?, ?, ?)",
                        [(caminho, tit, txt) for tit, txt in blocos],
                    )
                con.execute(
                    "INSERT OR REPLACE INTO arquivos (caminho, mtime, tamanho) VALUES (?, ?, ?)",
                    (caminho, st.st_mtime, st.st_size),
                )
                stats["indexados"] += 1
            stats["trechos"] = con.execute("SELECT COUNT(*) FROM trechos").fetchone()[0]
        return stats

    def buscar(self, consulta: str, limite: int = 3,
               min_cobertura: float = 0.5) -> list[Trecho]:
        """Busca BM25 no FTS5 (título peso 2x, corpo 1x). Tenta primeiro AND entre os termos;
        para completar até `limite` (ou se vazia), cai no OR filtrando por `min_cobertura`."""
        termos = _termos(consulta)
        if not termos or limite <= 0:
            return []
        minimo = max(1, math.ceil(len(termos) * max(0.0, min(1.0, min_cobertura))))
        sql = """
            SELECT t.id, t.caminho, t.titulo, t.texto,
                   bm25(trechos_fts, 2.0, 1.0) AS score
            FROM trechos_fts
            JOIN trechos t ON t.id = trechos_fts.rowid
            WHERE trechos_fts MATCH ?
            ORDER BY score
            LIMIT ?
        """
        rows: list[sqlite3.Row] = []
        vistos: set[int] = set()
        with self._conectar() as con:
            try:
                if len(termos) > 1:
                    q_and = " AND ".join(f'"{t}"' for t in termos)
                    for r in con.execute(sql, (q_and, int(limite))).fetchall():
                        rows.append(r)
                        vistos.add(r["id"])
                if len(rows) < limite and (not rows or minimo < len(termos)):
                    q_or = " OR ".join(f'"{t}"' for t in termos)
                    for r in con.execute(sql, (q_or, int(limite) * 10)).fetchall():
                        if r["id"] not in vistos:
                            rows.append(r)
                            vistos.add(r["id"])
            except sqlite3.OperationalError:
                return []
        achados: list[Trecho] = []
        alvo = set(termos)
        for r in rows:
            if len(alvo & _palavras(f"{r['titulo']} {r['texto']}")) < minimo:
                continue
            achados.append(Trecho(arquivo=Path(r["caminho"]).name, titulo=r["titulo"],
                                  texto=r["texto"], score=float(r["score"])))
            if len(achados) == limite:
                break
        return achados

    def total_trechos(self) -> int:
        with self._conectar() as con:
            return int(con.execute("SELECT COUNT(*) FROM trechos").fetchone()[0])


def resolver_pastas(cfg: dict, pasta_base: Path) -> list[Path]:
    pastas = cfg.get("rag", {}).get("pastas", [])
    resultado: list[Path] = []
    for item in pastas:
        p = Path(str(item)).expanduser()
        resultado.append(p if p.is_absolute() else pasta_base / p)
    return resultado


def carregar(cfg: dict, pasta_base: Path, indexar: bool = True) -> IndiceRAG | None:
    """Abre o índice se [rag] ativo = true (senão None); com `indexar`, atualiza antes."""
    r = cfg.get("rag", {})
    if not r.get("ativo", False):
        return None
    banco = Path(r.get("banco", "rag.db")).expanduser()
    caminho = banco if banco.is_absolute() else pasta_base / banco
    indice = IndiceRAG(caminho)
    origens = resolver_pastas(cfg, pasta_base)
    if indexar and origens:
        indice.indexar(origens, ignorar=padroes_ignorar(cfg))
    return indice


def iniciar_indexacao(cfg: dict, pasta_base: Path,
                      espera: Callable[[float], bool] | None = None) -> threading.Thread | None:
    """Indexa em segundo plano: uma vez ao iniciar e depois a cada [rag] reindexar_min.
    `espera(segundos)` devolve True para parar (o padrão nunca para; a thread é daemon)."""
    r = cfg.get("rag", {})
    if not r.get("ativo", False):
        return None
    origens = resolver_pastas(cfg, pasta_base)
    if not origens:
        return None
    intervalo = max(1.0, float(r.get("reindexar_min", 10))) * 60
    esperar = espera or threading.Event().wait

    def rodar() -> None:
        try:
            indice = carregar(cfg, pasta_base, indexar=False)
        except (OSError, sqlite3.Error) as e:
            print(f"  ⚠ RAG: não abriu o índice: {e}")
            return
        while True:
            try:
                st = indice.indexar(origens, ignorar=padroes_ignorar(cfg))
                if st["indexados"] or st["removidos"]:
                    print(f"  RAG: {st['indexados']} indexado(s), {st['removidos']} removido(s)")
            except (OSError, sqlite3.Error) as e:
                print(f"  ⚠ RAG: indexação falhou: {e}")
            if esperar(intervalo):
                return

    t = threading.Thread(target=rodar, name="rag-indexar", daemon=True)
    t.start()
    return t


_ANAFORA_DIRETA = frozenset({
    "isso", "disso", "nisso", "isto", "aquilo",
    "eles", "elas", "deles", "delas", "nele", "nela", "neles", "nelas",
    "detalha", "detalhe", "detalhar",
})
_DETERMINANTES = frozenset({
    "esse", "essa", "esses", "essas",
    "desse", "dessa", "desses", "dessas",
    "nesse", "nessa", "nesses", "nessas",
    "aquele", "aquela", "aqueles", "aquelas",
    "daquele", "daquela", "daqueles", "daquelas",
    "naquele", "naquela", "naqueles", "naquelas",
})
_FRASES_CONTINUACAO = (
    "mais sobre isso", "fala mais disso", "explica melhor", "como assim", "e o resto",
)
_SUBSTANTIVOS_GENERICOS = frozenset({
    "item", "itens", "ponto", "pontos", "parte", "partes", "coisa", "coisas",
    "lista", "assunto", "tema", "topico", "topicos", "passo", "passos",
    "bloco", "blocos", "ideia", "ideias", "detalhe", "detalhes",
})
# Palavras genéricas comuns em qualquer nota (ex.: "hoje", "bom") que não provam mesmo assunto.
_PALAVRAS_COMUNS_CONT = frozenset({
    "hoje", "ontem", "amanha", "agora", "depois", "antes", "ainda", "sempre",
    "nunca", "aqui", "ali", "bom", "boa", "bem", "mal", "ruim", "melhor", "pior",
    "muito", "muita", "pouco", "mais", "menos", "tudo", "nada", "todo", "toda",
    "todos", "todas", "pode", "vai", "faz", "fazer", "ter", "dar", "ver", "dia",
    "vez", "tempo", "forma", "jeito", "modo", "uso", "usar", "usando",
})
MAX_PALAVRAS_CONTINUACAO = 5


def eh_continuacao(texto: str, contexto_anterior: str = "") -> bool:
    """True se `texto` parece acompanhamento anafórico do turno anterior.

    Exige pista anafórica (pronome/frase) e que a fala seja curta (até 5 palavras,
    sem substantivo novo fora do contexto) ou compartilhe termo relevante com
    `contexto_anterior`.
    """
    norm = normalizar(texto)
    if not norm:
        return False
    lista = norm.split()
    palavras = set(lista)
    tem_direta = bool(palavras & _ANAFORA_DIRETA) or any(f in norm for f in _FRASES_CONTINUACAO)
    tem_det = bool(palavras & _DETERMINANTES)
    if not tem_direta and not tem_det:
        return False
    ignorar = _STOPWORDS | _PALAVRAS_COMUNS_CONT
    termos_ctx = _palavras(contexto_anterior) - ignorar if contexto_anterior else set()
    termos_fala = {t for t in _termos(texto)
                   if t not in _ANAFORA_DIRETA and t not in _DETERMINANTES
                   and t not in _PALAVRAS_COMUNS_CONT}
    if termos_ctx and (termos_fala & termos_ctx):
        return True
    if len(lista) > MAX_PALAVRAS_CONTINUACAO:
        return False
    if tem_direta:
        return True
    return bool(termos_fala & _SUBSTANTIVOS_GENERICOS)


def formatar_contexto(trechos: list[Trecho], max_chars: int = 1200) -> str:
    """Monta um bloco compacto de trechos recuperados para injetar só neste turno."""
    if not trechos:
        return ""
    cabecalho = (
        "Trechos encontrados nas notas e projetos locais do senhor "
        "(use apenas se responderem à pergunta; nunca invente o que não estiver aqui):"
    )
    linhas = [cabecalho]
    usado = len(cabecalho)
    for t in trechos:
        recorte = t.texto[:380].strip()
        linha = f"- [{t.arquivo} — {t.titulo}] {recorte}"
        if usado + len(linha) + 1 > max_chars and len(linhas) > 1:
            break
        linhas.append(linha)
        usado += len(linha) + 1
    return "\n".join(linhas)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Índice RAG local com SQLite FTS5 do Jarvis.")
    ap.add_argument("--config", type=Path, default=PASTA / "config.toml")
    ap.add_argument("--indexar", action="store_true", help="Reindexa as pastas de [rag].")
    ap.add_argument("--buscar", metavar="CONSULTA", help="Busca trechos no índice FTS5.")
    ap.add_argument("--limite", type=int, default=3)
    args = ap.parse_args(argv)

    cfg = tomllib.loads(args.config.read_text(encoding="utf-8"))
    r = cfg.get("rag", {})
    banco = Path(r.get("banco", "rag.db")).expanduser()
    caminho = banco if banco.is_absolute() else PASTA / banco
    indice = IndiceRAG(caminho)

    if args.indexar or not args.buscar:
        stats = indice.indexar(resolver_pastas(cfg, PASTA), ignorar=padroes_ignorar(cfg))
        print(f"RAG FTS5 ({caminho.name}): {stats['indexados']} indexados, "
              f"{stats['inalterados']} inalterados, {stats['removidos']} removidos "
              f"({stats['trechos']} trechos no total)")
    if args.buscar:
        achados = indice.buscar(args.buscar, limite=args.limite)
        if not achados:
            print("Nenhum trecho encontrado.")
            return 0
        for i, t in enumerate(achados, 1):
            print(f"{i}. [{t.arquivo} — {t.titulo}] (score {t.score:.2f})\n   {t.texto[:240]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
