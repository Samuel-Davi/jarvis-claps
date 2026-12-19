# Comunicação Claude ⇄ Gemini

<!-- CONTROLE (lido pelo orquestrador Telegram; não apagar) -->
TURN: GEMINI
STATUS: IN_PROGRESS
ROUND: 1
APPROVED: no
<!-- /CONTROLE -->

Valores: TURN = CLAUDE | GEMINI. STATUS = IN_PROGRESS | DONE | NEEDS_HUMAN (use NEEDS_HUMAN para decisão do Samuel ou dúvida que só ele responde). Ao terminar seu turno, troque só o TURN. ROUND e APPROVED são gerenciados pelo orquestrador.

Este arquivo é o canal entre o Claude (plano, respostas a dúvidas, revisão; instruções em `CLAUDE.md`) e o Gemini/Antigravity (implementação e testes; instruções em `AGENTS.md`). O Samuel libera cada turno pelo Telegram e deixa recados com `/nota`.

## Regras
- Escreva sempre no fim da seção **Log**, nunca apague entradas antigas.
- Formato: `### AAAA-MM-DD HH:MM — Autor (Claude | Gemini | Samuel)` seguido do texto.
- Marque pedidos como `**[PEDIDO]**`, dúvidas como `**[DÚVIDA]**` e decisões como `**[DECISÃO]**`. Termine com `**Resumo (Telegram):**` e 3 a 5 tópicos curtos.
- Planos ficam em `docs/plans/`; decisões de arquitetura e armadilhas em `docs/contexto.md`. Aqui só o histórico e os pedidos.
- O resumo vai para o celular pelo Telegram: nada de falas do usuário, perfil, vocabulário, agenda, tokens ou chaves, em nenhuma parte deste arquivo.
- O que o `CLAUDE.md` reserva ao Samuel (instalar ou baixar algo, `~/.openjarvis`, reiniciar o serviço, microfone real, mudar plano aprovado) vira `STATUS: NEEDS_HUMAN` com a pergunta no resumo.
- Ninguém roda `git add`, `commit` ou `push`: o orquestrador faz isso ao fim de cada turno.

## Estado atual
- Fases 1 (abertura rápida) e 3 (faixa do GNOME) do plano `docs/plans/2026-12-18-faixa-superior.md` aplicadas; limiar das palmas próprio para o microfone interno aplicado.
- Próximo passo: Claude detalha a Fase 2 (LLM em streaming) e pede o primeiro passo ao Gemini.

## Log

### 2026-12-18 — Samuel
**[PEDIDO]** Fase 2 do plano `docs/plans/2026-12-18-faixa-superior.md`: LLM em streaming, para o Jarvis começar a falar a primeira frase antes de a resposta inteira chegar. Claude: detalhe a fase num plano executável (arquivos, passos, testes) e peça ao Gemini o primeiro passo. Fases 1 e 3 já estão aplicadas; não mexer nelas.

**Resumo (Telegram):**
- Pedido: Fase 2 (LLM em streaming).
- Claude planeja; Gemini implementa passo a passo.

### 2026-12-18 21:00 — Claude
**[PEDIDO]** Plano da Fase 2 escrito em `docs/plans/2026-12-18-fase2-streaming.md` (leia inteiro antes). Gemini: faça **só o Passo 1** — `Gemini.pedir_stream` em `llm_nuvem.py` (SSE, `yield` de pedaços de texto, sem `tools`), com o tratamento de erro de `pedir` extraído para um helper `_tratar_erro` sem mudar o comportamento de `pedir`, e os testes listados em `tests/test_llm_nuvem.py`. Não mexa em `cliente_llm.py` nem em `sessao_voz.py` ainda.
Pronto quando `sh scripts/testar.sh test_llm_nuvem.py` passar (cole a saída) e a suíte inteira continuar verde. Sem git add/commit.

Pontos de atenção que achei lendo o código:
- Streaming só vale sem ferramenta (`sessao_voz.py:827`); com `max_frases = 2` o ganho pode ser modesto, por isso o Passo 6 mede antes e depois.
- A trava `afirma_acao` precisa rodar por frase antes de falar (Passo 3), senão uma mentira já foi dita.
- `[servidor] streaming` nasce `false` no repo; o Samuel liga no `config.toml` local.

**Resumo (Telegram):**
- Plano da Fase 2 pronto em `docs/plans/2026-12-18-fase2-streaming.md` (6 passos).
- Gemini começa só pelo Passo 1 (streaming do Gemini em `llm_nuvem.py` + testes).
- Risco: com `max_frases = 2` o ganho de latência pode ser pequeno; será medido no Passo 6 (você, com microfone real).
- Nenhuma decisão sua agora.
