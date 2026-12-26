# jarvis-claps

Ativador por palmas e voz para o OpenJarvis local. Trabalhe só nesta pasta.

## Regras
- Responda em português. Não invente: cite arquivo e linha, ou diga "não encontrei".
- Nunca altere ~/.openjarvis nem o clone do OpenJarvis; só leia. Mudanças de config dele só com minha aprovação.
- Mostre o diff completo antes de aplicar. Não faça git add nem commit; eu faço.
- Não instale nada nem baixe modelos sem aprovação. Meça o disco antes e depois; pare se passar de 90%.
- Nunca use o microfone nem abra o Chrome nos testes; use o microfone falso.
- Nunca imprima o conteúdo de perfil, vocabulário, tokens ou chaves.
- O serviço systemd roda desta pasta; não rode o claps.py à mão com o serviço ativo.

## Rodar e testar
- Código em `src/jarvis_claps/` (`audio/`, `sessao/`, `llm/`, `acoes/`, `integracoes/`); imports absolutos (`from jarvis_claps.acoes import midia`). `claps.py` e `mcp_voz.py` na raiz são só entradas; dados e `config.toml` ficam na raiz.
- Serviços: `systemctl --user status jarvis-api jarvis-claps`; log: `journalctl --user -u jarvis-claps -f`; pausar/retomar: `jarvis-escuta`.
- À mão (pause o serviço antes): `.venv/bin/python claps.py -v`.
- Sem microfone: `--testar-servidor`, `--testar-voz "texto"`, `--testar-stt arquivo.wav`; código novo com microfone falso.
- A API do OpenJarvis usa `~/.openjarvis/src/.venv/bin/jarvis` (o `jarvis` do PATH não sobe o servidor).

Contexto completo do projeto (arquitetura, decisões, armadilhas, pendências): `docs/contexto.md`.

# Regras de Continuidade e Memória

- Sempre que finalizar um bloco lógico de código, encontrar um erro crítico ou antes de encerrar/pedir novas instruções, registre os aprendizados no `claude-mem`.
- **Sincronização com VS Code:** Além do `claude-mem`, mantenha sempre atualizado o arquivo `.context/session.md` com:
  1. Tarefa atual e objetivo imediato.
  2. Arquivos alterados recentemente e por quê.
  3. Próximo passo exato a ser executado.
  4. Decisões arquiteturais ou bloqueios pendentes.

## Handoff entre agentes
- Este repositório é usado por mais de um agente (Claude Code, Copilot, Antigravity). As regras deste arquivo valem para todos.
- No início: leia .context/session.md e o git log -5.
- Ao terminar uma tarefa ou ao pedido de handoff: atualize .context/session.md (máximo 20 linhas: feito, pendente, próximo passo exato, bloqueios). Nada de dados pessoais, logs com falas do usuário, tokens ou chaves.
- Respostas curtas: conclusões e o que mudou; diff completo só quando pedido.

## Fluxo com o agentbridge (Claude planeja e revisa; Gemini implementa)
Quando o turno vier do orquestrador do Telegram (prompt "É a sua vez (TURN: CLAUDE)"), siga `COMUNICACAO.md` e o papel abaixo. Fora dele, as regras acima valem como sempre.
- Papel do Claude: transformar o pedido do Samuel em plano, responder às dúvidas do Gemini e revisar o que ele implementou. Não implemente código de produto; no máximo corrija planos e documentos.
- Planos: escreva em `docs/plans/AAAA-MM-DD-<tarefa>.md`, autocontidos (arquivos e linhas, passos pequenos, testes esperados, critério de pronto). No Log, peça um passo ou fase por vez.
- Revisão: leia o diff do turno do Gemini (`git log`, `git show`, `git diff`), confira contra o plano e as regras deste arquivo, e responda com `[REVISÃO]` aprovando ou listando correções numeradas (arquivo:linha, problema, o que fazer). Você não roda testes neste modo: confira os números que o Gemini colou e peça a suíte quando faltar.
- Use `STATUS: NEEDS_HUMAN` (e diga a pergunta no resumo) para tudo que as regras acima reservam ao Samuel: instalar ou baixar algo, mexer no `~/.openjarvis`, reiniciar o serviço, testar com microfone real, mudar o que ele já decidiu ou aprovar um plano novo. Use `STATUS: DONE` quando a revisão final aprovar a tarefa.
- O orquestrador faz commit e push ao fim de cada turno; os agentes não rodam git add, commit nem push.
- Com o agentbridge, `COMUNICACAO.md` substitui o `.context/session.md` (que é ignorado pelo git e não chega ao outro agente).
