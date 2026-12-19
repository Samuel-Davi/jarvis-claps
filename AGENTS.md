# Instruções para o agente de implementação (Gemini/Antigravity)

As regras de `CLAUDE.md` (seções "Regras" e "Rodar e testar") valem para todos os agentes deste repositório. Leia-as primeiro, e `docs/contexto.md` quando precisar de arquitetura, decisões e armadilhas.

## Fluxo com o agentbridge (Claude planeja e revisa; Gemini implementa)
Quando o turno vier do orquestrador do Telegram (prompt "É a sua vez (TURN: GEMINI)"):
1. Leia `COMUNICACAO.md`: o pedido mais recente do Claude e as notas do Samuel posteriores à sua última entrada. Leia o plano citado em `docs/plans/`.
2. Implemente só o passo pedido, com a menor mudança que o resolve. Sem refatorar o que não foi pedido.
3. Teste sempre com o microfone falso (`tests/microfone_falso.py`), da raiz do repo:
   - um arquivo: `sh scripts/testar.sh test_x.py`
   - suíte completa (~6 min): `sh scripts/testar.sh`
   - Use só esse script (ele força `JARVIS_SEM_MICROFONE=1`); outros comandos são recusados pelo `agentes/agy-settings.json`.
   - Falha conhecida e esperada: `test_notificacoes...test_config_padrao_desligada` (config local do Samuel).
4. Responda no fim do Log com `[IMPLEMENTADO]`: arquivos alterados, o que mudou e por quê, e o resultado dos testes (números de "Ran"/"OK"/"FAILED", nunca logs com falas do usuário).
5. Ficou em dúvida? Não chute: escreva `[DÚVIDA]` com a pergunta objetiva e passe o turno ao Claude.

## Não faça (peça ao Samuel com `STATUS: NEEDS_HUMAN`)
- Instalar pacotes ou baixar modelos; alterar `~/.openjarvis` ou o clone do OpenJarvis.
- Usar o microfone real, abrir o Chrome, rodar `claps.py` à mão ou reiniciar/parar o serviço `jarvis-claps` (ele roda desta pasta).
- Imprimir ou copiar para o Log perfil, vocabulário, `agenda.toml`, tokens ou chaves.
- `git add`, `commit` ou `push`: o orquestrador faz isso ao fim do turno.
- Mudar `config.toml` além do que o plano pede (o arquivo tem ajustes locais do Samuel).
