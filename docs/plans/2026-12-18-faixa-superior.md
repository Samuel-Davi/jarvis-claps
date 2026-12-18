# Faixa superior do Jarvis + abertura e respostas mais rápidas — plano

> **Status: APROVADO em 2026-12-18.** Decisões: D1 = (a) extensão do GNOME Shell;
> D2 = (b) `[faixa] mostrar_pedido`, desligado por padrão; D3 = faixa só de leitura na v1,
> botões na v2 (Fase 4); D4 = `[sessao] abertura = "rapida"`; D5 = `apos_palmas = false`
> em teste por 1 dia (só no `config.toml` local).
>
> **Para agentes:** use superpowers:executing-plans (ou subagent-driven-development) fase a fase.
> Regras do CLAUDE.md valem: mostrar o diff antes de aplicar, **não** fazer `git add`/commit (o
> usuário commita), testes com `JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest` (unittest,
> não pytest), código novo testado com `tests/microfone_falso.py` (`trocar()` nos patches), nunca
> microfone real nem Chrome nos testes, não rodar `claps.py` à mão com o serviço ativo (pausar com
> `jarvis-escuta`), não instalar nada sem aprovação, medir o disco antes/depois (parar acima de 90%),
> nunca imprimir perfil/vocabulário/tokens/chaves, nunca alterar `~/.openjarvis`.

## Referência: o que o vídeo mostra (Instagram `kobi.ia`, 56 s, assistido em 2026-12-18)

Uma "ilha" escura no **topo central da tela**, por cima de tudo, sem cobrir o resto:

| Estado | Aparência | Momento |
|---|---|---|
| Ociosa | Pílula fina com ícone + "Thunderstruck – AC/DC" (o que está tocando) | 00:00, 00:49 |
| Ouvindo | Pílula maior: ponto vermelho + "Fale…", barras de nível de áudio, botões ✕ / expandir / fechar; borda verde brilha quando há voz | 00:01–00:08 |
| Pensando | Pílula vazia (só a cápsula escura) | 00:09, 00:21 |
| Confirmação | Cartão expandido: foto, "WhatsApp · posso mandar?", nome, a mensagem num balão verde, linha "ouvindo… pode falar", botões **Não** / **Sim, manda** | 00:11–00:14 |
| Escolha | Cartão "Qual Gabriel?" com lista de 3 contatos (foto + nome + ›) | 00:22–00:25 |
| Feito | Pílula "WhatsApp · enviado ✓" | 00:16–00:19 |
| Pergunta | Pílula com o texto falado ("Qual a previsão do tempo aqui hoje?") e "…" animado | 00:53–00:55 |
| Mídia | Cartão "Highway to Hell – AC/DC" com capa e barra de progresso, depois volta à pílula | 00:45–00:47 |

O que dá a sensação de rapidez: o pedido sai de uma vez ("Jarvis, próxima música") sem saudação
nem bipe; a confirmação aceita voz **ou** clique; a faixa troca de estado na hora, antes da voz.

## Estado atual (ancorado em código)

- `tela.py` serve `tela.html` (anéis em canvas) e `/eventos` (SSE: `estado`, `info`, `legenda`,
  `nivel`). A janela é o Chrome `--app` aberto **só quando a sessão começa**
  (`executar_sessao` → `tela.abrir_janela()`), 360×360 no canto superior direito.
  Em GNOME 50 **Wayland** o Chrome não fica "sempre no topo" sozinho (só Alt+Espaço manual).
- Abertura da sessão (`sessao_voz.executar_sessao`): sem `pedido_inicial`, fala a
  `saudacao(cfg)` inteira ("Boa tarde, senhor. Em que posso ajudar?"), roda `resumo_do_dia()`,
  toca o bipe e só então ouve; `descartar_abertura_s = 1.5` e `descartar_apos_bipe_s = 0.3`.
- `[despertar] apos_palmas = true`: "Jarvis…" só funciona depois da 1ª sessão por palmas
  desde o último restart.
- Fim da fala: `[gravacao] silencio_s = 1.5` (o despertar usa 0.8).
- LLM sem streaming: `cliente_llm.py` e `llm_nuvem.py` mandam `"stream": False`; a voz só
  começa depois da resposta inteira.
- Regra de privacidade em vigor: a tela **nunca** recebe o texto do usuário (docstring de `tela.py`,
  `Tela.mensagem` descarta `quem != "jarvis"`).
- Já existe `midia.py` (`executar`, `_formatar_tocando`) e a pasta `extensao-musica/`.
- Monitores: HDMI-1 primário 1920×1080 (+1920+0) e eDP-1.

## Decisões para o usuário (responder antes de executar)

**D1 — Como desenhar a faixa por cima de tudo no GNOME Wayland.**
- **(a) Recomendado: extensão própria do GNOME Shell** (`extensao-gnome/jarvis-faixa@jarvis-claps/`,
  GJS, sem download). Desenha dentro do próprio Shell: fica acima de todas as janelas e da tela
  cheia, não rouba foco, não aparece no Alt+Tab, posição exata no topo central do monitor
  primário. Lê o SSE `http://127.0.0.1:8765/eventos` com `Soup`. Custo: instalar = copiar a pasta
  para `~/.local/share/gnome-shell/extensions/` + `gnome-extensions enable`, e no Wayland a
  1ª ativação pede sair e entrar na sessão. Atualizações da extensão também pedem re-login.
- (b) Janela GTK4/Chrome via XWayland com `_NET_WM_STATE_ABOVE`: precisa de `wmctrl`/`xdotool`
  (não instalados), rouba foco, some atrás de app em tela cheia, borda/sombra do Mutter.
- (c) Notificações do GNOME (`notify-send`): sem estado contínuo nem barras de nível; não
  parece a ilha do vídeo.

**D2 — Mostrar o texto do usuário na faixa?** O vídeo mostra a pergunta transcrita
("Qual a previsão…"). Hoje a regra é nunca mostrar. Opções: (a) manter a regra — a faixa mostra
"Fale…", níveis e só as falas do Jarvis; (b) mostrar a transcrição por `[faixa] mostrar_pedido`
segundos, só na faixa local (nunca no painel do celular nem em log). Recomendo **(b) desligado por
padrão**.

**D3 — Botões clicáveis (Sim/Não, escolher contato, ✕ encerrar).** Exigem a primeira **rota de
escrita** na `tela.py` (`POST /acao`). Proposta: só `127.0.0.1`, `Host` conferido, token aleatório
por boot em `~/.local/state/jarvis-claps/faixa.token` (0600) lido pela extensão, ações de uma lista
fechada (`sim`, `nao`, `escolher:<n>`, `encerrar`, `calar`), nunca texto livre. Ou adiar e fazer a
faixa só de leitura na v1. Recomendo **só leitura na v1**, botões na v2.

**D4 — Abertura sem saudação.** Proposta: com `[sessao] abertura = "rapida"`, palmas abrem com
um som curto (o bipe) e a faixa em "Fale…", sem frase falada; o resumo do dia continua na 1ª
sessão do dia. `"completa"` mantém o comportamento atual.

**D5 — Despertar por voz desde o boot** (`[despertar] apos_palmas = false`). Mais rápido, mas a
TV/conversas podem acordar o Jarvis sem a 1ª palma de "consentimento". Recomendo testar 1 dia.

## Fases

### Fase 0 — Linha de base (medir antes de mexer)
1. Pausar o serviço (`jarvis-escuta`), rodar `.venv/bin/python claps.py -v` e fazer 10 turnos
   curtos (hora, tempo, uma pergunta ao LLM). **Feito pelo usuário** (usa o microfone).
2. Copiar as linhas `⏱ turno` (só os números) para `docs/revisoes/2026-12-18-latencia-base.md`.
3. Medir também "palmas → pronto para ouvir" e "fim do 'Jarvis…' → resposta" (cronômetro ou
   timestamps novos no `-v`, ver Fase 1.4).
Critério: tabela com mediana de silêncio, STT, LLM, 1º áudio e total.

### Fase 1 — Abrir para ouvir mais rápido
1. `[sessao] abertura = "rapida"|"completa"` (padrão `"completa"` no repo). Em
   `executar_sessao`, no ramo sem `pedido_inicial`: com `"rapida"` não chamar
   `dizer(saudacao(cfg))`; `resumo_do_dia()` continua. Teste em `tests/test_sessao_fluxo.py`:
   com `"rapida"` a voz falsa não recebe a saudação e o 1º `mic.ouvir` acontece antes de qualquer fala.
2. Reaproveitar o microfone da escuta na sessão para não pagar o `descartar_abertura_s` (1,5 s)
   de novo: hoje `modo_escuta` fecha o `Microfone` e `executar_sessao` cria
   `EscutaContinua(Microfone(cfg), …)`. Passar o microfone já aberto (parâmetro novo
   `mic_aberto`), e só usar `fim_transitorio` quando o microfone for novo. Teste com o microfone
   falso: sessão aberta com `mic_aberto` não descarta os primeiros 1,5 s.
3. `[gravacao] silencio_s` 1.5 → 1.0 **só depois** da Fase 0 mostrar quanto cai em falsos cortes;
   deixar a mudança no `config.toml` local, não no repo, até o usuário aprovar.
4. `-v`: imprimir `⏱ abertura: palmas→ouvindo X s` e `despertar: fim da fala→1º áudio X s`.
Critério: palmas → "Fale…" ≤ 0,8 s; "Jarvis, que horas são" → 1º áudio ≤ 2 s (medidos no `-v`).

### Fase 2 — Respostas mais rápidas (streaming)
1. `llm_nuvem.Gemini`: modo `stream=True` (SSE da rota OpenAI do Gemini), gerador de pedaços de
   texto; com `tools`, manter `stream: False` (a escolha da ferramenta vem inteira).
2. `cliente_llm.conversar`: novo `conversar_stream(...)` que entrega frases completas (corte em
   `.?!` ou 120 caracteres) assim que chegam; a reserva para o local continua valendo se o
   1º pedaço não chegar em `timeout_s`.
3. `sessao_voz`: quando não há ferramenta, falar frase a frase (`dizer` por frase, interrupção
   por palmas/voz continua cortando tudo); a memória guarda o texto completo no fim.
4. A faixa passa para "falando" no 1º pedaço; a legenda acompanha a frase atual.
5. Testes: Gemini falso que entrega 3 pedaços com atraso → `dizer` chamado na 1ª frase antes do
   fim; falha antes do 1º pedaço → cai no local; interrupção no meio → resto descartado e fora da memória.
Critério: "1º áudio" do `⏱ turno` cai ≥ 40% em perguntas longas do LLM, sem regressão no
`evals/eval_ferramentas.py` (29/30) nem no roteador (77/77).

### Fase 3 — A faixa (extensão do GNOME Shell, se D1 = a)

> **Como ficou (2026-12-18):** em vez de um evento `faixa` novo, a extensão usa uma rota SSE
> própria `/faixa` (= `/eventos` + `pedido`), para o pedido nunca chegar ao painel do celular,
> que lê `/eventos`. A extensão deriva os modos do `estado` existente. Ociosa = o que está
> tocando (`playerctl`) ou oculta, fixo na v1 (sem GSettings). Sem Chrome: `[tela] abrir_janela
> = false` (chave já existente) em vez de `[tela] janela`.
1. `tela.py`: evento SSE novo `faixa` com `{modo, titulo, texto, icone, opcoes, tocando}`;
   `modo ∈ {ociosa, ouvindo, pensando, falando, confirmar, escolher, feito, midia}`. Derivado do
   estado atual + métodos novos `Tela.cartao(...)` e `Tela.tocando(...)`. `/eventos` continua
   igual para `tela.html` e o painel.
2. `extensao-gnome/jarvis-faixa@jarvis-claps/` com `metadata.json` (`shell-version: ["50"]`),
   `extension.js` (GJS/ESM), `stylesheet.css`:
   - `St.BoxLayout` adicionado com `Main.layoutManager.addTopChrome(widget, {affectsStruts: false})`,
     centrado no topo do monitor primário, 6 px abaixo do painel; pílula 280×34 px, cartão até
     420×180 px; animação de largura/altura com `widget.ease({duration: 180})`.
   - Conexão SSE com `Soup.Session` em `127.0.0.1:8765`, reconexão a cada 3 s, some (opacidade 0)
     se o serviço cair; nunca mostra erro com conteúdo.
   - Barras de nível: 5 `St.Widget` com altura vinda de `nivel.v`.
   - Ociosa: mostra `tocando` (título – artista de `midia._formatar_tocando`, já existente) ou só um
     ponto discreto; opção `[faixa] ociosa = "ponto"|"tocando"|"oculta"`.
   - v1 sem cliques (`reactive: false`, os cliques passam para a janela de baixo) — ver D3.
3. `[tela] janela = "faixa"|"chrome"|"nenhuma"`: com `"faixa"`, `executar_sessao` não chama
   `abrir_janela()` (some o custo de abrir o Chrome a cada sessão).
4. Instalação (com aprovação): `cp -r extensao-gnome/jarvis-faixa@jarvis-claps ~/.local/share/gnome-shell/extensions/`,
   `gnome-extensions enable jarvis-faixa@jarvis-claps`, sair e entrar na sessão. Nada é baixado.
5. Testes Python: `tests/test_tela_faixa.py` (SSE entrega `faixa` na ordem certa; texto do usuário
   nunca aparece com D2 = a). A extensão é testada à mão pelo usuário: `journalctl --user -f -o cat /usr/bin/gnome-shell`
   mostra erros dela.
Critério: faixa visível acima de um app em tela cheia, sem roubar foco, mudando de estado em
< 100 ms após o evento.

### Fase 4 — Cartões de confirmação e escolha (se D3 aprovar botões)
1. `permissao_voz.atender_permissao` publica `Tela.cartao("confirmar", titulo, texto)` e escuta
   voz **e** a fila de cliques; o que vier primeiro vale.
2. `tela.py`: `POST /acao` com as regras de D3; responde 204; ação desconhecida = 400 sem eco.
3. Extensão: botões `St.Button` só nos cartões (o resto continua sem reagir a clique), atalhos
   Enter = Sim, Esc = Não quando o cartão está aberto.
4. Escolha ("Qual Gabriel?"): só quando houver uma ferramenta que devolva várias opções; fora do
   escopo deste plano até existir envio de mensagens.
Critério: aprovar um pedido do `mcp_voz` por clique e por voz, nos dois casos uma única execução.

## Fora do escopo
- Enviar mensagens pelo WhatsApp (o vídeo faz; aqui só existem os avisos de leitura).
- Fotos de contatos, capa do álbum.
- Mudar o modelo de STT ou de LLM.

## Ordem sugerida
Fase 0 → Fase 1 (ganho imediato, só Python) → Fase 3 v1 só leitura → Fase 2 → Fase 4.
