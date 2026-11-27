# Extensão local — Jarvis Música (Manifest V3)

Integra o Google Chrome ao `jarvis-claps` via ponte local (`127.0.0.1:8767`):
- **Reutiliza a aba do YouTube Music** ao pedir *"toca `<música>`"*, sem abrir uma aba nova a cada faixa.
- **Abre e fecha abas criadas pelo Jarvis** (atalhos de site, pesquisas e aba de música criada por ele), usando `chrome.tabs.remove` apenas nos `tabId`s abertos pelo próprio Jarvis e sempre com confirmação por voz.

## Instalação / atualização
1. Abra `chrome://extensions` no Google Chrome.
2. Ative **Modo do desenvolvedor** (canto superior direito).
3. Na primeira vez, clique em **Carregar sem compactação** e selecione esta pasta (`extensao-musica/`).
4. Ao atualizar de uma versão anterior sem `"key"`, remova o cartão antigo e carregue a pasta novamente para fixar o ID da extensão (`biieimpcignadkogmbpkifjhicondkak`); em atualizações futuras, basta clicar em recarregar (↻).

## Segurança e funcionamento
- Conecta apenas em `http://127.0.0.1:8767` (long-polling local); o servidor recusa `Host` fora de `127.0.0.1:<porta>`/`localhost:<porta>`, exige `Origin: chrome-extension://biieimpcignadkogmbpkifjhicondkak`, exige `Content-Type: application/json` no `/ack` e só aceita `/ack` para o `seq` pendente atual.
- Ordens expiradas são descartadas tanto no servidor quanto na extensão (`expira_em`), evitando abrir abas duplicadas após fallback.
- Um `sessao` em `chrome.storage.session` acompanha cada poll e muda automaticamente quando o Chrome reinicia, limpando o registro antigo de abas sem corrida com `onStartup`.
- Nunca fecha abas abertas manualmente nem abas reaproveitadas para outro site: o `jarvis-claps` guarda o host de origem de cada `tabId` criado por ele e a extensão confirma o host antes de fechar.
- Permissões mínimas: `tabs`, `alarms`, `storage` (apenas sessão local da extensão) e `scripting` restrita a `https://music.youtube.com/*`.
- Se a extensão não estiver carregada ou o Chrome estiver fechado, abrir sites e músicas volta automaticamente para o `xdg-open`.
