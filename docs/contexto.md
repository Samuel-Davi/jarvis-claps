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
claps.py ── palmas: DetectorPalmas (pico curto acima de [palmas] limiar)
   │        fala:   gravar_fala (RMS sem DC, mediana móvel, fim por silêncio)
   ▼
stt_local.py ── faster-whisper small, CPU int8, 8 threads, beam 5,
   │            initial_prompt = vocabulario.txt
   ▼
sessao.py ── filtro de transcrições falsas → comandos fixos → memória da sessão
   │
   ▼  POST http://127.0.0.1:8000/v1/chat/completions   (texto, sem ferramentas)
OpenJarvis (servidor, agente "simple") ──► Ollama 127.0.0.1:11434 (qwen3.5:4b, GPU)
   │
   ▼
Piper (piper-tts, voices/*.onnx) ──► pw-play (por pipe, frase por frase)

claps.py ──► tela.py (HTTP + SSE em 127.0.0.1:8765) ──► tela.html no Chrome --app
             (estado, níveis de áudio, última frase do Jarvis; nunca o texto do usuário)
```

- O OpenJarvis fica em `~/.openjarvis` (instalado pelo instalador oficial) e
  não é alterado por este projeto. Só a configuração dele foi ajustada, com
  aprovação (traces, `[memory_files]`).
- Referência de hardware: notebook com GPU NVIDIA de 6 GB, 14 GB de RAM,
  Ubuntu, PipeWire e GNOME (Wayland).

## 2. Arquivos

| Arquivo | O que faz |
|---|---|
| `claps.py` | Programa principal: microfone, palmas, gravação da fala, voz (Piper), níveis da tela, modo sessão, medição por turno (`-v`) e CLI (`--calibrar`, `--testar-*`). |
| `sessao.py` | Lógica sem áudio do modo sessão: normalização de texto, filtro de alucinações, comandos fixos, memória, saudação, prefixo de data. |
| `stt_local.py` | Transcrição local com faster-whisper; modelo carregado e aquecido uma vez; áudio em memória (array numpy). |
| `tela.py` | Servidor HTTP só em 127.0.0.1 (stdlib): `/` (página) e `/eventos` (SSE). Abre e fecha o Chrome em modo app com perfil próprio. |
| `tela.html` | Visualização em canvas (anéis e partículas, sem chat, sem bibliotecas nem CDN; CSP sem origens externas). |
| `comparar_stt.py` | Compara modelos e dispositivos do Whisper nos WAVs de `debug_audio/`. Para usar, é preciso recriar o `.venv-stt` (`uv venv --python 3.13 .venv-stt` + `requirements-stt.txt`) e gravar WAVs com `claps.py --salvar-audio`. |
| `config.toml` | Toda a configuração (áudio, palmas, gravação, servidor, voz, STT, sessão, filtro, tela, comandos, bipe). |
| `requirements.txt` | Dependências do `.venv` (numpy, piper-tts, faster-whisper, ctranslate2, av), versões fixadas. |
| `requirements-stt*.txt` | Dependências do `.venv-stt` (comparação de STT; a variante `-cuda` nunca foi instalada). |
| `vocabulario.exemplo.txt` | Modelo do vocabulário do Whisper. O real, `vocabulario.txt`, fica fora do git. |
| `perfil.exemplo.md` | Modelo de perfil. O perfil real é o `USER.md` do OpenJarvis (ver seção 3). |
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
  todas as frases (~1,3–1,7 s por frase). Em CUDA não roda: o ctranslate2 4.7.1
  precisa de `libcublas.so.12` (CUDA 12 + cuDNN 9), que não estão instaladas
  (~2,5 GB via pip), e a CPU bastou.
- **Piper para a voz.** É local, sem chave, com RTF ~0,07 na CPU, e toca frase
  por frase por pipe. A voz e os ajustes ficam em `[voz]` do `config.toml`.
  Vozes pt_BR baixadas em `voices/` (SHA-256 conferido): faber, cadu e jeff
  (medium) e edresson (low). O tom mais grave é obtido tocando a
  `taxa × tom` com a velocidade compensada.
- **Modo sessão.** Duas palmas abrem uma conversa contínua. Ela encerra por
  frase ("encerrar", "tchau", "até logo"), por duas palmas ou por
  `inatividade_s`. O microfone fica fechado enquanto o Jarvis fala (sem eco) e
  é reaberto descartando o transitório. Comandos fixos (`[comandos.*]`, argv
  fixo, sem shell) são reconhecidos antes do LLM. A memória guarda as últimas
  `max_trocas`. O filtro recusa texto vazio, curto, repetitivo ou alucinações
  conhecidas do Whisper. O `confidence` da rota de STT é a probabilidade do
  idioma, não serve para filtrar.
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
jarvis-escuta                                        # pausa/retoma a escuta (notificação)
systemctl --user restart jarvis-api                  # reinicia a API

# Rodar à mão (com o serviço pausado), a partir desta pasta:
.venv/bin/python claps.py -v                          # -v: medidor, ⏱ por turno, avisos
.venv/bin/python claps.py --testar-servidor           # API e STT do servidor, sem microfone
.venv/bin/python claps.py --testar-voz "Olá" [--voz NOME --tom T --velocidade V]
.venv/bin/python claps.py --testar-stt arquivo.wav    # STT configurado, sem microfone
.venv/bin/python claps.py --calibrar [--salvar]       # usa o microfone
.venv/bin/python claps.py --salvar-audio              # grava os WAVs em debug_audio/
.venv-stt/bin/python comparar_stt.py --modelo base small --device cpu   # precisa do .venv-stt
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
- **Latência** (veja a linha `⏱ turno` no `-v`): espera do silêncio
  (`silencio_s`), reabertura do microfone (~1,5 s), STT (~1,3–1,7 s), LLM
  (alguns segundos) e Piper. Ideias: `silencio_s` menor; manter o microfone
  aberto durante a fala e drenar o pipe; LLM em streaming falando frase a
  frase; STT em CUDA (bibliotecas CUDA 12, ~2,5 GB); modelo menor.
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
  - Claude como reserva quando o modelo local não der conta: opt-in, chave por
    variável de ambiente, ciente de que o texto sai da máquina.
  - Celular: exigiria sair do 127.0.0.1 (autenticação, VPN ou túnel).
  - Docker: não adotado, porque o projeto depende de PipeWire, GPU e da sessão
    gráfica do host.
