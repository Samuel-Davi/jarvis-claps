# Avisos do WhatsApp por voz — design

## Por quê
Ideia do vídeo do @kobi.ia: o Jarvis avisa no PC quando chega mensagem no WhatsApp. O usuário
quer **só o aviso de quem mandou**, sem o Jarvis responder (responder, mesmo com aprovação, traz
risco de banimento do número).

## Objetivos
- Mensagem nova no WhatsApp do celular → o Jarvis fala "Mensagem do João" quando estiver livre
  (fila de avisos existente; nunca fala por cima de uma sessão).
- Várias mensagens seguidas da mesma conversa viram um aviso só ("3 mensagens do João").

## Fora do escopo (não-objetivos)
- Responder, enviar ou marcar como lida. Nenhum código de envio existe.
- Ler o texto da mensagem em voz alta (decisão do usuário: só quem mandou).
- Outros apps do celular (fácil de estender depois, mas não agora).

## Anti-objetivos (falhou mesmo funcionando, se…)
- O texto da mensagem aparecer no journald, em arquivo, na tela ou for para o LLM.
- Um grupo movimentado encher a fila e o Jarvis não parar de falar.
- Qualquer coisa conversar com o protocolo do WhatsApp.

## Abordagens consideradas
1. **Espelhar as notificações do celular (escolhida pelo usuário).** App KDE Connect no Android +
   extensão GSConnect no GNOME. Risco de banimento zero, respeita conversas silenciadas, quase sem
   RAM. Exige celular no mesmo Wi-Fi e só vê o que o celular notifica.
2. Baileys (Node), só leitura, como aparelho vinculado: funciona com o celular longe, mas tem algum
   risco de banimento e guarda no PC uma sessão com acesso total à conta.
3. whatsapp-web.js: como a 2, com um Chrome escondido (300–500 MB). Descartada.

## Como funciona (decidido)
- O GSConnect mostra cada notificação do celular com `Gio.Application.send_notification`
  (app id `org.gnome.Shell.Extensions.GSConnect`, id `<aparelho>|<id Android>`), que no GNOME 50
  vira a chamada D-Bus `org.gtk.Notifications.AddNotification` para o `gnome-shell` (conferido:
  o dono do nome é o gnome-shell). Título = nome do app ("WhatsApp"); corpo = `"<título>: <texto>"`
  vindo do Android, em que o título é quem mandou (ou "Grupo: Fulano").
- Novo módulo **`notificacoes.py`** no jarvis-claps (sem dependências: `subprocess` + `json`):
  - roda `busctl --user monitor --json=short --match "type='method_call',interface='org.gtk.Notifications',member='AddNotification'"`
    numa thread, com argv fixo e sem shell; reinicia com backoff se o `busctl` cair;
  - aceita só app id do GSConnect **e** título exatamente "WhatsApp" (lista em config);
  - extrai quem mandou = trecho antes do primeiro `": "` do corpo; o resto do corpo é descartado
    na hora, sem ir para variável de longa duração, log ou exceção;
  - ignora notificações-resumo (corpo sem `": "`, ou "N mensagens", "WhatsApp Web", chamadas);
  - agrupa por remetente numa janela de `juntar_s` (padrão 20 s) e manda um aviso só;
  - limite de avisos por minuto (padrão 3) contra grupos ou spam;
  - entrega por `avisos.receber(texto, "normal")` (mesmo caminho dos lembretes).
- Iniciado em `claps.modo_escuta`, ao lado do disparador de lembretes, só com
  `[notificacoes] ativo = true` e com a fila de avisos no ar.
- O journald só registra a categoria ("aviso whatsapp"), nunca o nome nem o texto.

## Config
```toml
[notificacoes]
ativo = false          # liga depois de instalar KDE Connect (celular) e GSConnect (PC)
apps = ["WhatsApp"]    # título da notificação, igual ao nome do app no Android
juntar_s = 20          # mensagens da mesma conversa nesta janela viram um aviso
max_por_minuto = 3
```

## Instalação (feita pelo usuário, com aprovação)
- Celular: app KDE Connect (F-Droid ou Play Store), parear com o PC, permitir "Sincronizar
  notificações" e marcar o WhatsApp.
- PC: extensão GSConnect (`gnome-shell-extension-gsconnect` do apt ou extensions.gnome.org).

## Testes
- `tests/test_notificacoes.py` com linhas JSON gravadas do `busctl` (sem D-Bus real): filtro por
  app id e título, extração do remetente, resumos ignorados, agrupamento, limite por minuto,
  garantia de que o texto nunca aparece na saída nem no aviso, reinício do `busctl`.
- Teste manual pelo usuário depois da instalação.

## Fica para quem implementar
- Ajustar os padrões de resumo do WhatsApp com notificações reais (podem variar por idioma e
  versão do app); o formato exato da linha JSON do `busctl` para a assinatura `(sa{sv})`.
