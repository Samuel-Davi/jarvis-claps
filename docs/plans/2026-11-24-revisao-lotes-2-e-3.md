# Plano: revisão e9600ae..f988122 — lotes 2 (robustez) e 3 (estrutura)

Escrito em 2026-11-24 para um agente **sem histórico**. Cada tarefa traz arquivos, código, testes e critério de conclusão.
Os trechos de código são ancorados pelo **nome da função ou por um texto exato**, não por número de linha (as linhas mudam).

## Por que este plano existe

O `jarvis-claps` (ativador por palmas e voz para o OpenJarvis local) recebeu 6 commits do Antigravity:
evals, memória persistente `memoria_fatos.py`, roteador `skills.py`, MCP de voz `mcp_voz.py`, RAG `rag_fts.py` e cota da nuvem em `llm_nuvem.py`.
Uma revisão encontrou bugs e pontos frágeis. O **lote 1** (bugs graves) já foi corrigido e está **aplicado na pasta, sem commit**.
Ele incluiu o `tests/test_lote1_bugs.py`, `mcp_voz.TRAVA_FALA`, `sessao.STOPWORDS`, `memoria_fatos.ocupa_fala_inteira` e `llm_nuvem.arquivo_cota`.
Este plano cobre o que sobrou.

---

## 0. Regras gerais (valem para todas as tarefas)

Vêm do `CLAUDE.md` do projeto e são obrigatórias:

1. **Responda em português.** Não invente: cite o arquivo e a função, ou diga "não encontrei".
2. **O serviço systemd `jarvis-claps` roda desta pasta.** Não edite a pasta real direto. Trabalhe numa cópia no seu scratchpad:
   ```bash
   REPO=/home/samuel/Desktop/myarchives/studies/github/jarvis/jarvis-claps
   COPIA=<seu scratchpad>/copia
   rm -rf "$COPIA" && mkdir -p "$COPIA"
   # arquivos versionados + novos não ignorados (inclui o lote 1 sem commit; NÃO copia .env, memoria.jsonl etc.)
   cd "$REPO" && git ls-files -co --exclude-standard -z | tar --null -T - -cf - | tar -xf - -C "$COPIA"
   cd "$COPIA" && git init -q && git add -A && git -c user.name=x -c user.email=x@x commit -qm base
   ```
   (O `git init` é só na cópia do scratchpad, para gerar o patch. Nunca faça `git add` nem commit no `$REPO`.)
3. **Testes** (não há pytest instalado), rodados de dentro da cópia:
   ```bash
   cd "$COPIA" && $REPO/.venv/bin/python -B -m unittest discover -s tests -q
   cd "$COPIA" && $REPO/.venv/bin/python -B evals/eval_roteador.py
   ```
   Linha de base antes deste plano: **197 testes OK (1 pulado)** e **roteador 77/77**. Nenhuma tarefa pode baixar esses números.
4. **Nunca** use o microfone real nem abra o Chrome. Em todo teste que passe por `[comandos]` ou `[pesquisa]`, ponha `cmd = ["true"]`.
   Use `tests/microfone_falso.py` e o helper `rodar_sessao` de `tests/test_sessao_fluxo.py`. Use pastas temporárias para memória, cota e RAG.
5. Não instale nada nem baixe modelos. Meça o disco (`df -h /`) antes e depois e pare se passar de 90%. Não altere `~/.openjarvis`.
6. Não imprima o conteúdo de `memoria.jsonl`, `perfil.md`, `vocabulario.txt`, `.env`, tokens ou chaves.
7. Não reinicie nem ligue os serviços (`jarvis-claps`, `jarvis-api`) sem perguntar.
8. **Ao fim de cada lote:**
   - Gere `git -C "$COPIA" diff > <scratchpad>/loteN.patch`, mostre o diff **completo** ao usuário e pergunte se pode aplicar.
   - Só com um "sim", aplique com `cd $REPO && git apply --check <patch> && git apply <patch>` e rode os testes de novo na pasta real.
   - Atualize `.context/session.md` (no máximo 20 linhas: feito, pendente, próximo passo exato, bloqueios; sem dados pessoais).
9. Uma tarefa só está concluída quando a suíte inteira passa, além dos testes novos dela.

---

## Progresso

- [x] **Tarefa 1** — o stdout do MCP serve só ao JSON-RPC
- [x] **Tarefa 2** — o RAG indexa fora da sessão (sem atrasar a saudação)
- [x] **Tarefa 3** — o RAG exige cobertura mínima e aceita padrões a ignorar
- [x] **Tarefa 4** — o RAG não depende das ferramentas, e o modo econômico usa motivos explícitos
- [x] **Tarefa 5** — 429 com `retryDelay`, cota diária e o dia do Pacífico
- [x] **Tarefa 6** — confirmação de memória fora de `executar_sessao`, e "para" cancela a pendência
- [x] **Tarefa 7** — o log não leva o conteúdo dos fatos
- [x] **Tarefa 8** — `prioridade = "urgente"` no MCP de voz

---

## LOTE 2 — robustez (tarefas 1 a 5, nesta ordem)

### [x] Tarefa 1 — o stdout do MCP serve só ao JSON-RPC

**Problema.** No modo stdio, `mcp_voz.py` responde ao Claude Code pelo stdout.
Quando o serviço está parado, `FaladorMCP._falar_direto` importa `claps` e cria `claps.Voz(cfg)`.
Qualquer `print` desse código, e o `pw-play` (criado com `subprocess.Popen` em `claps.Voz._tocar`, que herda o fd 1), escreve no mesmo stdout e corrompe o protocolo.

**Arquivo:** `mcp_voz.py`.

**Mudança:**
1. Acrescente `import os` aos imports.
2. Crie a função logo antes de `def rodar_mcp`:
   ```python
   def _canal_protocolo():
       """Separa o canal do JSON-RPC de qualquer outra saída.

       Duplica o fd 1 (o stdout que o cliente MCP lê) só para o protocolo e aponta o fd 1 e
       o sys.stdout para o stderr: print() e subprocessos (pw-play) passam a escrever no
       stderr e não corrompem as respostas."""
       sys.stdout.flush()
       fd = os.dup(1)
       os.dup2(2, 1)
       sys.stdout = sys.stderr
       return os.fdopen(fd, "w", encoding="utf-8", buffering=1)
   ```
3. Em `rodar_mcp`, troque `out = saida or sys.stdout` por:
   ```python
   out = saida if saida is not None else _canal_protocolo()
   ```
   O `main()` não muda: `--status` e `--falar` continuam imprimindo no stdout normal, porque não passam por `rodar_mcp`.

**Teste** (acrescente em `tests/test_mcp_voz.py`, com `import subprocess` se ainda não houver):
```python
class TestCanalProtocolo(unittest.TestCase):
    def test_print_e_subprocesso_vao_para_o_stderr(self):
        codigo = (
            "import os, sys; sys.path.insert(0, %r); import mcp_voz; "
            "canal = mcp_voz._canal_protocolo(); print('lixo-print'); "
            "os.system('echo lixo-sub'); canal.write('{\"ok\": 1}\\n'); canal.flush()"
        ) % str(PASTA)
        r = subprocess.run([sys.executable, "-I", "-c", codigo],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout, '{"ok": 1}\n')
        self.assertIn("lixo-print", r.stderr)
        self.assertIn("lixo-sub", r.stderr)
```
(`import mcp_voz` não carrega `claps` nem áudio; o teste não fala nada.)

**Concluída quando:** o teste novo e os testes já existentes de `tests/test_mcp_voz.py` passam. O teste existente de `rodar_mcp`, que passa `saida=StringIO`, continua funcionando.

---

### [x] Tarefa 2 — o RAG indexa fora da sessão (sem atrasar a saudação)

**Problema.** `executar_sessao` (em `claps.py`) chama `rag_fts.carregar(cfg, PASTA)`, que roda `IndiceRAG.indexar`, ou seja, um `os.walk` em todas as pastas de `[rag] pastas`.
Isso acontece de forma síncrona a cada sessão, antes da saudação. Com um vault do Obsidian, a abertura da sessão fica lenta.

**Arquivos:** `rag_fts.py`, `claps.py`, `config.toml`, `tests/test_rag_fts.py`.

**Mudanças em `rag_fts.py`:**
1. Imports: acrescente `import threading` e `from collections.abc import Callable`.
2. Em `IndiceRAG._init_schema`, antes do `with self._conectar() as con:` que roda o `executescript`, ligue o WAL. Assim a indexação em segundo plano não bloqueia a leitura da sessão:
   ```python
   con = self._conectar()
   try:
       con.execute("PRAGMA journal_mode=WAL")
   finally:
       con.close()
   ```
   O `.gitignore` já tem `rag.db-*`, que cobre `rag.db-wal` e `rag.db-shm`. Confira.
3. Mude a assinatura e o corpo de `carregar`:
   ```python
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
           indice.indexar(origens)
       return indice
   ```
   Se a Tarefa 3 já estiver feita, mantenha o argumento `ignorar=` que ela acrescenta em `indexar`.
4. Crie, logo após `carregar`:
   ```python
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
                   st = indice.indexar(origens)
                   if st["indexados"] or st["removidos"]:
                       print(f"  RAG: {st['indexados']} indexado(s), {st['removidos']} removido(s)")
               except (OSError, sqlite3.Error) as e:
                   print(f"  ⚠ RAG: indexação falhou: {e}")
               if esperar(intervalo):
                   return

       t = threading.Thread(target=rodar, name="rag-indexar", daemon=True)
       t.start()
       return t
   ```
   (Imprime só contagens, nunca nomes de arquivos nem trechos.)

**Mudanças em `claps.py`:**
1. Acrescente `import sqlite3` junto dos imports da stdlib.
2. Em `executar_sessao`, troque:
   ```python
   try:
       indice_rag = rag_fts.carregar(cfg, PASTA)
   except OSError as e:
   ```
   por:
   ```python
   try:
       indice_rag = rag_fts.carregar(cfg, PASTA, indexar=False)  # a thread de main() indexa
   except (OSError, sqlite3.Error) as e:
   ```
3. Em `main()`, logo depois do bloco que termina em `print("  Routinely: ligado (atualiza em segundo plano)")`, acrescente:
   ```python
   if rag_fts.iniciar_indexacao(cfg, PASTA) is not None:
       print("  RAG: indexação em segundo plano")
   ```

**Mudança em `config.toml`, seção `[rag]`:** acrescente a linha
`reindexar_min = 10            # reindexa as pastas em segundo plano a cada N minutos`.

**Testes** (em `tests/test_rag_fts.py`, com `tempfile`, `threading` e `unittest.mock`):
- `test_carregar_sem_indexar_nao_varre_pastas`: com `mock.patch.object(rag_fts.IndiceRAG, "indexar")` e um cfg de RAG ativo apontando para uma pasta temporária com 1 `.md`, `carregar(cfg, tmp, indexar=False)` não chama `indexar` e `carregar(cfg, tmp)` chama uma vez.
- `test_indexacao_em_segundo_plano`: crie `tmp/notas/a.md` com "# Piper\nvoz local rapida". Use um cfg com `{"rag": {"ativo": True, "banco": str(tmp/"rag.db"), "pastas": [str(tmp/"notas")]}}`.
  Chame `t = rag_fts.iniciar_indexacao(cfg, tmp, espera=lambda s: True)`, depois `t.join(5)`.
  Confira que `rag_fts.carregar(cfg, tmp, indexar=False).buscar("piper")` devolve 1 trecho.
- `test_wal_ligado`: depois de `IndiceRAG(tmp/"x.db")`, `sqlite3.connect(tmp/"x.db").execute("PRAGMA journal_mode").fetchone()[0] == "wal"`.

**Concluída quando:** os 3 testes novos passam, a suíte toda passa e `grep -n "rag_fts.carregar" claps.py` mostra só a chamada com `indexar=False`.

---

### [x] Tarefa 3 — o RAG exige cobertura mínima e aceita padrões a ignorar

**Problema.**
- (a) `IndiceRAG.buscar` monta um `OR` de termos. Um único termo fraco já injeta até 3 trechos no prompt do 4B, o que vira ruído.
- (b) A privacidade depende só de `ARQUIVOS_PROIBIDOS`, por nome exato. Para um vault com notas pessoais, falta um jeito de excluir por padrão (ex.: `*senha*`, `diario/*`).

**Arquivos:** `rag_fts.py`, `claps.py`, `config.toml`, `tests/test_rag_fts.py`.

**Mudanças em `rag_fts.py`:**
1. Imports: acrescente `import fnmatch` e `import math`.
2. Separe a extração de termos e reescreva `_query_fts`:
   ```python
   def _termos(consulta: str) -> list[str]:
       """Termos relevantes da consulta (sem stopwords), na ordem, sem repetição, até 12."""
       todos = [t for t in normalizar(consulta).split() if len(t) >= 2]
       termos = [t for t in todos if t not in _STOPWORDS] or todos
       return list(dict.fromkeys(termos))[:12]


   def _query_fts(consulta: str) -> str:
       """Converte frase livre em consulta FTS5 segura (OR entre termos relevantes)."""
       termos = _termos(consulta)
       return " OR ".join(f'"{t}"' for t in termos) if termos else ""


   def _palavras(texto: str) -> set[str]:
       # Mesmo corte do tokenizer unicode61: "_" e pontuação separam palavras.
       return set(re.findall(r"[^\W_]+", normalizar(texto)))
   ```
3. Substitua `IndiceRAG.buscar` inteiro por:
   ```python
   def buscar(self, consulta: str, limite: int = 3,
              min_cobertura: float = 0.5) -> list[Trecho]:
       """Busca BM25 no FTS5 (título peso 2x, corpo 1x). Só devolve trechos que contenham
       pelo menos `min_cobertura` dos termos da consulta (mínimo 1)."""
       termos = _termos(consulta)
       if not termos or limite <= 0:
           return []
       q = " OR ".join(f'"{t}"' for t in termos)
       minimo = max(1, math.ceil(len(termos) * max(0.0, min(1.0, min_cobertura))))
       with self._conectar() as con:
           try:
               rows = con.execute(
                   """
                   SELECT t.caminho, t.titulo, t.texto,
                          bm25(trechos_fts, 2.0, 1.0) AS score
                   FROM trechos_fts
                   JOIN trechos t ON t.id = trechos_fts.rowid
                   WHERE trechos_fts MATCH ?
                   ORDER BY score
                   LIMIT ?
                   """,
                   (q, int(limite) * 4),
               ).fetchall()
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
   ```
4. Acrescente os padrões de exclusão:
   ```python
   def padroes_ignorar(cfg: dict) -> tuple[str, ...]:
       return tuple(str(p).lower() for p in cfg.get("rag", {}).get("ignorar", []) if str(p).strip())


   def _ignorado(p: Path, origem: Path, padroes: tuple[str, ...]) -> bool:
       if not padroes:
           return False
       nome = p.name.lower()
       try:
           rel = p.relative_to(origem).as_posix().lower()
       except ValueError:
           rel = nome
       return any(fnmatch.fnmatch(nome, pd) or fnmatch.fnmatch(rel, pd) for pd in padroes)
   ```
   - Em `_coletar_arquivos`, acrescente o parâmetro `ignorar: tuple[str, ...] = ()`. Dentro de `for p in candidatos:`, logo após o teste de `ARQUIVOS_PROIBIDOS`, coloque `if _ignorado(p, origem, ignorar): continue`.
   - Em `IndiceRAG.indexar`, acrescente o parâmetro `ignorar: tuple[str, ...] = ()` e passe para `_coletar_arquivos(origens, extensoes, ignorar)`.
   - Arquivos que passarem a ser ignorados somem do índice sozinhos, porque `indexar` já remove o que não está em `ativos`.
   - Em `carregar`, use `indice.indexar(origens, ignorar=padroes_ignorar(cfg))`. Em `iniciar_indexacao` (Tarefa 2), use `indice.indexar(origens, ignorar=padroes_ignorar(cfg))`. No `main()` do `rag_fts.py`, use `indice.indexar(resolver_pastas(cfg, PASTA), ignorar=padroes_ignorar(cfg))`.

**Mudança em `claps.py` (`executar_sessao`):**
- Ao lado de `max_chars_rag = ...`, acrescente `min_cobertura_rag = float(cfg.get("rag", {}).get("min_cobertura", 0.5))`.
- Na chamada `indice_rag.buscar(pergunta, limite=max_trechos_rag)`, acrescente `min_cobertura=min_cobertura_rag`.

**Mudança em `config.toml`, seção `[rag]`:**
```toml
min_cobertura = 0.5           # fração mínima dos termos da pergunta que o trecho precisa ter
ignorar = []                  # padrões fnmatch (nome ou caminho relativo), ex.: ["*senha*", "diario/*"]
```

**Testes** (em `tests/test_rag_fts.py`):
- `test_cobertura_minima`: indexe 2 notas, "# Piper\nvoz local do piper rapida" e "# Outra\nvoz de outra coisa".
  `buscar("piper voz rapida")` deve devolver só a primeira. `buscar("piper voz rapida", min_cobertura=0.0)` aceita as duas (mínimo 1 termo).
- `test_ignorar_padrao`: crie `notas/senhas.md` e `notas/diario/hoje.md`, ambos com a palavra "segredo", e `notas/ok.md` com "segredo publico".
  Com `ignorar=("*senha*", "diario/*")`, `buscar("segredo")` devolve só `ok.md`.
  Indexe de novo com `ignorar=()` e confirme que os 3 aparecem (`limite=5`). Depois, de volta com os padrões, eles somem outra vez.
- Os testes existentes de `tests/test_rag_fts.py` continuam passando. Se algum depender de um casamento fraco, mostre ao usuário em vez de afrouxar o teste.

**Concluída quando:** os testes novos e a suíte passam. `python -I rag_fts.py --buscar "roteador de skills"` na cópia devolve trechos (é só leitura das notas do próprio repo; pode rodar).

---

### [x] Tarefa 4 — o RAG não depende das ferramentas, e o modo econômico usa motivos explícitos

**Depende da Tarefa 3** (argumento `min_cobertura`). Se ela não foi feita, omita esse argumento.

**Problema.**
- (a) Em `executar_sessao`, o roteamento de skills e o RAG só rodam dentro de `if tools:`. Com `[ferramentas]` desligado, não há RAG.
- (b) `llm_nuvem.Gemini.deve_usar` no modo `economico` decide procurando textos mágicos no prompt: `"Trechos encontrados nas notas"` (de `rag_fts.formatar_contexto`) e `"Agenda completa de "` (de `routinely.lista_completa`). É um contrato frágil entre 3 módulos.
  Além disso, `trocas >= 3` e o marcador da agenda ficam no histórico a sessão inteira, então depois de 3 trocas tudo vai para a nuvem.

**Arquivos:** `skills.py`, `llm_nuvem.py`, `claps.py`, `config.toml`, `tests/test_skills.py`, `tests/test_llm_nuvem.py`, `tests/test_sessao_fluxo.py`, `tests/test_interrupcao.py`.

**Mudanças em `skills.py`, função `rotear`:**
- Troque o começo:
  ```python
  lista = list(todas_ferramentas or [])
  if not lista or not ativo(cfg):
      return RotaSkill(skills=("todas",) if lista else ("conversa",),
                       ferramentas=lista, instrucao="")
  ```
  por:
  ```python
  lista = list(todas_ferramentas or [])
  if not ativo(cfg):
      return RotaSkill(skills=("todas",) if lista else ("conversa",),
                       ferramentas=lista, instrucao="")
  ```
  Assim, sem ferramentas, a fala ainda é classificada e a skill `notas` pode acionar o RAG.
- Troque `instrucoes = [sk.instrucao for sk in escolhidas if sk.instrucao]` por:
  ```python
  # A instrução fala das ferramentas da skill: sem elas no envio, não faz sentido.
  instrucoes = [sk.instrucao for sk in escolhidas if sk.instrucao] if filtradas else []
  ```
- Atualize a docstring: "Sem ferramentas, classifica igual e devolve `ferramentas=[]`."

**Mudanças em `llm_nuvem.py`:**
- Acrescente, perto de `URL`:
  ```python
  # Motivos (vindos do claps) que justificam a nuvem no modo "economico": RAG de notas e
  # continuação de agenda, onde o qwen 4B fez 3/6 no eval agenda_memoria.
  MOTIVOS_NUVEM = frozenset({"rag", "agenda"})
  ```
- Substitua `Gemini.deve_usar` inteiro por:
  ```python
  def deve_usar(self, mensagens: list[dict], ferramentas: list[dict] | None = None,
                motivos: frozenset[str] = frozenset()) -> bool:
      """Decide se este turno vai à nuvem conforme `estrategia`, cota/saldo e `motivos`."""
      if self.estrategia == "so_local" or not self.disponivel():
          return False
      if self.estrategia != "economico":
          return True
      if set(motivos) & MOTIVOS_NUVEM:
          return True
      ultima = (mensagens[-1].get("content") or "") if mensagens else ""
      return len(ultima) >= self.limiar_chars  # pergunta longa
  ```
- Atualize a docstring do módulo, item "economico": "reserva a nuvem para turnos com motivo `rag` ou `agenda` (passados pelo claps) ou com a pergunta longa".

**Mudanças em `claps.py`:**
1. Em `conversar`, acrescente o parâmetro `motivos: frozenset[str] = frozenset()` (depois de `so_local`) e troque `_NUVEM.deve_usar(mensagens, ferramentas)` por `_NUVEM.deve_usar(mensagens, ferramentas, motivos)`.
2. Em `executar_sessao`, junto das outras variáveis do começo (perto de `max_fatos_prompt`), acrescente:
   ```python
   turnos_agenda = int(cfg.get("llm_nuvem", {}).get("turnos_agenda", 2))
   turno_n = [0]            # turnos processados nesta sessão
   agenda_no_turno = [-99]  # último turno que pôs a agenda no histórico
   ```
3. Em `resumo_do_dia`, logo depois de `memoria.registrar("O que eu tenho hoje?", ...)`, acrescente `agenda_no_turno[0] = turno_n[0]`.
4. No laço principal, logo antes do comentário `# Uma fala pode ter vários pedidos`, acrescente `turno_n[0] += 1`.
5. Logo depois do `for parte in partes:` (antes de `if resto:`), acrescente:
   ```python
   if "agenda" in categorias:
       agenda_no_turno[0] = turno_n[0]
   ```
6. Dentro de `if resto:`, substitua o trecho que vai de `msgs = memoria.mensagens(pergunta, com_data(cfg, pergunta))` até a linha `resposta = pensar(lambda: conversar(cfg, pergunta, msgs))`, inclusive (é todo o bloco `if tools: ... else: ...`), por:
   ```python
   msgs = memoria.mensagens(pergunta, com_data(cfg, pergunta))
   rota = skills.rotear(cfg, pergunta, tools)
   extra_turno = rota.instrucao
   motivos: set[str] = set()
   if turno_n[0] - agenda_no_turno[0] <= turnos_agenda:
       motivos.add("agenda")
   if indice_rag is not None and "notas" in rota.skills:
       trechos_rag = indice_rag.buscar(pergunta, limite=max_trechos_rag,
                                       min_cobertura=min_cobertura_rag)
       bloco_rag = rag_fts.formatar_contexto(trechos_rag, max_chars=max_chars_rag)
       if bloco_rag:
           extra_turno = f"{extra_turno}\n\n{bloco_rag}".strip()
           motivos.add("rag")
           if verboso:
               print(f"  (RAG FTS5: {len(trechos_rag)} trecho(s))")
   msgs_envio = skills.aplicar_instrucao(msgs, extra_turno)
   if verboso:
       print(f"  (skills: {', '.join(rota.skills)}; "
             f"{len(rota.ferramentas)}/{len(tools or [])} tools)")
   ferr = rota.ferramentas or None
   motivos_f = frozenset(motivos)
   resposta = pensar(lambda: conversar(cfg, pergunta, msgs_envio,
                                       ferramentas=ferr, motivos=motivos_f))
   ```
   A linha seguinte (`if resposta is None:  # interrompido pensando`) e o resto ficam como estão.
   Com `ferr=None`, `conversar` devolve texto, como antes. O código abaixo já trata texto e dict.

**Mudança em `config.toml`, seção `[llm_nuvem]`:** depois de `max_por_dia`, acrescente
`turnos_agenda = 2                  # "economico": por quantos turnos após falar da agenda a nuvem responde`.

**Ajuste nos mocks de teste** (sem isso, a suíte quebra com "unexpected keyword argument 'motivos'"):
- `tests/test_sessao_fluxo.py`, função `rodar_sessao`:
  - Troque `def conversar(_cfg, texto, _mensagens=None, ferramentas=None):` por `def conversar(_cfg, texto, _mensagens=None, ferramentas=None, **kw):`.
  - Acrescente um parâmetro opcional `registro_kw: list | None = None` em `rodar_sessao`. Dentro do mock, `if registro_kw is not None: registro_kw.append(kw)`.
- `tests/test_interrupcao.py`: troque `def conversar(_c, texto, _m=None, ferramentas=None):` por `def conversar(_c, texto, _m=None, ferramentas=None, **_kw):`.
- Rode `grep -rn "def conversar" tests/ evals/` e trate qualquer outro mock do mesmo jeito.

**Testes:**
- Em `tests/test_llm_nuvem.py`, reescreva `test_estrategia_economico`:
  - O turno curto sem motivo fica no local.
  - `self.rodar(g, mensagens=[{"role": "user", "content": "como funciona?"}], motivos=frozenset({"rag"}))` vai à nuvem.
  - O mesmo com `{"agenda"}` vai à nuvem.
  - O texto `"Trechos encontrados nas notas"` no system, **sem** motivo, fica no local (prova que a string mágica saiu).
  - Um user com `"x" * 200` vai à nuvem.
  - Ajuste as contagens de `abrir.call_count` conforme essas chamadas.
- Em `tests/test_skills.py`, acrescente `test_sem_ferramentas_ainda_classifica`:
  - `skills.rotear(cfg, "o que eu anotei sobre o piper", None).skills` contém `"notas"` e `.ferramentas == []`.
  - `skills.rotear(cfg, "como ta a bateria", None).instrucao == ""`.
- Em `tests/test_sessao_fluxo.py` (ou em um arquivo novo `tests/test_lote2.py`), acrescente uma sessão com `registro_kw`:
  - Falas `["quais são as aulas de hoje", "e a outra?", "conta uma piada", "me explica DNS", "tchau"]`.
  - O 1º turno é a agenda local e não vai ao LLM.
  - O 2º e o 3º chegam com `"agenda"` em `kw["motivos"]`.
  - O 4º chega **sem** `"agenda"` (passou de `turnos_agenda = 2`).
  - Rode o teste, confira quais falas chegam ao LLM e ajuste os índices se a agenda local responder de forma diferente.

**Concluída quando:**
- Os testes novos e a suíte passam e o roteador continua em 77/77.
- `grep -n "Agenda completa de\|Trechos encontrados" llm_nuvem.py` não acha nada.

---

### [x] Tarefa 5 — 429 com `retryDelay`, cota diária e o dia do Pacífico

**Problema.** No Gemini, cota esgotada vem como **HTTP 429** (RESOURCE_EXHAUSTED), não 402.
Hoje todo 429 pausa `pausa_cota_s` (10 min). Com a cota diária estourada, o serviço tenta de novo a cada 10 min, e cada tentativa custa o timeout.
Além disso, `ControladorCota` zera o dia por `date.today()` local, mas a cota grátis do Google zera à meia-noite do Pacífico.

**Formato do corpo:** não foi verificado no endpoint compatível com a OpenAI. Por isso o parser é defensivo: busca por texto no corpo bruto em vez de navegar por um JSON fixo.

**Arquivos:** `llm_nuvem.py`, `tests/test_llm_nuvem.py`.

**Mudanças em `llm_nuvem.py`:**
1. Imports: acrescente `import re`. Troque `from datetime import date` por `from datetime import date, datetime, timedelta` e acrescente `from zoneinfo import ZoneInfo`.
2. Depois de `URL = ...`, acrescente:
   ```python
   FUSO_COTA = ZoneInfo("America/Los_Angeles")  # a cota grátis do Gemini zera à meia-noite do Pacífico
   _RE_RETRY = re.compile(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"')


   def hoje_pacifico() -> date:
       return datetime.now(FUSO_COTA).date()


   def segundos_ate_reset(agora: datetime | None = None) -> float:
       """Segundos até a meia-noite do Pacífico (+1 min de folga)."""
       agora = agora or datetime.now(FUSO_COTA)
       amanha = (agora.astimezone(FUSO_COTA) + timedelta(days=1)).date()
       meia_noite = datetime(amanha.year, amanha.month, amanha.day, tzinfo=FUSO_COTA)
       return max(60.0, (meia_noite - agora).total_seconds() + 60)


   def pausa_429(corpo: str, padrao: float, agora: datetime | None = None) -> tuple[float, str]:
       """(segundos de pausa, motivo) para um 429, lendo o corpo da resposta do Google."""
       if "PerDay" in corpo:  # quotaId "...PerDayPerProjectPerModel..."
           return segundos_ate_reset(agora), "cota diária esgotada (429)"
       m = _RE_RETRY.search(corpo)
       if m:
           return min(padrao, float(m.group(1)) + 1), "limite por minuto (429)"
       return padrao, "limite de uso (429)"
   ```
3. Troque o padrão `hoje: Callable[[], date] = date.today` por `hoje: Callable[[], date] = hoje_pacifico` em **dois** lugares: `ControladorCota.__init__` e `Gemini.__init__`.
4. Em `Gemini.pedir`, troque o ramo:
   ```python
   elif e.code == 429:
       self._pausar(float(self.cfg.get("pausa_cota_s", 600)), "limite de uso (429)")
   ```
   por:
   ```python
   elif e.code == 429:
       try:
           corpo = e.read().decode("utf-8", "replace")[:4000]
       except Exception:
           corpo = ""
       segundos, motivo = pausa_429(corpo, float(self.cfg.get("pausa_cota_s", 600)))
       self._pausar(segundos, motivo)
   ```
5. Na docstring do módulo, atualize a linha do 429: "429: pausa até o reset diário (cota do dia), pelo `retryDelay` (cota por minuto) ou por `pausa_cota_s`".
   Acrescente na linha do 402: "(não é o caso do Gemini, mas vale para outros provedores)".

**Testes** (em `tests/test_llm_nuvem.py`, com `from datetime import datetime` e `from zoneinfo import ZoneInfo`):
- `pausa_429` com `'... "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier" ...'` e `agora=datetime(2026, 11, 24, 23, 0, tzinfo=ZoneInfo("America/Los_Angeles"))` devolve `(3660.0, "cota diária esgotada (429)")`.
- `pausa_429('{"retryDelay": "37s"}', 600)` devolve `(38.0, ...)`. `pausa_429('{"retryDelay": "900s"}', 600)` devolve `(600, ...)`. `pausa_429("", 600)` devolve `(600, "limite de uso (429)")`.
- Integração: um `erro_http` com corpo, criando um helper `erro_http_corpo(codigo, corpo: bytes)` igual a `erro_http`, mas com `io.BytesIO(corpo)`.
  Um 429 com `retryDelay` de 37s deixa `g.disponivel()` False em `rel.t += 37` e True em `rel.t += 2`. Use `Relogio` e `mock.patch("builtins.print")`, como nos testes vizinhos.
- O teste existente de 429 (corpo `{}`) continua pausando 600 s.
- Cuidado com o dia: se algum teste existente grava `cota_nuvem.json` usando `date.today()` e cria `ControladorCota`/`Gemini` **sem** `hoje=`, ele passa a falhar entre 0h e 4h de Manaus, quando o dia do Pacífico ainda é o anterior.
  Rode `grep -n "date.today\|hoje=" tests/test_llm_nuvem.py tests/test_lote1_bugs.py` e passe `hoje=` explícito nesses testes.

**Concluída quando:** os testes novos e a suíte passam.

---

## LOTE 3 — estrutura (tarefas 6 a 8, nesta ordem)

### [x] Tarefa 6 — confirmação de memória fora de `executar_sessao`, e "para" cancela a pendência

**Problema.** `executar_sessao` (`claps.py`) tem cerca de 450 linhas. A confirmação de memória está inline:
- a closure `acao_memoria`;
- a variável `pendente_memoria: list[...] = [None]`;
- o bloco `if pendente_memoria[0] is not None and fatos is not None:` com dois ramos quase iguais.

Bug menor: dizer "para" com uma pendência aberta cai em `eh_parar`, que volta a ouvir **sem limpar** a pendência. Um "sim" dito depois ainda confirma.

**Arquivos:** `memoria_fatos.py`, `claps.py`, `tests/test_memoria_fatos.py`.

**Mudanças em `memoria_fatos.py`** (no fim do arquivo):
```python
class Confirmacao:
    """Pedido de guardar/apagar à espera do "sim" do senhor (um por vez, só na sessão)."""

    def __init__(self) -> None:
        self.pendente: tuple[str, str] | None = None

    def pedir(self, acao: str, dado: str) -> None:
        self.pendente = (acao, dado)

    def cancelar(self) -> bool:
        """Descarta a pendência; True se havia uma."""
        tinha = self.pendente is not None
        self.pendente = None
        return tinha

    def resolver(self, texto: str, fatos: RepositorioFatos) -> tuple[str, str, bool] | None:
        """Com pendência, interpreta `texto` -> (categoria do log, fala, mudou a memória?).
        None se não havia pendência ou o senhor mudou de assunto (ela é descartada)."""
        if self.pendente is None:
            return None
        acao, dado = self.pendente
        self.pendente = None
        decisao = resposta_confirmacao(texto)
        if decisao is True:
            if acao == "guardar":
                fatos.adicionar(dado)
                return f"memoria {acao} confirmada", "Guardado na memória, senhor.", True
            fatos.remover(dado)
            return f"memoria {acao} confirmada", "Apagado da memória, senhor.", True
        if decisao is False:
            fala = ("Tudo bem, não guardei, senhor." if acao == "guardar"
                    else "Tudo bem, mantive na memória, senhor.")
            return f"memoria {acao} cancelada", fala, False
        return None


def despachar(acao: str, conteudo: str, fatos: RepositorioFatos, confirmacao: Confirmacao,
              confirmar: bool) -> tuple[str, str, bool]:
    """Pedido de memória já reconhecido -> (categoria do log, fala, mudou a memória?)."""
    if acao == "listar":
        return "memoria listar", resumir_fatos(fatos.listar()), False
    if acao == "guardar":
        if confirmar:
            confirmacao.pedir("guardar", conteudo)
            return ("memoria pendente",
                    f"Guardo isto na memória, senhor: {conteudo}? Pode confirmar?", False)
        fatos.adicionar(conteudo)
        return "memoria guardar", "Guardado na memória, senhor.", True
    achados = fatos.buscar(conteudo)  # "esquecer"
    if not achados:
        return "memoria esquecer", "Não encontrei nada sobre isso na memória, senhor.", False
    alvo = achados[0]
    if confirmar:
        confirmacao.pedir("esquecer", alvo.id)
        return "memoria pendente", f"Apago isto da memória, senhor: {alvo.texto}?", False
    fatos.remover(alvo.id)
    return "memoria esquecer", "Apagado da memória, senhor.", True
```
As falas são **idênticas** às que `claps.py` usa hoje. Confira com `grep -n "Guardo isto\|Apago isto\|Tudo bem, " claps.py` antes de apagar as de lá.

**Mudanças em `claps.py` (`executar_sessao`):**
1. Troque `pendente_memoria: list[tuple[str, str] | None] = [None]` por `confirmacao = memoria_fatos.Confirmacao()`.
2. Substitua o corpo da closure `acao_memoria` (mantenha a assinatura `def acao_memoria(acao: str, conteudo: str) -> tuple[str, str, bool]:`) por:
   ```python
   categoria, fala, mudou = memoria_fatos.despachar(acao, conteudo, fatos, confirmacao,
                                                    confirmar_memoria)
   if mudou:
       memoria.system = _prompt_atual()
   return categoria, fala, False
   ```
3. Substitua o bloco inteiro que começa em `if pendente_memoria[0] is not None and fatos is not None:` e termina no `continue` do ramo `if decisao is False:` por:
   ```python
   if fatos is not None:
       resolvido = confirmacao.resolver(texto, fatos)
       if resolvido is not None:
           categoria_m, fala_m, mudou = resolvido
           if mudou:
               memoria.system = _prompt_atual()
           print(f"  turno: {categoria_m}")  # categoria, nunca o fato
           medidas["sem_llm"] = "memoria"
           medidas["t_resposta"] = time.monotonic()
           dizer(fala_m)
           if verboso:
               mostrar_turno(medidas, voz)
           ultimo = time.monotonic()
           continue
   ```
4. No ramo `if eh_parar(texto):`, logo depois de `print("  turno: parar")`, acrescente:
   ```python
   if confirmacao.cancelar():
       print("  turno: memoria pendente descartada")
   ```
5. `grep -n "pendente_memoria" claps.py` deve voltar vazio.

**Testes** (em `tests/test_memoria_fatos.py`):
- Unitários de `Confirmacao`/`despachar` com um `RepositorioFatos` em pasta temporária:
  - guardar com `confirmar=True` deixa a pendência, e `resolver("sim")` grava e devolve `mudou=True`;
  - `resolver("não")` não grava;
  - `resolver("que horas são?")` devolve None e limpa a pendência;
  - `despachar("esquecer", ...)` sem achados devolve a fala "Não encontrei...".
- Sessão com `rodar_sessao` e um cfg de memória como o `cfg_memoria` de `tests/test_lote1_bugs.py`:
  - falas `["anota que eu gosto de chá verde", "para", "sim", "tchau"]`;
  - o repositório termina **vazio** e a saída tem `"turno: memoria pendente descartada"`.
- Os testes de memória já existentes (em `tests/test_memoria_fatos.py` e `tests/test_lote1_bugs.py`) passam sem mudança.

**Concluída quando:** a suíte passa, o roteador continua em 77/77 e `pendente_memoria` não existe mais.

---

### [x] Tarefa 7 — o log não leva o conteúdo dos fatos

**Depende da Tarefa 6.**

**Problema.** `memoria_fatos.py` promete "o texto dos fatos nunca deve ser impresso em logs", mas o journal recebe três coisas:
- `print(f"  Você: {texto}")` com "anota que ...";
- `dizer()`, que imprime `Jarvis: Guardo isto na memória, senhor: <fato>?` e a listagem dos fatos;
- um "repete" depois disso, que imprime tudo de novo.

**Arquivo:** `claps.py` (`executar_sessao`). Teste em `tests/test_memoria_fatos.py`.

**Mudanças:**
1. Junto de `ultima_fala = [""]`, acrescente `ultima_privada = [False]`.
2. Mude a assinatura de `dizer` para `def dizer(texto: str, interrompivel: bool = True, privado: bool = False) -> None:` e ajuste o início:
   ```python
   if texto != NAO_ENTENDI:  # "repete" depois do "não entendi" repete a resposta de antes
       ultima_fala[0] = texto
       ultima_privada[0] = privado
   print(f"\nJarvis: {'(resposta com fatos da memória; fora do log)' if privado else texto}\n")
   ```
   O resto de `dizer` não muda. A tela e a voz continuam recebendo `texto`.
3. Troque `print(f"  Você: {texto}")` por:
   ```python
   if fatos is not None and memoria_fatos.intencao(texto) is not None:
       print("  Você: (pedido de memória; fora do log)")
   else:
       print(f"  Você: {texto}")
   ```
4. No ramo `if eh_repetir(texto):`, troque `dizer(ultima_fala[0] or "Ainda não disse nada, senhor.")` por `dizer(ultima_fala[0] or "Ainda não disse nada, senhor.", privado=ultima_privada[0])`.
5. No laço `for parte in partes:`:
   - Antes do laço, acrescente `privada = False`.
   - Dentro dele, logo depois de `categoria, resposta, guardar = feito`, acrescente `privada = privada or categoria in ("memoria pendente", "memoria listar")`.
   - Troque o `dizer(" ".join(respostas))` do fim do turno por `dizer(" ".join(respostas), privado=privada)`.

**Teste:** uma sessão `rodar_sessao` com o cfg de memória e as falas `["anota que minha cor favorita é azul-petróleo", "repete", "sim", "o que você lembra sobre mim", "tchau"]`.
- `"azul-petróleo"` **não** aparece na saída capturada.
- A saída contém `"turno: memoria guardar confirmada"`.
- O repositório termina com 1 fato.

**Concluída quando:** o teste novo e a suíte passam. No modo `-v` (o `rodar_sessao` aceita `verboso=True`), confira que nenhum print extra vaza o fato.

---

### [x] Tarefa 8 — `prioridade = "urgente"` no MCP de voz

**Problema.** A ferramenta MCP `falar` aceita `prioridade` (`normal` | `urgente`), mas o servidor ignora o valor. É contrato morto.

**Arquivos:** `mcp_voz.py`, `tests/test_mcp_voz.py`.

**Mudanças em `mcp_voz.py`:**
1. Em `ServidorAvisos._adiar_se_em_sessao(self, texto: str)`, acrescente o parâmetro `urgente: bool = False` e troque `self._adiados.append(texto)` por:
   ```python
   if urgente:
       self._adiados.appendleft(texto)  # fura a fila dos avisos adiados
   else:
       self._adiados.append(texto)
   ```
2. Em `receber`, mude a assinatura para `def receber(self, texto: str, prioridade: str = "normal") -> dict:` e chame `self._adiar_se_em_sessao(texto, prioridade == "urgente")`.
3. Em `Handler.do_POST`, depois de calcular `texto`:
   ```python
   prioridade = "urgente" if dados.get("prioridade") == "urgente" else "normal"
   status = dono.receber(texto, prioridade)
   ```
   Isso substitui `status = dono.receber(texto)`.
4. Na descrição de `prioridade` em `FERRAMENTAS_MCP`, acrescente `"description": "urgente: com sessão de voz aberta, é o primeiro aviso falado quando ela terminar."`.
   Fora de sessão, os avisos seguem em ordem de chegada. É uma limitação aceita; não troque a fila por uma de prioridade.

**Teste** (em `tests/test_mcp_voz.py`, usando a `_VozFalsa` que já existe ali):
- Com `em_sessao=lambda: True`, `receber("A")` e depois `receber("B", "urgente")`. Troque `em_sessao` para False, chame `drenar_fila()` e espere as falas.
- A ordem falada deve ser `["B", "A"]`.

**Concluída quando:** o teste novo e a suíte passam.

---

## Fora do escopo (decidido, não fazer)

- Token de autenticação no `/falar`: o lote 1 já recusa `Origin` e Content-Type diferente de JSON, o que basta contra páginas do navegador. Processos locais são confiáveis.
- Quebrar o resto de `executar_sessao` em módulos. Só a confirmação de memória sai agora (Tarefa 6).
- Vetores/embeddings no RAG e LoRA.

## Verificação final (depois do lote 3)

1. Na pasta real, depois de aplicar: `.venv/bin/python -B -m unittest discover -s tests -q`. Tudo OK, com mais testes que os 197 da linha de base.
2. `.venv/bin/python -B evals/eval_roteador.py`: 77/77.
3. `.venv/bin/python -I mcp_voz.py --status`: imprime um JSON. É só leitura, não fala.
4. `.venv/bin/python -I rag_fts.py --buscar "roteador de skills"`: devolve trechos.
5. `df -h /` abaixo de 90%. `git status` só com os arquivos esperados. Nenhum `git add` nem commit.
6. Pergunte ao usuário antes de reiniciar o `jarvis-claps`. Ele estava inativo quando este plano foi escrito.
