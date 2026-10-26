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
- Serviços: `systemctl --user status jarvis-api jarvis-claps`; log: `journalctl --user -u jarvis-claps -f`; pausar/retomar: `jarvis-escuta`.
- À mão (pause o serviço antes): `.venv/bin/python claps.py -v`.
- Sem microfone: `--testar-servidor`, `--testar-voz "texto"`, `--testar-stt arquivo.wav`; código novo com microfone falso.
- A API do OpenJarvis usa `~/.openjarvis/src/.venv/bin/jarvis` (o `jarvis` do PATH não sobe o servidor).

Contexto completo do projeto (arquitetura, decisões, armadilhas, pendências): `docs/contexto.md`.
