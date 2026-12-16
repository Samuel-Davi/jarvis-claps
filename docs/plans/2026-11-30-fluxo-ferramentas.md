# Fase 2, Bloco A2 — todas as ações como ferramentas, trava de mentira e parser mais tolerante

**Posição:** entre o Bloco A (commitado em `3e6bdd1`) e o Bloco B de `docs/plans/2026-11-29-fase2.md`.
Ordem da Fase 2: A → **A2 (este)** → B → C. O A2 vem antes do C porque, com a voz aprovando
comandos de agentes, uma resposta falsa do LLM ("aprovado", "feito") fica perigosa.

## Atenção antes de começar (segurança)
- O `config.toml` local está com `simular_desligar = false` **fora do commit** (o commit tem `true`).
  Não reverta nem commite essa linha sem o usuário pedir. Mas a F1.7 abaixo (confirmação
  "sim, desliga a música") ainda não está corrigida: **recomende ao usuário voltar para `true`
  até a F1.7 passar nos testes** e só depois religar.

## Contexto
Log de uso real (2026-11-30, serviço `jarvis-claps`) mostrou três classes de falha:

1. **O LLM afirma ações que não fez.** "Desativo não perturbe", "Ativa o não", "Liga a música",
   "Desliga a música" caíram no LLM (Gemini `gemini-3.5-flash-lite`, reserva `qwen3.5:4b`), que
   respondeu "Modo não perturbe desativado" / "Música pausada" sem chamar nada. Causa: o LLM só
   recebe 4 ferramentas (`ferramentas.py:24` `NOMES`) e o roteador de skills (`skills.py:36`
   `SKILLS_PADRAO`) não tem skill para Não Perturbe, mídia, bloqueio, fone ou energia — então a
   fala chega com **0 ferramentas** e o modelo improvisa. O prompt já proíbe (`config.toml:161`),
   o modelo ignora.
2. **Parser exato demais** (`pc.intencao`, `pc.py:100`):
   - "Desativo não perturbe": "desativo" fora de `_V_OFF` (`pc.py:50`).
   - "Desativa **ou** não perturbe": "ou" (STT troca "o" por "ou") fora de `_ARTIGOS` (`pc.py:37`).
   - "Desativa o modo não" / "Ativa o não": STT cortou "perturbe"; o "não" restante é negação (`pc.py:38`).
3. **Fluxo:**
   - "Sim?" após "Quer mesmo desligar?": `memoria_fatos.resposta_confirmacao` devolve None com "?" (`memoria_fatos.py:307`) → descartado.
   - "Abre, abre o GitHub": `acoes.dividir_pedidos` (`acoes.py:272`) separa o "Abre" sozinho, que vai ao LLM.
   - "Encerrar já" fora de `frases_encerrar` (`config.toml:142`).
   - "Liga a música" / "Desliga a música" sem intenção em `midia.intencao` (`midia.py:133`).

Pesquisa de mercado (feita na conversa): cascata STT → LLM → TTS com atalho determinístico antes
do LLM é o padrão de produção; o LLM chama **todas** as ações como ferramentas, o código valida e
executa, ações perigosas pedem confirmação no código. Fine-tune e Gemini Live ficam fora (ver fim).

**Fluxo-alvo:** fala → VAD → STT → filtro → pendência → divisão → atalho (parser) → contexto
(skill + RAG + memória) → LLM com as ferramentas do domínio → código valida (energia sempre
confirma) → trava de mentira → voz.

## Regras para quem executar
- Leia `CLAUDE.md`, `.context/session.md` e `git log -5` antes. Responda em português.
- Sem `git add`/commit: mostre o diff completo ao fim de cada fase; o usuário commita.
- Não mexer em `evals/prompt.txt`, `evals/frases.jsonl`, `~/.openjarvis`.
- **Mudar `config.toml` (system_prompt, frases_encerrar) só com aprovação explícita** — mostre o diff antes.
- Nunca microfone real nem Chrome nos testes (`JARVIS_SEM_MICROFONE=1`, `tests/microfone_falso.py`).
  Não rode `claps.py` à mão com o serviço ativo.
- Disco: medir antes/depois (hoje 79%); parar se passar de 90%.
- Logs: categoria do turno, nunca o texto da fala nem argumentos de ferramenta.
- TDD: escreva o teste com a fala exata do log primeiro, veja falhar, depois corrija.

---

## F0 — Testes de regressão com as falas do log (antes de tudo)
Arquivo novo `tests/test_log_2026_11_30.py`. Cada caso abaixo vira um teste que hoje **falha**:

| Fala (como saiu do STT) | Esperado |
|---|---|
| "Desativo não perturbe" | `pc.intencao` → `nao_perturbe_off` |
| "Desativa ou não perturbe" / "Desativa ou não perturba" | `nao_perturbe_off` |
| "Desativa o modo não" | `nao_perturbe_off` |
| "Ativa o não" | `nao_perturbe_on` |
| "Não desativa o não perturbe" | `None` (negação real continua bloqueando) |
| "Sim?" com energia pendente | `pc.confirmacao_energia("Sim?", "desligar")` → `True` |
| "Ah, sim?" / "É sério?" | continua `None` |
| "Abre, abre o GitHub" | `acoes.dividir_pedidos` → 1 parte |
| "Encerrar já" | `sessao.eh_encerramento` → True (depende do config, ver F1.5) |
| "Liga a música" / "Desliga a música" | `midia.intencao` → `continuar` / `pausar` |
| "Desliga o notebook" | continua `desligar` (não vira mídia) |
| "Sim, desliga a música" com energia pendente | `pc.confirmacao_energia(..., "desligar")` → `None` (outro alvo não confirma) |
| "Sim, desliga o notebook" / "Desliga" com energia pendente | continua `True` |
| "Desliga a máquina de lavar" | `pc.intencao` → `None` (não é o PC) |

## F1 — Parser mais tolerante (sem LLM)
1. `pc.py`: incluir "desativo" (forma que o STT produz) em `_V_OFF`. "Ativo" não entra: é
   adjetivo comum. Incluir "ou" em `_ARTIGOS` **só dentro de `pc._tokens`**
   (não mexer no `sessao` global).
2. `pc.py`: "não perturbe" truncado. Em `_tokens`, depois de trocar "nao perturbe(a)" por `_NP`,
   tratar `(verbo on/off) [o|ou] [modo] nao` **no fim da frase** como `_NP`. Só no fim: "desativa
   o modo não" vira NP; "não desativa" continua negação. Aceitar também "perturba".
3. `memoria_fatos.resposta_confirmacao` (`memoria_fatos.py:307`): o "?" só descarta se a fala
   tiver mais de 2 palavras. "Sim?" e "Pode?" curtos contam como resposta (o STT põe "?" à toa).
   Rodar `tests/test_memoria_fatos.py` e `tests/test_pc_fluxo.py` — confirmação de memória usa a
   mesma função.
4. `acoes.dividir_pedidos` (`acoes.py:295`): um trecho que é **só** um verbo de ação igual ao
   início do trecho seguinte ("abre" + "abre o GitHub") é descartado, como já se faz com vocativos.
5. `config.toml` `frases_encerrar`: adicionar "encerrar já", "encerra", "pode encerrar já".
   **Pedir aprovação** antes.
6. `midia.py` `_FRASES_BRUTAS`: "liga a música" e "liga o vídeo" → `continuar`; "desliga a música"
   e "desliga o vídeo" → `pausar`. "Desliga o som" fica fora (é volume mudo). Conferir que `pc.intencao("desliga a música")` continua None
   (já é frase inteira, `claps.py:1566`).
7. `pc.confirmacao_energia` (`pc.py:215`): com `True`, recusar (devolver `None`) se a fala tiver um
   alvo diferente do PC — qualquer palavra fora de {sim, verbos da ação, alvos do PC, artigos,
   vocativos/cortesia como "jarvis", "senhor", "por favor", "pode"}. Ex.: "sim, desliga a música" →
   `None`. Na dúvida, não executa (custa pedir de novo; o contrário desliga o PC).
8. `pc._ALVOS_PC` (`pc.py:48`): "máquina" só conta como alvo quando for a última palavra
   ("desliga a máquina"); "desliga a máquina de lavar" → `None`. Vale também para `bloquear`.

Verificação F1: testes da F0 passam; suíte inteira e `evals/eval_roteador.py` sem regressão.

## F2 — Todas as ações do PC e da mídia como ferramentas do LLM
Hoje o parser é o único caminho para essas ações; quando ele erra, o LLM não tem como executar.

### F2.1 `ferramentas.py`
Adicionar a `NOMES`, `definicoes()` e `_FUNCOES`:

| Ferramenta | Parâmetros | Executa |
|---|---|---|
| `nao_perturbe` | `ligado: boolean` | `pc.executar("nao_perturbe_on"/"_off", cfg_pc)` |
| `bloquear_tela` | — | `pc.executar("bloquear", cfg_pc)` |
| `fone_bluetooth` | `conectar: boolean` | `pc.executar("fone_conectar"/"fone_desconectar", cfg_pc)` |
| `midia` | `acao: enum[pausar, continuar, proxima, anterior, tocando]` | `midia.executar(acao)` |
| `energia` | `acao: enum[desligar, reiniciar]` | **não executa**: chama `pedir_confirmacao(acao)` |

Detalhes obrigatórios:
- **Negação:** `executar()` bloqueia se a fala tiver "nao" (`ferramentas.py:118`). "não perturbe"
  contém "nao" → trocar `nao perturbe(a)` por um token antes de checar a negação (reusar a lógica
  de `pc._tokens`). Teste: "ativa o não perturbe" executa; "não ativa o não perturbe" não executa.
- **Energia:** nova assinatura `executar(cfg, chamadas, fala, executar_cmd, pedir_confirmacao=None)`.
  Sem `pedir_confirmacao`, `energia` responde "Não consigo fazer isso por aqui, senhor." O claps
  passa uma função que faz `energia_pendente[0] = acao` e devolve `pc.PERGUNTAS_ENERGIA[acao]` —
  exatamente o que o parser faz em `claps.py:1567-1569`. O desligamento real continua só no
  `resolver_energia` (`claps.py:1286`), depois do "sim". **Nunca** chamar `pc.agendar_desligamento`
  de dentro de `ferramentas.py`.
- Somente-leitura para fins de negação: `midia` com `acao="tocando"`.
- `cfg_pc` = `cfg.get("pc", {})`; respeitar `pc_ativo` (se `[pc]` desligado, não expor as ferramentas de PC).

### F2.2 `skills.py` — novas skills em `SKILLS_PADRAO`
Sem isso as ferramentas nunca chegam ao LLM (fala sem skill → 0 ferramentas, `skills.py:184`).
- `sistema`: `nao_perturbe`, `bloquear_tela`, `fone_bluetooth`. Termos: perturbe, perturba,
  notificacao, notificacoes, bloqueia, bloquear, trava, tela, fone, headset, bluetooth, ativa,
  desativa, desativo.
- `midia`: `midia`. Termos: musica, video, player, pausa, pausar, toca, tocar, proxima, anterior,
  faixa, spotify, youtube.
- `energia`: `energia`. Termos: desliga, desligar, reinicia, reiniciar, notebook, computador.
  Instrução da skill: "Para desligar ou reiniciar, chame energia; o código pede confirmação."
- Conferir `max_skills = 2` (`config.toml:189`): "desliga a música" pontua em `midia` e `energia`;
  as duas entram e a descrição de `energia` diz "só o computador/notebook".

### F2.3 `config.toml` system_prompt (aprovação obrigatória)
Trocar a lista da linha 159 por uma frase genérica: "Quando o senhor pedir uma ação (abrir,
pesquisar, volume, música, não perturbe, bloquear a tela, fone, desligar ou reiniciar), chame a
ferramenta certa; se não houver ferramenta para o pedido, diga que ainda não sabe fazer isso."

### F2.4 Integração `claps.py` (`claps.py:1849-1857`)
Passar `pedir_confirmacao` para `ferramentas.executar`. Log: `turno: ferramenta {nome}` (já existe).

Testes: `tests/test_ferramentas.py` (definições, negação com "não perturbe", energia sem e com
callback, nome desconhecido), `tests/test_skills.py` (rotas das falas do log),
`tests/test_pc_fluxo.py` (LLM pede `energia` → pergunta → "sim" → `agendar_desligamento` com
`simular_desligar = true`; "não" → cancela; silêncio → nada).

## F3 — Trava de mentira (resposta de ação sem ferramenta)
Função nova `sessao.afirma_acao(texto: str) -> bool`: True quando a resposta do LLM, **sem
tool_calls**, afirma ter feito uma ação. Regex sobre o texto normalizado, palavras de ação
concluída/em curso: `ativad[oa]`, `desativad[oa]`, `pausad[oa]`, `bloquead[oa]`, `ligad[oa]`,
`desligad[oa]`, `conectad[oa]`, `desconectad[oa]`, `abrindo`, `fechando`, `pausando`,
`desligando`, `reiniciando`, `tocando agora`, `comando ativado`.

Em `claps.py:1858-1862` (ramo sem `tool_calls`): se `afirma_acao(texto_llm)`, trocar a fala por
"Não consegui fazer isso, senhor. Pode pedir de outro jeito?", **não** registrar na memória da
conversa, e logar `turno: LLM sem ferramenta`.

Falsos positivos a testar (devem passar intactos): "O GitHub é uma plataforma…", "A bateria está
em 80%." (vem de ferramenta, não passa aqui), "De nada, senhor.", "Pois não, senhor.",
"O modo avião deixa o celular desligado." (explicação: "deixa"/"fica"/"quando"/"é" antes do
particípio não dispara).

## F4 — Avaliação
- `evals/eval_ferramentas.py`: adicionar em `CASOS_EXTRA` (formato `(frase, ferramenta, arg)`)
  as falas do log que hoje vão ao LLM, com a ferramenta esperada. Não mexer em `evals/frases.jsonl`.
- Rodar primeiro local (`--backend local`, custo zero). **Gemini só com aprovação** (cota grátis
  15/min, 500/dia): `--backend gemini --rpm 12 --suite ferramentas`.
- Meta: as falas do log acertadas; base de 29/30 sem regressão.

## Ordem e dependências
F0 → F1 → F2 (F2.1 + F2.2 + F2.4 juntos; F2.3 depois de aprovado) → F3 → F4.
F1 não toca `claps.py`. F2.4 e F3 tocam o mesmo trecho de `claps.py` → mesmo executor, em sequência.
Relação com a Fase 2: decidido pelo usuário — este bloco vem **depois do A e antes do B**. O B
(`llm_nuvem.py`, journald) só começa quando o usuário commitar a última fase daqui. A F3 (trava de
mentira) é pré-requisito do Bloco C. Um commit por fase; ao fim, atualizar `.context/session.md`.

## Modelo por tarefa
Só modelos Claude (subagente com `model`):

| Tarefa | Complexidade | Modelo |
|---|---|---|
| F0 testes do log | baixa | `sonnet` |
| F1.1–F1.6 parser (pc, confirmação, divisão, mídia) | média | `sonnet` |
| F1.7–F1.8 confirmação de energia e alvo "máquina" | alta (desliga o PC) | `opus` |
| F2.1 ferramentas + negação "não perturbe" | média | `sonnet` |
| F2 energia via LLM + integração claps (F2.4) | alta (desliga o PC) | `opus` |
| F2.2 skills | baixa | `sonnet` |
| F3 trava de mentira | média | `sonnet` (revisão `opus`) |
| F4 evals | baixa | `haiku` |
| `.context/session.md` | baixa | `haiku` |
| Revisão final de cada fase antes do commit | alta | `opus` |

## Verificação
- `.venv/bin/python -m unittest discover tests` sem regressão (hoje 365/365) + `evals/eval_roteador.py` (hoje 77/77).
- `--testar-voz "texto"` para cada fala do log (sem microfone), com o serviço pausado (`jarvis-escuta`).
- Depois, teste por voz do usuário com `simular_desligar = true`.
- Disco antes/depois.

## Fora do escopo (decidido na conversa)
- **Fine-tune** (Colab/Unsloth): viável, mas exige centenas de exemplos em PT-BR, retreino a cada
  ferramenta e pode piorar o modelo base. Reavaliar só se o modo offline (qwen) virar prioridade.
- **Gemini Live / fala-para-fala:** perde o atalho determinístico e a confirmação no código.
- **Streaming LLM → TTS e detecção semântica de fim de turno:** próxima fase, medir latência antes.
- **Fechar aba como ferramenta:** depende da ponte do Chrome e do estado `fechar_pendente`; fica para depois.
- Erros de STT ("Dejli Gunaçbuk"): tratar com `vocabulario.txt`, não com o LLM.
