# Fase 2 — LLM em streaming (falar a 1ª frase antes do fim da resposta)

> **Encerrada em 2026-12-26.** Passos 1 a 6 feitos; meta de 40% não atingida (3,62 s → 3,61 s).
> O Samuel decidiu manter `streaming = true` e não mexer em `max_frases`.

> Detalha a "Fase 2" de `docs/plans/2026-12-18-faixa-superior.md` (já aprovada). Fases 1 e 3 estão
> aplicadas: não mexer nelas. Regras do `CLAUDE.md` valem (sem `git add`/commit, sem microfone real,
> sem instalar nada, nunca imprimir perfil/vocabulário/tokens/chaves, não tocar em `~/.openjarvis`).
> Testes: `sh scripts/testar.sh` (tudo) ou `sh scripts/testar.sh test_x.py` (um arquivo). unittest, não pytest.

## Estado atual (ancorado no código)
- `cliente_llm.conversar` (`cliente_llm.py:99-157`) monta `payload` com `"stream": False` (l.120), tenta
  `_NUVEM.pedir(payload)` (Gemini, `llm_nuvem.py:223-262`, que força `"stream": False` na l.228) e, se
  falhar, o OpenJarvis local em `/v1/chat/completions` (l.136-142). Devolve o texto inteiro.
- `sessao_voz.py:830` chama `pensar(lambda: conversar(...))`; `pensar` (l.325-354) roda o LLM numa
  thread vigiando o microfone (`mic.vigiar`) e devolve `None` se o senhor interromper.
- Sem ferramenta (`ferr = rota.ferramentas or None`, l.827; skill "conversa" dá `[]`, `skills.py:240`)
  o texto passa por `encurtar_resposta(texto, max_frases=2)` (l.861; `config.toml:57`), por
  `afirma_acao` (l.863, já avalia frase a frase, `sessao.py:585`) e vai para `memoria.registrar`
  (l.869) e `respostas`; a fala é uma só: `dizer(" ".join(respostas))` (l.880).
- `dizer` (l.290-323) fala o texto inteiro com vigia de interrupção e `tela.estado("falando")`.
- `mostrar_turno` (l.~1030-1041) imprime `⏱ turno` com `Piper 1º áudio`.

## Limites que moldam o desenho
1. **Só vale sem ferramenta.** Com `tools`, a escolha vem inteira: manter `stream: False`.
2. `max_frases = 2` e `max_tokens = 160`: a resposta falada já é curta. O ganho real é a diferença
   entre "LLM termina" e "1ª frase completa chega". Por isso a Fase 2 mede antes e depois (passo 6).
3. **Trava de mentira (`afirma_acao`)**: uma frase que afirma ação sem ferramenta é trocada por
   "Não consegui fazer isso…". Em streaming, cada frase precisa passar por `afirma_acao` **antes** de
   ser falada; se uma frase reprovar, não fala mais nada do LLM, fala só a frase de recusa e a
   memória não guarda a resposta.
4. A tela nunca recebe o texto do usuário (docstring de `tela.py`); a legenda só recebe falas do Jarvis.
5. Gemini `timeout_s = 4` (`config.toml:78`) hoje é o tempo total. No streaming passa a valer até o
   **1º pedaço**; depois dele, um limite por pedaço (use o mesmo valor) — estourou, encerra com o que
   já saiu.

## Passos (peça um por vez ao Gemini; cada um termina com a suíte verde)

### Passo 1 — `llm_nuvem.Gemini.pedir_stream` (só `llm_nuvem.py` + `tests/test_llm_nuvem.py`)
- Novo método `pedir_stream(self, payload) -> Iterator[str]`: mesmo corpo de `pedir` mas
  `"stream": True`, sem `tools` (levantar `ValueError` se `payload` tiver `tools`). Lê o SSE linha a
  linha (`data: {...}`, fim em `data: [DONE]`), extrai `choices[0].delta.content` e dá `yield` de cada
  pedaço não vazio. Linha que não é JSON ou sem `choices` é ignorada.
- Mesmo tratamento de erro de `pedir`: HTTP 402/429/400-404/outros e `OSError` chamam `_pausar`/
  `desligado` como lá e levantam `SemNuvem` **se ainda não saiu nenhum pedaço**. Se falhar depois do
  1º pedaço: não pausar a nuvem por isso; levantar `SemNuvem` também (quem consome decide manter o
  que já veio). Extrair o tratamento de `HTTPError` de `pedir` (l.239-262) para um helper
  `_tratar_erro(e)` usado pelos dois, sem mudar o comportamento de `pedir`.
- `self.cota.registrar()` uma vez, ao receber o 1º pedaço.
- Testes (`tests/test_llm_nuvem.py`, com `abrir` falso, padrão dos testes que já existem): 3 pedaços
  viram 3 `yield` na ordem; `[DONE]` encerra; HTTP 429 antes do 1º pedaço → `SemNuvem` e pausa;
  corte no meio → `SemNuvem` sem pausar; `tools` → `ValueError`; linhas lixo são ignoradas.
- Pronto quando: `sh scripts/testar.sh test_llm_nuvem.py` verde e `pedir` com os mesmos testes de antes.

### Passo 2 — `cliente_llm.conversar_stream` (só `cliente_llm.py` + `tests/test_so_nuvem.py` ou arquivo novo `tests/test_llm_stream.py`)
- `conversar_stream(cfg, texto, mensagens, so_local=False, motivos=frozenset()) -> Iterator[str]`:
  gerador de **frases completas** (corte em `.`, `?`, `!`, `…` seguido de espaço, ou 120 caracteres
  sem pontuação). Usa `_FIM_DE_FRASE` de `sessao.py:590` (importar, não duplicar). Sem ferramentas.
- Ordem igual à de `conversar`: se `_NUVEM.deve_usar(...)` e não `so_local`, tenta `_NUVEM.pedir_stream`;
  `SemNuvem` **antes do 1º pedaço** → cai no local (não-streaming: `conversar(...)` inteiro e dá
  `yield` das frases dele); com `_SO_NUVEM` e a nuvem falhando antes do 1º pedaço → `SemLLM`
  (mesma mensagem de `conversar`, l.133). `SemNuvem` **depois** do 1º pedaço: encerrar o gerador
  normalmente (a frase parcial pendente é descartada).
- Setar `_ULTIMO_LLM` como em `conversar`. Local fora do ar → mesma lógica de retentativa (l.143-152).
- Testes: Gemini falso com 3 pedaços e atraso (`time.sleep` curto ou relógio falso) → a 1ª frase sai
  antes de o gerador terminar (anote a ordem com uma lista de eventos); falha antes do 1º pedaço →
  cai no local e entrega as frases dele; falha no meio → só as frases completas já cortadas;
  `_SO_NUVEM` + falha → `SemLLM`; `so_local=True` não toca na nuvem.

### Passo 3 — `sessao_voz`: falar frase a frase (só `sessao_voz.py` + `tests/test_sessao_fluxo.py`)
- Config nova `[servidor] streaming = true` (padrão `false` no repo; o Samuel liga no `config.toml`
  local depois dos testes). Só usa streaming quando `streaming` e `ferr is None`; senão o caminho
  atual fica **idêntico**.
- Em `sessao_voz.py` (ramo `else` da l.859): consumir `conversar_stream` numa thread (como `pensar`,
  mantendo a vigia de interrupção até a 1ª frase chegar). Para cada frase, na ordem:
  1. aplicar `encurtar_resposta` ao que já saiu e parar ao atingir `max_frases` (descartar o resto);
  2. `afirma_acao(frase)` reprovou → parar, falar só "Não consegui fazer isso, senhor. Tente pedir de
     outro jeito.", **não** registrar na memória (ver limite 3);
  3. senão `dizer(frase)` (um `dizer` por frase; `interrompivel` como hoje). Se `dizer` devolver
     interrupção (`interrupcao[0]` setada), descartar as frases restantes e **não** registrar na memória.
- No fim, sem interrupção nem reprovação: `memoria.registrar(pergunta, texto_completo_falado)` e as
  mesmas verificações de `fato_reutilizado` (l.870-875) sobre o texto completo. `respostas` fica com o
  que já foi falado para o `repetir` (`ultima_fala`) ser o texto completo, não a última frase.
- `dizer` de frase única não deve mexer `fim_fala[0]` a cada frase de forma que quebre o `eco_s`:
  atualize só depois da última (conferir o uso de `fim_fala` antes de mudar).
- `medidas`: guardar `llm_1a_frase_s` (tempo até a 1ª frase) para o `⏱ turno` (passo 5).
- Testes (`tests/test_sessao_fluxo.py`, microfone falso via `tests/microfone_falso.py`): LLM falso que
  entrega 3 frases com atraso → a voz falsa recebe a 1ª frase antes de o LLM falso terminar; com
  `max_frases = 2` a 3ª nunca é falada; frase com "abri o navegador" → só a recusa é falada e a
  memória não ganha troca; interrupção durante a 1ª frase → 2ª nunca falada e memória sem a troca;
  `streaming = false` → comportamento antigo (um único `dizer`).

### Passo 4 — Faixa/tela
- `dizer` já chama `tela.estado("falando")` e `tela.mensagem("jarvis", texto)` por frase: conferir que a
  legenda acompanha a frase atual e que o estado vai a "falando" na 1ª frase (não esperar o fim).
  Teste em `tests/test_tela.py` ou no fluxo: `tela` falsa registra `estado("falando")` antes do fim do LLM falso.

### Passo 5 — Medição no `-v`
- Em `mostrar_turno`, com streaming ligado, imprimir `LLM 1ª frase X s` além do total. Só números.

### Passo 6 — Medição e critério (feito pelo Samuel, usa microfone real)
- Com o serviço pausado (`jarvis-escuta`), 10 perguntas longas ao LLM, `streaming = false` e depois `true`;
  números do `⏱ turno` em `docs/revisoes/2026-12-18-streaming.md` (pasta no `.gitignore`).
- Critério (do plano pai): "1º áudio" cai ≥ 40% em perguntas longas do LLM; sem regressão em
  `evals/eval_ferramentas.py` (29/30) nem no roteador (77/77). Se a queda ficar abaixo disso por causa
  de `max_frases = 2`, reportar e decidir com o Samuel (ex.: `max_frases` maior só no streaming).

## Fora do escopo
- Streaming com ferramentas; streaming no LLM local (o fallback local continua inteiro).
- Mexer em Fases 1/3, no STT ou nos modelos.
