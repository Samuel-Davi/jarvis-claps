# Extensão local — Jarvis Música (Manifest V3)

Faz o comando *"toca `<música>`"* do `jarvis-claps` reutilizar a aba do YouTube Music
que já está aberta/tocando no Chrome, sem abrir uma aba nova a cada música.

## Instalação (uma vez)
1. Abra `chrome://extensions` no Google Chrome.
2. Ative **Modo do desenvolvedor** (canto superior direito).
3. Clique em **Carregar sem compactação** e selecione esta pasta (`extensao-musica/`).

## Segurança e funcionamento
- Conecta apenas em `http://127.0.0.1:8767` (long-polling local).
- Só aceita IDs de vídeo válidos (`^[A-Za-z0-9_-]{11}$`) e só navega para `https://music.youtube.com/watch?v=<id>`.
- Permissões mínimas: `tabs`, `alarms` e `scripting` restrita apenas a `https://music.youtube.com/*` (só pausa o vídeo/limpa o aviso `Leave site?` antes de trocar a faixa; não lê cookies nem acessa outros sites).
- Se a extensão não estiver carregada ou o Chrome estiver fechado, o Jarvis volta automaticamente a abrir pelo comando normal.
