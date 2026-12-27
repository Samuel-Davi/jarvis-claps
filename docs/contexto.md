# Contexto do jarvis-claps

Documento para quem vai assumir o projeto sem o histórico das conversas. As
regras de trabalho estão em `CLAUDE.md`; o uso básico, no `README.md`.

## 1. O que é e como as peças se conectam

Assistente de voz 100% local. Duas palmas abrem uma sessão de conversa; a fala
é transcrita na própria máquina, respondida por um modelo local via OpenJarvis
e falada de volta, com uma tela visual mostrando o estado. Tudo fala só com
127.0.0.1; o fluxo normal não chama serviços externos.

```
microfone ─ PipeWire (pw-record, PCM por pipe, nada em disco)
   │
palmas.py ── DetectorPalmas (pico curto acima de [palmas] limiar)
microfone.py ── gravar_fala (RMS sem DC, mediana móvel, fim por silêncio)
   ▼
stt_local.py ── faster-whisper large-v3-turbo, GPU int8_float16, beam 5, VAD,
   │            initial_prompt = vocabulario.txt (reserva: small na CPU)
   ▼
regras.py ── filtro de transcrições falsas → comandos fixos → memória da sessão
   │
   ▼  POST http://127.0.0.1:8000/v1/chat/completions   (texto, sem ferramentas)
OpenJarvis (servidor, agente "simple") ──► Ollama 127.0.0.1:11434 (qwen3.5:4b, GPU)
   │
   ▼
Piper (piper-tts, voices/*.onnx) ──► pw-play (por pipe, frase por frase)

cli.py ──► tela.py (HTTP + SSE em 127.0.0.1:8765) ──► tela.html no Chrome --app
             (estado, níveis de áudio, última frase do Jarvis; nunca o texto do usuário)
```

- O OpenJarvis fica em `~/.openjarvis` (instalado pelo instalador oficial) e
  não é alterado por este projeto. Só a configuração dele foi ajustada, com
  aprovação (traces, `[memory_files]`).
- Referência de hardware: notebook com GPU NVIDIA de 6 GB, 14 GB de RAM,
  Ubuntu, PipeWire e GNOME (Wayland).

## 2. Arquivos

O código fica em `src/jarvis_claps/` (Fase R4); na tabela, os `.py` e `.html` são relativos a ela.
`claps.py` e `mcp_voz.py` na raiz são entradas finas que põem `src/` no `sys.path` (systemd, hooks e
MCP funcionam sem `pip install`). Os dados (`config.toml`, `.env`, `voices/`, bancos) ficam na raiz.

| Arquivo | O que faz |
|---|---|
| `cli.py` | Ponto de entrada (via `claps.py` da raiz e `jarvis-claps`): CLI (`main`, `--testar-*`), `verificar_perfil`, `iniciar_tela` e fachada que reexporta os módulos abaixo (as globais de `cliente_llm` via `__getattr__`). |
| `caminhos.py` | `RAIZ`: pasta dos dados (raiz do repositório, ou `JARVIS_CLAPS_RAIZ`). |
| `configuracao.py` | `config.toml`: `carregar_config`, `HOST`, opener HTTP sem proxy, `salvar_valores` da calibração. |
| `audio/microfone.py` | `pw-record` (`Microfone`, `EscutaContinua`), bipe, `gravar_fala` e as sentinelas `PALMAS`/`PEDIDO`. Trava `JARVIS_SEM_MICROFONE`. |
| `audio/palmas.py` | `DetectorPalmas`, `Interruptor` (palmas durante a fala) e `--calibrar`. |
| `audio/sintese.py` | Voz (Piper), `VozComReserva` (Fish com reserva local), limpeza do texto e níveis da tela. |
| `llm/cliente_llm.py` | HTTP com o OpenJarvis (`transcrever`, `conversar`), `carregar_stt`, escolha do provedor (`claude`, `gemini`, `local`) e dona única das globais `_NUVEM`, `_CLAUDE`, `_PROVEDOR`, `_ROUTINELY`, `_TRANSCRITOR`, `_SO_NUVEM`, `_ULTIMO_LLM` (use sempre `cliente_llm.X`). |
| `sessao/permissao_voz.py` | Permissão por voz (Fase 2): `atender_permissao`, `voz_permissao`. |
| `sessao/sessao_voz.py` | Modo sessão (`executar_sessao`, medição por turno `-v`) e turno único (`responder`). |
| `sessao/escuta.py` | `modo_escuta`: palmas, despertar por voz, avisos do `mcp_voz`, painel e notificações. |
| `llm/llm_nuvem.py` | Cliente do Gemini (stdlib, rota compatível com a OpenAI) com pausa por erro/cota; `cliente_llm.conversar` cai no LLM local quando ele falha. |
| `llm/claude_cli.py` | Cliente do programa oficial `claude` por stdin/stdout (`ClaudeCLI`, `achar_binario`, `montar_texto`), com processo de reserva só na sessão e pausa por limite do plano. |
| `audio/voz_fish.py` | Cliente do TTS do Fish Audio (stdlib): stream PCM, pausa por falta de crédito ou erro, saldo da API. A reserva no Piper fica em `sintese.VozComReserva`. |
| `sessao/regras.py` | Lógica sem áudio do modo sessão: normalização de texto, filtro de alucinações, comandos fixos, memória, saudação, prefixo de data. |
| `audio/stt_local.py` | Transcrição local com faster-whisper; modelo carregado e aquecido uma vez; áudio em memória (array numpy). |
| `integracoes/tela.py` | Servidor HTTP só em 127.0.0.1 (stdlib): `/` (página) e `/eventos` (SSE). Abre e fecha o Chrome em modo app com perfil próprio. |
| `integracoes/tela.html` | Visualização em canvas (anéis e partículas, sem chat, sem bibliotecas nem CDN; CSP sem origens externas). |
| `scripts/comparar_stt.py` | Compara modelos e dispositivos do Whisper nos WAVs de `debug_audio/`. Para usar, é preciso recriar o `.venv-stt` (`uv venv --python 3.13 .venv-stt` + `requirements-stt.txt`) e gravar WAVs com `claps.py --salvar-audio`. |
| `config.toml` | Toda a configuração (áudio, palmas, gravação, servidor, voz, STT, sessão, filtro, tela, comandos, bipe). |
| `requirements.txt` | Dependências do `.venv` (numpy, piper-tts, faster-whisper, ctranslate2, av), versões fixadas. |
| `requirements-stt*.txt` | Dependências do `.venv-stt` (comparação de STT; a variante `-cuda` nunca foi instalada). |
| `config/vocabulario.exemplo.txt` | Modelo do vocabulário do Whisper. O real, `vocabulario.txt`, fica fora do git. |
| `config/perfil.exemplo.md` | Modelo de perfil. O perfil real é o `USER.md` do OpenJarvis (ver seção 3). |
| `systemd/` | `jarvis-api.service`, `jarvis-claps.service` e `jarvis-escuta` (alternar a escuta). |

Fora do git: `.venv/`, `voices/` (vozes do Piper), `.chrome-tela/` (perfil do
Chrome), `vocabulario.txt`, e, quando existirem, `.venv-stt/`, `debug_audio/`
(gravações para depuração) e backups `*.bak*`.

## 3. Decisões e motivos

- **STT local (Whisper small + vocabulário), não o do servidor.** O Whisper
  `base` do servidor errava a maioria das frases de teste. O `small` com
  `initial_prompt` acertou quase todas. A rota `/v1/speech/transcribe` do
  OpenJarvis só aceita `file` e `language` (sem `initial_prompt` nem
  `beam_size`), por isso a transcrição é feita aqui (`[stt] backend = "local"`);
  `"servidor"` ficou como alternativa. Benchmark: `cpu_threads = 8` foi ~25% mais
  rápido que 4 (12 não ganhou nada); `beam_size = 5` foi o único que acertou
  todas as frases (~1,3–1,7 s por frase).
- **Desde 2026-11-23: large-v3-turbo na GPU.** Em 14 falas reais o turbo acertou
  bem mais que o small (termos técnicos, números, "abre"), mas na CPU leva ~7 s
  (beam 1 não ajuda; o custo é o encoder). Na GPU, ~0,3–0,6 s. As bibliotecas CUDA
  12 / cuDNN 9 vêm do pip (`requirements-stt-cuda.txt`, ~2,2 GB no `.venv`) e são
  carregadas por `stt_local.carregar_libs_cuda()`, sem `LD_LIBRARY_PATH`.
  `float16` não cabe junto com o qwen em 6 GB; `int8_float16` usa ~1,2 GB.
  **A ordem importa:** se o qwen for (re)carregado com o Whisper já na GPU, o Ollama
  põe ~21% dele na CPU (metade da velocidade). Por isso o `carregar_stt` chama o
  LLM antes do Whisper e o Ollama roda com `OLLAMA_KEEP_ALIVE=-1` (drop-in em
  `/etc/systemd/system/ollama.service.d/`). Se a GPU falhar, `[stt] reserva`
  (small na CPU) assume, ao carregar ou no meio da sessão.
- **Piper para a voz.** É local, sem chave, com RTF ~0,07 na CPU, e toca frase
  por frase por pipe. A voz e os ajustes ficam em `[voz]` do `config.toml`.
  Vozes pt_BR baixadas em `voices/` (SHA-256 conferido): faber, cadu e jeff
  (medium) e edresson (low). O tom mais grave é obtido tocando a
  `taxa × tom` com a velocidade compensada.
- **Gemini na frente do qwen (`[llm_nuvem]`, `llm_nuvem.py`).** O mesmo payload
  do OpenJarvis vai à rota OpenAI do Gemini (`gemini-3.5-flash-lite`,
  `reasoning_effort = "minimal"`: 29/30 no eval de ferramentas, ~1 s; sem isso
  5,8 s; `"none"` dá 400). Se falhar, o mesmo pedido vai ao qwen local: 503/rede/
  timeout (`timeout_s` 4) pausam `pausa_falha_s`, 429 pausa `pausa_cota_s`,
  400/401/403/404 desligam até reiniciar. No plano grátis houve muitos 503 e
  timeouts (2026-11-24), por isso o qwen continua pré-carregado
  (`pre_carregar_local`). O histórico da sessão vai para o Google.
- **Claude opcional para a conversa (`[llm]`, `[llm_claude]`, `claude_cli.py`).**
  Um processo oficial `claude -p` por pergunta (stdin/stdout, sem ferramentas, MCP,
  hooks nem `CLAUDE.md`), com o próximo processo de reserva aberto só durante a
  sessão de voz: assim a `Memoria` da sessão segue como única dona do histórico
  (respostas interrompidas ou reprovadas por `afirma_acao` não ficam guardadas do
  lado do Claude) e nenhum processo fica aberto fora da sessão (~134 MB parado).
  O ambiente é mínimo (`HOME`, `PATH`, `LANG`, sem `ANTHROPIC_API_KEY`). As
  ferramentas ficam no Gemini (o Haiku pelo CLI fez 6/8 escolhendo ferramentas).
  Medido nesta máquina (2026-12-26): processo já aberto, 1 pergunta por processo
  com histórico junto: 1º texto em 0,68–1,23 s (13 de 14 abaixo de 0,9 s), total
  0,8–1,3 s; processo aberto só na hora da pergunta: 1º texto em ~1,4 s (Gemini
  no `⏱ turno` de 18/12: mediana 0,95 s); Sonnet em `eval_ferramentas.py --suite
  conversa`: 8/8; em `--suite agenda_memoria`: 6/6 (qwen local: 3/6). Desligado
  por padrão (`provedor = "gemini"`, `ativo = false`); troca por voz vale até o
  serviço reiniciar; acima de `uso_max` (90%) da janela de 5 h ou semanal, volta
  ao Gemini até renovar.
- **Fish Audio na frente do Piper (opcional, `[voz.fish]`).** Voz da nuvem
  paga, em PCM por stream (`voz_fish.py`), enquanto houver crédito; o Piper
  continua carregado e assume por fala: 402 (crédito acabou) pausa o Fish por
  `reverificar_h`; chave/voz errada desliga até reiniciar; rede/429/5xx pausa
  `pausa_falha_s`. O texto das respostas vai para o Fish Audio. As frases de
  permissão (com o comando do agente) vão pelo Piper, salvo `[permissoes]
  voz_nuvem = true` (escolha do usuário): aí também vão ao Fish Audio. Chave em
  `FISH_API_KEY` no `.env`; `--testar-fish` mostra o crédito sem gastar.
- **Modo sessão.** Duas palmas abrem uma conversa contínua. Ela encerra por
  frase ("encerrar", "tchau", "até logo"), por duas palmas ou por
  `inatividade_s`. O microfone fica fechado enquanto o Jarvis fala (sem eco) e
  é reaberto descartando o transitório. Comandos fixos (`[comandos.*]`, argv
  fixo, sem shell) são reconhecidos antes do LLM. A memória guarda as últimas
  `max_trocas`. O filtro recusa texto vazio, curto, repetitivo ou alucinações
  conhecidas do Whisper. O `confidence` da rota de STT é a probabilidade do
  idioma, não serve para filtrar.
- **Routinely (`[routinely]`, desde 2026-11-23).** Só leitura, com token pessoal
  `rtly_…` (rota `GET /integrations/today` do Routinely; só `Authorization: Bearer`).
  `ROUTINELY_API` (a URL direta do Render: o proxy da Vercel não repassa o header) e
  `ROUTINELY_TOKEN` ficam no `.env` desta pasta (fora do git, `chmod 600`); o token nunca
  é impresso. A API grátis do Render dorme após 15 min, então uma thread mantém hoje em
  cache a cada `atualizar_min` (~48 chamadas/dia; o limite é 30/min) e a sessão só espera
  `espera_s`. Na 1ª sessão do dia, depois da saudação, o Jarvis diz o que falta hoje
  (compromissos + blocos não concluídos + aulas do `agenda.toml` que não estejam no
  Routinely, até 6 itens); o dia só é marcado como resumido
  (`~/.local/state/jarvis-claps/ultimo_resumo`, só a data) se o Routinely respondeu.
  "O que eu tenho hoje/amanhã" usa a mesma linha do tempo; sem resposta, cai no
  `agenda.toml`. É a primeira chamada de rede do Jarvis fora do 127.0.0.1 (além do
  navegador). Testar sem microfone: `claps.py --testar-routinely`.
- **Ferramentas do LLM (`[ferramentas]`, desde 2026-11-23).** Quando a fala não casa
  com comando, pesquisa, conta, hora nem agenda, o pedido vai ao LLM com `tools`
  (formato OpenAI); o OpenJarvis repassa e devolve a escolha sem executar
  (`server/routes.py`, caminho com `request_body.tools`). `ferramentas.py` valida contra
  uma lista fechada e executa: `abrir_programa` (só `[comandos.*]`),
  `pesquisar_na_internet` (URL fixa de `[pesquisa]`), `estado_do_pc` (só lê `/proc`,
  `/sys`, `nvidia-smi`) e `volume` (`wpctl`, 0–100). Com "não/nunca/nem" na fala nada
  muda o PC. Turnos de ferramenta ficam fora da memória (como os comandos). O prompt de
  `[ferramentas]` substitui o de `[servidor]` e precisa das **quebras de linha**: em uma
  linha só o acerto caiu de 29/30 para 25–27/30. Medição: `evals/eval_ferramentas.py`.
- **Interromper o Jarvis (`[interrupcao]`, desde 2026-11-23).** Enquanto ele fala
  ou o LLM pensa, a `EscutaContinua` fica em modo vigia: cada bloco vai ao
  `Interruptor`. Duas palmas param e voltam a ouvir (com bipe). Com o fone
  conectado, voz por `voz_min_s` acima de `limiar_voz` corta o pw-play (de outra
  thread, porque a escrita no pipe pode bloquear) e já grava o novo pedido, a partir
  dos últimos `pre_fala_s` guardados. Sem o fone a voz não conta: o microfone ouviria
  o próprio Jarvis (precisaria de cancelamento de eco, `voz = "sempre"`). Interrompido
  pensando, a resposta que chegar depois é descartada e não entra na memória. "Para",
  "chega" e "espera" sozinhos só calam o Jarvis. Ouvindo, duas palmas continuam
  encerrando a sessão. O `-v` mostra o maior RMS da vigia em cada fala (calibração).
- **Detecção de fala.** O RMS é calculado sem o DC offset do microfone, e a
  mediana móvel de 5 blocos ignora cliques de até 40 ms. Cliques de 60–100 ms
  ainda podem iniciar fala (limitação conhecida; a janela de 11 resolveria na
  simulação).
- **Traces do OpenJarvis desligados** (`[traces] enabled = false` no config
  dele). O `traces.db` guardava o texto completo de cada troca. A extração de
  fatos (`[memory] enabled`) já vem desligada por padrão.
- **Perfil em `~/.config/jarvis/USER.md`.** O servidor injeta o `USER.md` no
  system prompt de todos os clientes. O arquivo fica fora de `~/.openjarvis`
  (o `jarvis-uninstall` apaga essa pasta), apontado por
  `[memory_files] user_path`; o `SOUL.md` (persona, em português) também.
  Limite de 1.500 caracteres. O servidor lê o arquivo uma vez, então é preciso
  reiniciar a API depois de editar. O `-v` avisa se o perfil estiver vazio ou
  passar do limite.
- **Data e hora na mensagem do usuário, não no system prompt.** Cada envio
  leva `[Agora é <dia>, <data>, <hora>, horário de <cidade>]` só na última
  mensagem (`[servidor] fuso`). A memória guarda o texto puro. Assim o system
  e o histórico ficam idênticos entre turnos e o cache do Ollama é aproveitado.
- **Servidor sem ferramentas** (`[server] agent = "simple"` no config do
  OpenJarvis). Com o `orchestrator`, o chat podia ler arquivos e executar
  Python sem confirmação. Os agentes gerenciados do OpenJarvis aprovam
  ferramentas automaticamente e não são usados.
- **Início automático por systemd de usuário.**
  - `jarvis-api.service`: `Type=forking` com `~/.openjarvis/src/.venv/bin/jarvis start`.
  - `jarvis-claps.service`: ligado à `graphical-session.target`, depois da API;
    o `ExecStartPre` espera o `/health`.
  - O SIGTERM é tratado como Ctrl+C, e os programas abertos por voz rodam via
    `systemd-run --user --scope`, para não fecharem com o serviço.
- **Privacidade da tela.** A página recebe só o estado, os níveis de áudio e a
  última frase do Jarvis, e nunca o texto do usuário. `debug_audio/` só é
  gravado com `--salvar-audio`.
- **Porta do modo de depuração de áudio: 9099.** Decidido com o usuário; ainda não
  implementado. Fica separada da porta da API (`[servidor].porta`, padrão 8000).

## 4. Armadilhas conhecidas

- **O `jarvis start` do PATH falha** ("Server dependencies not installed"): o
  `jarvis` de `~/.openjarvis/.venv` não tem o extra de servidor. Use
  `~/.openjarvis/src/.venv/bin/jarvis`, que é o venv usado pelo `jarvis gui`.
- **Não rode o `claps.py` à mão com o serviço ativo.** Os dois disputam o
  microfone e a porta 8765. Pause antes com `jarvis-escuta`.
- **`/tmp` é tmpfs e some a cada reinício.** Scripts e testes temporários
  (incluindo o scratchpad das sessões do Claude) se perdem. O que precisa durar
  vai para o repositório.
- **Com o serviço ativo, reinicie a API pelo systemd**
  (`systemctl --user restart jarvis-api`). Um `jarvis stop` direto conta como
  falha, e o systemd sobe a API de novo em 5 s.
- **Mudou algo em `systemd/`?** Copie de novo para `~/.config/systemd/user/` e
  rode `systemctl --user daemon-reload` (os arquivos são copiados, não ligados).
- **Editou o `USER.md` ou o `SOUL.md`?** Reinicie a API.
- **Depois de reinstalar o OpenJarvis**, repita os dois `jarvis config set` de
  `[memory_files]` (ver README) e `traces.enabled false`.
- **LLM em streaming (`[servidor] streaming`, ligado desde 2026-12-26):** só sem
  ferramenta. Medido: não reduz a espera (3,62 s sem, 3,61 s com), porque a 1ª frase
  chega junto com o fim da resposta. Fica ligado por decisão do Samuel.
  Cada frase passa por `afirma_acao` antes de ser falada; se reprovar, fala só a
  recusa e a troca não vai para a memória. Interrupção também não registra a troca.
  Uma 2ª frase cortada aos 120 caracteres sem pontuação é descartada por
  `encurtar_resposta`. Fluxo: `llm_nuvem.Gemini.pedir_stream` →
  `cliente_llm.conversar_stream` → `sessao_voz.responder_streaming`.
- **Claude CLI (`llm/claude_cli.py`):**
  - O `PATH` do serviço systemd não tem o `claude` (ele fica no nvm); `achar_binario`
    procura em `binario`, `PATH`, `~/.local/bin/claude` e `~/.nvm/versions/node/*/bin/claude`.
  - O `rate_limit_event` chega **depois** do texto; uma resposta cortada em
    `max_frases` ou interrompida não lê esse evento e não atualiza a conta de `uso_max`.
  - Nada pessoal vai nos argumentos da linha de comando (o `ps` expõe argumentos);
    `--system-prompt` leva só um texto fixo, e perfil, fatos, agenda e falas vão só
    pelo stdin.
- **Turnos antecipados em `sessao_voz.processar_texto`:** qualquer bloco que retorne
  antes de `resolver_energia` precisa chamar `limpar_pendencias()`, senão uma
  confirmação pendente (ex.: desligar o PC) continua armada no turno seguinte.
- **Tela cheia do Chrome (`--start-fullscreen`):** sai com F11; o Esc não sai.
- **O `pw-record` tem um transitório de ~1,2 s ao abrir**, por isso o
  descarte de `descartar_abertura_s`.
- **Se for usar o `jarvis gui`:** a porta 5173 fica em TIME-WAIT por ~60 s
  depois de parar; e o frontend exige npm 11 (`engine-strict`), enquanto o
  sistema tem npm 12.

## 5. Rodar, testar e pausar

```bash
systemctl --user status jarvis-api jarvis-claps      # estado dos serviços
journalctl --user -u jarvis-claps -f                 # log do jarvis-claps
tail -f ~/.openjarvis/server.log                     # log da API
jarvis-escuta                                        # pausa/retoma; ao pausar, descarrega o LLM (RAM e GPU)
systemctl --user restart jarvis-api                  # reinicia a API

# Rodar à mão (com o serviço pausado), a partir desta pasta:
.venv/bin/python claps.py -v                          # -v: medidor, ⏱ por turno, avisos
.venv/bin/python claps.py --testar-servidor           # API e STT do servidor, sem microfone
.venv/bin/python claps.py --testar-voz "Olá" [--voz NOME --tom T --velocidade V]
.venv/bin/python claps.py --testar-stt arquivo.wav    # STT configurado, sem microfone
.venv/bin/python claps.py --calibrar [--salvar]       # usa o microfone
.venv/bin/python claps.py --salvar-audio              # grava os WAVs em debug_audio/
.venv-stt/bin/python scripts/comparar_stt.py --modelo base small --device cpu   # precisa do .venv-stt
```

### Baixar as vozes do Piper

As vozes ficam em `voices/` (fora do git). Baixe a `pt_BR-faber-medium` e confira
o SHA-256:

```bash
mkdir -p voices
B=https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/faber/medium
curl -fL -o voices/pt_BR-faber-medium.onnx      "$B/pt_BR-faber-medium.onnx"
curl -fL -o voices/pt_BR-faber-medium.onnx.json "$B/pt_BR-faber-medium.onnx.json"
echo "858555e3a064209c57088fe6bd70c4c3dc54d03eaa00c45d5ecaf43a33f95aa7  voices/pt_BR-faber-medium.onnx" | sha256sum -c -
```

Para outra voz, troque `faber/medium` pelo caminho dela
(`cadu/medium`, `jeff/medium`, `edresson/low`) e use `--voz NOME` ou `[voz] modelo`.
Licenças dos conjuntos de dados, conforme o model card de cada voz em
`huggingface.co/rhasspy/piper-voices` (consultado em 2026-10-28): faber, cadu e
jeff, CC0; edresson, CC BY 4.0 (exige atribuição a
https://github.com/Edresson/TTS-Portuguese-Corpus).

Testes sem microfone: até aqui foram feitos com um microfone falso, em scripts
temporários fora do repositório, que se perderam. Ainda não há `tests/`
versionado (ver pendências).

## 6. Pendências e ideias

- **Voz**: ainda não agrada. Opções: outras vozes ou ajustes em `[voz]` com
  `--testar-voz`; não há voz pt_BR de qualidade `high` no repositório oficial
  do Piper; avaliar outro TTS local.
- **Latência** (veja a linha `⏱ turno` no `-v`), medida em 2026-12-26: ~3,6 s entre
  parar de falar e ouvir a resposta, sendo 1,5 s de `silencio_s`, ~0,35 s de STT,
  ~0,95 s de LLM e ~0,8 s não medidos (provável: espera pela rede do Fish, em
  `VozComReserva.falar`). Plano: `docs/plans/2026-12-26-latencia-silencio-voz.md`.
- **Testes versionados**: criar `tests/` com o microfone falso (fluxo da
  sessão, filtro, tela/SSE, agenda de níveis), para não depender do `/tmp`.
- **Ideias futuras**:
  - **App Jarvis como fonte de dados.** O app Jarvis (repositório separado, de
    finanças e tarefas) será a fonte de dados. O jarvis-claps ganhará um
    adaptador `meu_sistema` da interface `FonteDeDados` (desenhada, não
    implementada), que chama a API do app com um token próprio, fora do git.
    Qualquer escrita exige confirmação falada antes de executar.
  - Google Calendar/Tasks como outro adaptador da mesma interface, com as
    mesmas regras (confirmação falada; credenciais fora do git).
  - Celular: exigiria sair do 127.0.0.1 (autenticação, VPN ou túnel).
  - Docker: não adotado, porque o projeto depende de PipeWire, GPU e da sessão
    gráfica do host.
