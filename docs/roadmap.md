# Roadmap e Ideias Futuras — jarvis-claps

Criado em: 2026-11-25.
Baseado na arquitetura atual (Ubuntu + GNOME Wayland + PipeWire + OpenJarvis/Ollama + Gemini + Piper/Fish + MCP + RAG FTS5).

---

## 1. Resumo do que o Jarvis já faz hoje

- **Ativação e sessão:** duas palmas (troca automática fone/microfone interno), sessão contínua, saudação por horário, interrupção por palmas ou voz (com fone), repetir última fala, pedidos compostos na mesma fala (até 4 partes) e encerramento por voz, palmas ou inatividade.
- **Ações rápidas sem LLM:** abrir programas/sites fixos (`[comandos.*]`), pesquisar no Google, calculadora por voz (AST segura), hora atual por extenso, agenda de aulas (`agenda.toml`) e rotina do Routinely (só leitura, cache em segundo plano, resumo automático na 1ª sessão do dia e filtro por período).
- **Memória e notas:** memória persistente entre sessões (`memoria.jsonl`) com confirmação falada; RAG local incremental com SQLite FTS5 + BM25 (`rag.db`) sobre `docs/` e `README.md`.
- **LLM, skills e ferramentas:** Gemini na nuvem com controle de cota (`cota_nuvem.json`) e fallback automático para `qwen3.5:4b` local; roteador de skills (`apps`, `pesquisa`, `pc`, `audio`, `notas`, `conversa`); ferramentas `abrir_programa`, `pesquisar_na_internet`, `estado_do_pc` (bateria, RAM, CPU, disco, GPU) e `volume` (`wpctl`).
- **Áudio, tela e MCP:** STT local `faster-whisper` (`large-v3-turbo` GPU + fallback `small` CPU), voz Fish Audio com fallback no Piper, tela visual HTTP+SSE (`127.0.0.1:8765`), servidor MCP `jarvis-voz` + fila local (`127.0.0.1:8766`), serviços `systemd` e atalho `jarvis-escuta`.

---

## 2. Análise de viabilidade das ideias propostas

### 2.1. Adicionar itens no Routinely (com cuidado)
- **Viabilidade:** Real e muito viável (depende de o backend do Routinely expor endpoints `POST` de escrita).
- **Como fazer:** criar ferramentas estruturadas (`criar_tarefa`, `criar_compromisso`) que extraem título, data e horário, validam tudo em Python e passam por **confirmação falada obrigatória** (mesmo padrão de `memoria_fatos.Confirmacao`).
- **Cuidados obrigatórios:**
  - Repetir título, data e hora antes de enviar o `POST`; cancelar em negação, dúvida ou timeout.
  - Começar apenas com criação (sem `DELETE` nem edição em massa) e escopo restrito no token, se possível.
  - Proteção contra duplicação (idempotência / checagem no cache) caso a API no Render demore para acordar.
  - Atualizar a instrução de "só leitura" em `config.toml` (`[ferramentas] system_prompt`) e nos evals.

### 2.2. Dar confirmações ao Claude Code Desktop e Antigravity Desktop
- **Viabilidade:** Real e viável via **Hooks oficiais** (evitar simulação de cliques/teclado, que o Wayland bloqueia e é inseguro).
- **Como fazer:**
  - **Claude Code (CLI e Desktop):** usar o hook `PermissionRequest` em `~/.claude/settings.json` (dispara igualmente no Desktop e no terminal, apenas quando há pedido real de permissão). O script do hook envia o pedido ao servidor local do Jarvis (`127.0.0.1:8766`, estendendo `mcp_voz.py`), o Jarvis lê a ação em voz alta, escuta a resposta e devolve `allow` ou `deny`.
  - **Antigravity (CLI, IDE e Desktop):** usar `hooks.json` com `PreToolUse` (retorna `allow`, `deny`, `ask` ou `force_ask`, com timeout configurável). Como `PreToolUse` roda antes de qualquer chamada que casar com o `matcher`, filtrar apenas ferramentas sensíveis (ex.: `run_command`) e devolver `"ask"` em caso de timeout para cair na confirmação visual padrão.
- **Cuidados obrigatórios:** exigir frase inequívoca de aprovação (ex.: *"aprova, Jarvis"* / *"pode rodar"*) e sempre retornar `"ask"` (nunca aprovar) em timeout, ruído ou baixa confiança do STT.

### 2.3. Fechar o que ele abriu
- **Viabilidade:** Parcialmente real — muito confiável para apps nativos, limitado para abas de navegador.
- **Apps nativos independentes:** `sessao.executar_comando` já usa `systemd-run --user --scope`. Dando um nome de unidade controlado (`--unit=jarvis-app-<nome>-<id>`) e rastreando os escopos abertos pelo Jarvis em memória, basta chamar `systemctl --user stop <unit>.scope` para encerrar o app de forma limpa no GNOME Wayland.
- **Limitações:**
  - Abas abertas no Chrome já em execução (`google-chrome URL` ou `xdg-open URL`) são repassadas ao processo principal do navegador e o processo disparado termina na hora — não existe PID isolado da aba.
  - O mesmo vale para janelas extras em apps de instância única (ex.: VS Code já aberto).
- **Caminho para abas:** extensão leve própria no Chrome (via Native Messaging) ou abrir sites específicos em janela `--app=` com perfil isolado.

### 2.4. Abrir mais sites ou apps
- **Viabilidade:** 100% real e já suportado hoje.
- **Como fazer:** adicionar entradas em `[comandos.<nome>]` no `config.toml` (lidas automaticamente por `sessao.py`, `ferramentas.py` e `skills.py`).
- **Melhoria:** suportar um arquivo opcional `comandos.local.toml` (fora do git, como o `agenda.toml`) para atalhos pessoais não ficarem no `config.toml` versionado.

### 2.5. Pesquisar dentro dos sites (ex.: colocar um filme no Disney+)
- **Viabilidade:** Depende do site.
  - **Sites com busca por URL (YouTube, Spotify web, GitHub, Wikipedia, Mercado Livre, Amazon, Netflix `/search?q=`):** 100% real e simples — estender `[pesquisa]` em `acoes.py`/`config.toml` para suportar múltiplos buscadores com URL fixa + `quote_plus`.
  - **Disney+ e SPAs sem parâmetro de busca na URL:** o Disney+ não aceita `?q=...` (tem apenas `/search` vazio ou links por ID interno). Opções:
    1. **Simples (80/20):** abrir busca no Google com `site:disneyplus.com <filme>` ou abrir `/search` direto.
    2. **Completa (recomendada se quiser dar play):** extensão própria leve no Chrome (Native Messaging), que também resolve o fechamento de abas.
    3. **Playwright/CDP:** mais pesado, conflita com o perfil aberto do Chrome e quebra com mudanças de HTML/DRM.

### 2.6. Mexer nos apps (ex.: conectar a uma call específica do Discord)
- **Viabilidade:** Real apenas quando o app expõe API, IPC ou D-Bus; inviável/frágil para automação genérica de tela no Wayland.
- **Discord:**
  - **Deep link (`discord://guilds/<guild_id>/channels/<channel_id>`):** fácil de mapear canais favoritos no config, mas no cliente desktop atual costuma apenas focar/abrir o canal sem garantir entrada automática na call.
  - **Discord Local IPC/RPC (`/run/user/<uid>/discord-ipc-0`):** suporta `SELECT_VOICE_CHANNEL` e `SET_VOICE_SETTINGS`, mas exige app no Discord Developer Portal + OAuth2 com escopo `rpc` (que possui restrições da API e precisa de PoC prática antes de virar dependência).
- **Apps com integração nativa excelente no Linux/GNOME:**
  - Players de mídia (Spotify, Chrome/YouTube, VLC) via **MPRIS / `playerctl`**.
  - Controles do sistema via `brightnessctl`, `bluetoothctl`, `gsettings`, `loginctl`.

### 2.7. Acordar só chamando "Jarvis" após a 1ª sessão por palmas
- **Viabilidade:** 100% real e muito viável (já tem toda a base de áudio e STT no projeto).
- **Como fazer (2 opções):**
  1. **Zero dependências novas (recomendado para a Fase 1):** após a 1ª sessão aberta por palmas, o `modo_escuta` passa a aceitar **palmas OU voz**. O microfone já lê blocos de 20 ms: quando o RMS suavizado detecta fala curta, roda o **Silero VAD + Whisper já carregado** (~0,2–0,3 s na GPU). Se reconhecer `"jarvis"` com boa confiança, abre a sessão — podendo inclusive já executar um pedido dito na mesma frase (*"Jarvis, que horas são?"*).
  2. **Motor dedicado de wake-word (`openWakeWord` via `onnxruntime`, evolução opcional):** roda contínuo na CPU (~1–2% com 1 thread) sem acordar a GPU com conversas/vídeos de fundo. Observação: no Python 3.13 precisa rodar em modo ONNX puro (sem `tflite-runtime`), e o modelo pronto é `hey_jarvis` (pronúncia inglesa; para `"jarvis"` puro em pt-BR, calibrar limiar ou treinar modelo ONNX próprio).
- **Cuidados:** em ambiente barulhento/com vídeos tocando, a Opção 1 aciona o Whisper com mais frequência; incluir um comando para voltar ao modo "só palmas" (ex.: *"volta para palmas"* / *"modo espera"*) e manter filtro de `logprob` contra falsos disparos.

---

## 3. Novas ideias sugeridas

1. **Timers, alarmes e lembretes locais por horário:** armazenamento em SQLite + thread de disparo usando a fila de avisos do `mcp_voz.py` (nunca interrompe uma sessão ativa).
2. **Controle universal de mídia (MPRIS / `playerctl`):** play, pause, próxima, anterior e *"o que está tocando?"* em qualquer player compatível.
3. **Controle expandido do PC (Linux/GNOME):** brilho da tela, conectar/desconectar fone Bluetooth, alternar modo Não Perturbe, bloquear tela e suspender (com confirmação falada).
4. **Previsão do tempo falada direto:** consulta leve (ex.: Open-Meteo, sem chave) respondendo em 1 frase curta sem abrir navegador.
5. **RAG expandido:** incluir vault do Obsidian em `[rag] pastas`, suporte futuro a leitura de PDFs e consultas só-leitura de status Git dos projetos locais.
6. **Voz e latência (de `docs/contexto.md`):**
   - Streaming do LLM falando frase a frase assim que a 1ª frase fechar.
   - Avaliar TTS local mais natural que o Piper (ex.: Kokoro ONNX, se couber no orçamento de RAM/VRAM com boa voz pt-BR).
7. **Fluxo dev integrado:** perguntar qual agente está aguardando resposta e disparar rotinas locais seguras de uma lista fechada (ex.: rodar testes de um projeto cadastrado).
8. **Google Calendar / Tasks:** segundo adaptador de agenda/rotina (mesma regra: escrita só com confirmação falada e credenciais fora do git).
9. **Acesso pelo celular (futuro distante):** via Tailscale/WireGuard + autenticação, sem expor `127.0.0.1` na rede aberta.

---

## 4. Roadmap sugerido por fases

### Fase 1 — Ganhos rápidos (alto uso diário, baixo risco)
- [x] Ativação por palavra de despertar (`"Jarvis"`) após a 1ª sessão iniciada por palmas (usando RMS + Silero VAD + Whisper local, mantendo palmas como alternativa e comando para voltar ao modo "só palmas").
- [x] Suporte a `comandos.local.toml` (fora do git) para adicionar mais sites e apps pessoais.
- [x] Multi-pesquisa por site (`[pesquisa.sites]`: YouTube, GitHub, Wikipedia, Spotify, etc.).
- [x] Controle universal de mídia via MPRIS (`playerctl`: pausar, continuar, próxima, anterior, o que está tocando).
- [x] Timers e lembretes locais com aviso falado pela fila de `mcp_voz.py`.
- [x] Fechar apps nativos abertos pelo Jarvis via `systemd-run --user --scope` nomeado.
- [ ] Previsão do tempo falada direto (Open-Meteo). *(código pronto em `feat/briefing-dia`, sem commit)*

### Fase 2 — Integração Dev e Controle do PC
- [x] Confirmação por voz para **Claude Code** (hook `PermissionRequest`) via `127.0.0.1:8766`.
- [x] Confirmação por voz para **Antigravity** (hook `PreToolUse`, filtrado em tools sensíveis e fallback `"ask"`).
- [x] Controle de PC expandido: fone Bluetooth (`bluetoothctl`), Não Perturbe (`gsettings`), bloquear tela (`loginctl`) e desligar/reiniciar com confirmação. *(brilho descartado: o GNOME 50.1 não expõe `Power.Screen`)*
- [x] Correções menores já registradas em `docs/revisoes/2026-11-24-diagnostico-lotes-2-e-3.md` (mascarar fatos da memória no log quando o LLM os reutiliza, DST no reset de cota e releitura da cota compartilhada).

### Fase 3 — Escrita na Rotina, Extensão Chrome e Apps
- [ ] Escrita segura no **Routinely** (criar tarefa/compromisso com confirmação falada obrigatória e idempotência).
- [ ] Integração com o **Segundo Cérebro** e o **Fluxo** (mesmas regras do Routinely: escrita só com confirmação falada obrigatória e idempotência).
- [ ] Extensão leve própria no Chrome (Native Messaging) para:
  - [x] Fechar abas abertas pelo Jarvis. *(feito na Fase 1 com extensão MV3 e ponte HTTP `127.0.0.1:8767`, sem Native Messaging)*
  - [ ] Pesquisar/abrir conteúdo em sites SPA sem URL de busca (ex.: Disney+).
- [ ] PoC do **Discord** (testar deep link vs IPC/RPC local para entrar em canais de voz favoritos).

### Fase 4 — Latência, Voz e Expansão
- [x] Streaming de resposta do LLM frase a frase para reduzir latência percebida. *(ligado; sem ganho medido: 3,62 s → 3,61 s)*
- [ ] Reduzir a espera do silêncio e o tempo não medido da voz (`docs/plans/2026-12-26-latencia-silencio-voz.md`).
- [ ] Avaliação de novo TTS local de maior naturalidade em pt-BR.
- [ ] Integração do vault do Obsidian no RAG FTS5 (e eventual suporte a PDFs).
- [ ] Adaptador Google Calendar / Tasks (com confirmação falada para escrita).
- [ ] Acesso remoto autenticado pelo celular (Tailscale/VPN).
