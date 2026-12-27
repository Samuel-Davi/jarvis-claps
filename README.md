# jarvis-claps

[![ci](https://github.com/Samuel-Davi/jarvis-claps/actions/workflows/ci.yml/badge.svg)](https://github.com/Samuel-Davi/jarvis-claps/actions/workflows/ci.yml)

> **EN —** A local-first, Portuguese (pt-BR) voice assistant for Linux. Two claps (or saying "Jarvis") open a hands-free session: speech is transcribed locally with faster-whisper, frequent intents (reminders, math, schedule, apps, media) are handled deterministically without an LLM, and everything else goes to Gemini with automatic fallback to a local Qwen model through OpenJarvis/Ollama. Answers are spoken back (Fish Audio, falling back to local Piper TTS) while a fullscreen canvas shows the state. Also exposes an MCP server so other AI agents can talk through it. Pure-stdlib networking, 4 pip dependencies, ~310 unit tests with a fake microphone. Linux/PipeWire only. Documentation is in Portuguese.

Assistente de voz em português, local-first, para Linux/GNOME. Duas palmas (ou "Jarvis") abrem uma conversa contínua: a fala é transcrita na própria máquina, pedidos frequentes são resolvidos sem LLM, e o resto vai a um modelo de linguagem com reserva local, falado de volta enquanto uma tela mostra o estado em tempo real.

<!-- 📹 Demonstração: adicionar o link do vídeo aqui -->

## O que ele faz

- **Ativação:** duas palmas; depois da 1ª sessão, também a palavra "Jarvis" (Silero VAD + Whisper). Sessão contínua, encerrada por voz, palmas ou inatividade; interrupção por palmas ou voz (com fone).
- **Sem LLM (determinístico):** timers e lembretes persistentes, contas faladas, hora, agenda de aulas, rotina do dia (Routinely, só leitura), pesquisa em sites (YouTube, GitHub, Wikipédia...), abrir e fechar apps e abas abertos pelo Jarvis, controle de mídia (MPRIS), pedidos compostos na mesma frase.
- **Com LLM:** Gemini na frente, com controle de cota e reserva automática no `qwen3.5:4b` local; Claude opcional para a conversa (desligado por padrão; ferramentas seguem no Gemini), com troca por voz ("usa o Claude", "usa o Gemini", "usa o modelo local" e "qual modelo você está usando", válida até o serviço reiniciar); roteador de skills que envia ao modelo só as ferramentas do domínio da fala (abrir programa, pesquisar, estado do PC, volume).
- **Memória e notas:** fatos persistentes entre sessões, gravados só após confirmação falada; RAG local com SQLite FTS5 + BM25 sobre `docs/` e notas.
- **Integrações:** servidor MCP `jarvis-voz` (outros agentes, como o Claude Code, avisam por voz, sem falar por cima de uma sessão); extensão Chrome MV3 para reutilizar a aba do YouTube Music e fechar abas abertas pelo Jarvis.

## Como funciona

```mermaid
flowchart LR
    A["👏 Palmas ou #quot;Jarvis#quot;<br/>RMS + VAD"] --> B["🎙️ Gravação da fala<br/>RMS sem DC + mediana móvel"]
    B --> C["📝 STT local<br/>faster-whisper large-v3-turbo GPU<br/>reserva: small CPU"]
    C --> D{"Roteador<br/>regras.py / skills.py"}
    D -- intenção conhecida --> E["Ações locais<br/>lembretes, contas, agenda,<br/>apps, mídia, pesquisa"]
    D -- resto --> F["LLM com ferramentas<br/>Gemini → reserva qwen3.5:4b<br/>via OpenJarvis/Ollama"]
    F --> G["ferramentas.py<br/>lista fechada, validada"]
    E --> H["🔊 Voz<br/>Fish Audio → reserva Piper"]
    F --> H
    H --> I["🖥️ Tela HTTP + SSE<br/>estado e última frase do Jarvis"]
```

O áudio vem do `pw-record` (PipeWire) como PCM por pipe; enquanto espera, o programa só mede o volume e não grava nada em disco. A fala fica em memória até o fim do silêncio.

### Módulos

O código fica em `src/jarvis_claps/`; os caminhos abaixo sem outra pasta são relativos a ela. Na raiz, `claps.py` e `mcp_voz.py` são só entradas finas (usadas pelo systemd e pelo registro MCP).

| Arquivo | Papel |
|---|---|
| `cli.py` | Ponto de entrada: CLI (`main`, `--testar-*`) e fachada que reexporta os módulos abaixo. |
| `caminhos.py` | `RAIZ`: pasta dos dados (raiz do repositório, ou `JARVIS_CLAPS_RAIZ`). |
| `configuracao.py` | `config.toml`: leitura, valores padrão e gravação da calibração. |
| `audio/microfone.py` | `pw-record`, escuta contínua, bipe e gravação da fala até o silêncio. |
| `audio/palmas.py` | Detecção de duas palmas, interrupção por palmas e `--calibrar`. |
| `audio/sintese.py` | Voz: limpeza do texto, Piper, reserva no Fish e níveis para a tela. |
| `llm/cliente_llm.py` | HTTP com o OpenJarvis (STT e chat), escolha do provedor (`claude`, `gemini`, `local`), Gemini/Claude/Routinely criados no `main` e Whisper local. |
| `sessao/permissao_voz.py` | Pedido de permissão do Claude Code falado e respondido por voz. |
| `sessao/sessao_voz.py` | Modo sessão (`executar_sessao`) e turno único (`responder`). |
| `sessao/escuta.py` | Laço principal: espera palmas ou despertar por voz e abre a sessão. |
| `audio/stt_local.py` | faster-whisper carregado uma vez, GPU com reserva na CPU. |
| `sessao/regras.py` | Normalização, filtro de alucinações do Whisper, comandos fixos, memória da conversa. |
| `sessao/skills.py`, `llm/ferramentas.py` | Roteador de domínios (< 1 ms, sem LLM) e execução validada das ferramentas. |
| `llm/llm_nuvem.py` | Cliente Gemini (stdlib) com pausa por falha/cota e reserva local. |
| `llm/claude_cli.py` | Cliente do programa oficial `claude` (stdin/stdout), um processo por pergunta com reserva aberta só na sessão. |
| `audio/voz_fish.py` | TTS Fish Audio por stream, com reserva no Piper. |
| `acoes/lembretes.py` | Parser de timers/lembretes em pt-BR, SQLite e disparador em thread com backoff. |
| `llm/memoria_fatos.py` | Memória JSONL com gravação atômica e confirmação falada. |
| `llm/rag_fts.py` | Indexação incremental e busca BM25 com SQLite FTS5. |
| `acoes/acoes.py`, `acoes/agenda.py`, `integracoes/routinely.py` | Contas por AST, pesquisa por URL fixa, agenda e rotina do dia. |
| `acoes/midia.py`, `extensao-musica/` | MPRIS (`playerctl`) e ponte local para a extensão do Chrome. |
| `integracoes/mcp_voz.py` | Servidor MCP (JSON-RPC sobre stdio) + fila de avisos em `127.0.0.1:8766`. |
| `integracoes/tela.py`, `integracoes/tela.html` | Servidor HTTP + SSE e visualização em canvas, sem bibliotecas nem CDN. |
| `integracoes/painel.py`, `integracoes/painel.html`, `systemd/jarvis-painel` | Painel do celular (relógio, estado, tempo, agenda, lembretes) em `/painel`, só leitura, via `adb reverse` (USB ou depuração por Wi-Fi). |
| `integracoes/notificacoes.py` | Avisos de mensagens do WhatsApp via notificações do celular (GSConnect), só quem mandou; desligado por padrão (`[notificacoes] ativo`). |
| `evals/` | Avaliação do roteador e das ferramentas. |
| `tests/` | ~835 testes `unittest`, com microfone falso (`tests/microfone_falso.py`). |

## Decisões técnicas e números

Referência de hardware: notebook com GPU NVIDIA de 6 GB, 14 GB de RAM, Ubuntu, PipeWire, GNOME (Wayland). Os números foram medidos nele e não são garantia em outra máquina.

| Decisão | Motivo | Medido |
|---|---|---|
| **Resolver intenções frequentes sem LLM** | Lembretes, contas e comandos precisam ser determinísticos, instantâneos e funcionar sem rede. | Roteador avaliado em `evals/eval_roteador.py`. |
| **STT local em vez do STT do servidor** | A rota do OpenJarvis não aceita `initial_prompt` (vocabulário) nem `beam_size`; o `base` dela errou a maioria das frases de teste. | Avaliação informal com falas gravadas (`comparar_stt.py`). |
| **`large-v3-turbo` na GPU, `small` na CPU como reserva** | O turbo acertou bem mais termos técnicos e números, mas leva ~7 s na CPU. | ~0,3–0,6 s por frase na GPU (`int8_float16`, ~1,2 GB de VRAM); `small` ~1,3–1,7 s na CPU. |
| **Ordem de carga: LLM antes do Whisper** | Se o qwen carrega com o Whisper já na GPU, o Ollama põe parte dele na CPU. | ~21% do modelo na CPU e metade da velocidade, na ordem errada. |
| **Gemini na frente, qwen local de reserva** | O 4B local erra mais na escolha de ferramentas; a nuvem grátis tem 503 e timeouts. | 29/30 no eval de ferramentas, mediana ~1 s com `reasoning_effort = "minimal"` (5,8 s sem). |
| **Roteador de skills** | Mandar só as ferramentas relevantes mantém o contexto pequeno para o modelo 4B. | Classificação em < 1 ms, sem RAM extra. |
| **SQLite FTS5 + BM25 em vez de vetores** | Custo zero, sem dependências e sem RAM de embeddings; vetores só se os evals pedirem. | — |
| **RMS sem DC offset + mediana móvel de 5 blocos** | O microfone tem DC offset; a mediana de blocos de 20 ms ignora cliques de até 40 ms. | Validado em simulação com cliques sintéticos. |
| **Rede só com a biblioteca padrão** | HTTP, SSE, MCP e clientes de API com `urllib`/`http.server`: menos dependências e superfície. | 4 dependências pip no total. |

## Guardrails

- **Comandos fixos, sem shell.** Cada comando é uma frase mapeada para um `argv` fixo no `config.toml`. Nada do que é falado ou gerado pelo modelo vira comando; na pesquisa, a consulta entra só codificada (`quote_plus`) numa URL `https://` fixa. Contas são avaliadas por uma árvore AST restrita, nunca por `eval`.
- **Ferramentas em lista fechada.** O OpenJarvis roda com `agent = "simple"` e só devolve a escolha da ferramenta; quem valida e executa é `ferramentas.py`. Com "não/nunca/nem" na fala, nada muda o PC.
- **Confirmação falada** antes de gravar ou apagar memória, cancelar lembretes e fechar apps ou abas.
- **Tudo local escuta só em `127.0.0.1`:** API 8000, tela 8765, avisos 8766, ponte da extensão 8767. A ponte confere `Host`, `Origin` e `Content-Type`.
- **Microfone fechado enquanto o Jarvis fala**, para evitar eco.
- **Privacidade.** A tela nunca recebe o texto do usuário; áudio só vai para o disco com `--salvar-audio`; títulos da rotina e fatos da memória não vão para o log; arquivos pessoais ficam fora do git e com `chmod 600`.

### O que sai da máquina

Por padrão o projeto usa serviços externos, todos opcionais e com reserva local:

| Serviço | O que recebe | Sem ele |
|---|---|---|
| Claude (`[llm_claude]`, desligado por padrão) | Instruções, histórico da sessão, perfil, fatos e trechos do RAG usados no turno | Gemini ou `qwen3.5:4b` local (`ativo = false`) |
| Gemini (`[llm_nuvem]`) | Histórico da sessão, perfil, fatos e trechos do RAG usados no turno | `qwen3.5:4b` local (`estrategia = "so_local"`) |
| Fish Audio (`[voz.fish]`) | Texto das respostas | Piper local |
| Routinely (`[routinely]`) | Pedido da rotina do dia (só leitura) | `agenda.toml` |

Para rodar 100% local, desative todos no `config.toml`. Note que `[llm] provedor = "local"` só tira o **LLM** da nuvem: o texto das respostas ainda vai ao Fish Audio se `[voz.fish]` estiver ativo.

## Limitações

- **O modelo de 4B inventa fatos** quando a nuvem está fora; ele não tem acesso à internet.
- **Latência:** espera do silêncio + STT + LLM + síntese somam alguns segundos (veja `⏱ turno` com `claps.py -v`).
- **Só Linux com PipeWire** (`pw-record`, `pw-play`, `wpctl`) e sessão gráfica GNOME.
- O parser de lembretes é baseado em regex: cobre muitas variações faladas, mas não qualquer frase.
- Bater na mesa ou portas batendo podem disparar as palmas; cliques de 60–100 ms ainda podem ser tomados por fala.
- O despertar por voz desliga sozinho se o STT cair para a CPU.

## O que é meu e o que é de terceiros

**Meu código (este repositório):** tudo em `*.py`, `tela.html`, `extensao-musica/`, `tests/`, `evals/` e `systemd/`.

**De terceiros (dependências, não incluídas aqui):**

| Projeto | Papel | Licença (fonte, consultada em 2026-10-28) |
|---|---|---|
| [OpenJarvis](https://openjarvis.stanford.edu/) (Stanford) | Servidor de LLM. **Usado como está, o código dele não foi modificado.** Só a configuração foi ajustada. | Apache 2.0 (arquivo `LICENSE` do repositório) |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) / [CTranslate2](https://github.com/OpenNMT/CTranslate2) | Transcrição de fala (inclui o Silero VAD) | MIT (metadados dos pacotes instalados) |
| [Piper](https://github.com/OHF-voice/piper1-gpl) (`piper-tts`) | Síntese de voz local | **GPL-3.0-or-later** (metadados do pacote) |
| [Ollama](https://github.com/ollama/ollama) | Execução do modelo local | MIT ([LICENSE](https://github.com/ollama/ollama/blob/main/LICENSE)) |
| [Qwen3.5-4B](https://huggingface.co/Qwen/Qwen3.5-4B) (`qwen3.5:4b`) | Modelo local, baixado à parte e não redistribuído | Apache 2.0, segundo a página no Hugging Face |
| Vozes `pt_BR-*` do [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices) | Baixadas à parte e não redistribuídas | faber, cadu e jeff, CC0; edresson, CC BY 4.0 (exige atribuição) |
| numpy, av | Áudio | BSD-3-Clause (metadados dos pacotes instalados) |
| Gemini API, Fish Audio API | Serviços opcionais na nuvem | Termos de uso de cada serviço |

## Configuração pessoal

Ficam fora do git; cada um cria os seus a partir dos modelos versionados:

- `.env`: chaves `GEMINI_API_KEY`, `FISH_API_KEY`, `ROUTINELY_API` e `ROUTINELY_TOKEN` (todas opcionais; ver "Instalação do zero", passo 5).
- `~/.config/jarvis/USER.md`: perfil que o OpenJarvis injeta no prompt (modelo: `config/perfil.exemplo.md`).
- `vocabulario.txt`: termos que o Whisper deve reconhecer (modelo: `config/vocabulario.exemplo.txt`).
- `agenda.toml`: horários das aulas (modelo: `config/agenda.exemplo.toml`).
- `comandos.local.toml`: atalhos pessoais de apps e sites (modelo: `config/comandos.local.exemplo.toml`).
- Gerados em execução: `memoria.jsonl`, `lembretes.db`, `rag.db`, `cota_nuvem.json`.

## Instalação do zero

Testado em Ubuntu com GNOME (Wayland) e PipeWire. Requisitos de hardware: com GPU NVIDIA de 6 GB, o Whisper `large-v3-turbo` (~1,2 GB) e o `qwen3.5:4b` cabem juntos na VRAM; sem GPU, o STT usa o `small` na CPU (~1,3–1,7 s por frase) e o despertar por voz fica desligado.

### 1. Pacotes do sistema

```bash
sudo apt install pipewire-bin wireplumber playerctl libnotify-bin curl xdg-utils
```

Também são usados: Google Chrome (tela em modo app e extensão), `systemd-run` (vem com o systemd) e, com GPU, o driver NVIDIA (`nvidia-smi`). Instale o [`uv`](https://docs.astral.sh/uv/) para criar o ambiente Python 3.13.

### 2. Ollama e o modelo local

Instale o [Ollama](https://ollama.com/download) e baixe o modelo:

```bash
ollama pull qwen3.5:4b
```

Para o modelo não sair da GPU entre um turno e outro, crie `/etc/systemd/system/ollama.service.d/keep-alive.conf`:

```ini
[Service]
Environment="OLLAMA_KEEP_ALIVE=-1"
```

e rode `sudo systemctl daemon-reload && sudo systemctl restart ollama`. O `systemd/jarvis-escuta` descarrega o modelo quando a escuta é pausada.

### 3. OpenJarvis

Instale pelo [instalador oficial](https://openjarvis.stanford.edu/) (fica em `~/.openjarvis`). Use sempre `~/.openjarvis/src/.venv/bin/jarvis`: o `jarvis` do PATH não tem as dependências do servidor. Configure:

```bash
J=~/.openjarvis/src/.venv/bin/jarvis
$J config set server.agent simple          # sem agente que executa ferramentas sozinho
$J config set traces.enabled false         # não guardar o texto das conversas
mkdir -p ~/.config/jarvis
cp config/perfil.exemplo.md ~/.config/jarvis/USER.md   # edite: quem você é (até 1.500 caracteres)
$J config set memory_files.user_path "~/.config/jarvis/USER.md"
$J config set memory_files.soul_path "~/.config/jarvis/SOUL.md"   # opcional: persona do Jarvis
```

Repita esses comandos se reinstalar o OpenJarvis. Depois de editar `USER.md` ou `SOUL.md`, reinicie a API.

### 4. Este repositório

```bash
git clone <este-repo> && cd jarvis-claps
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.txt
# opcional, para o Whisper na GPU (~2,2 GB de bibliotecas CUDA no .venv):
uv pip install --python .venv/bin/python -r requirements-stt-cuda.txt

cp config/vocabulario.exemplo.txt vocabulario.txt         # nomes e termos que o Whisper deve acertar
cp config/agenda.exemplo.toml agenda.toml                 # opcional: horários das aulas
cp config/comandos.local.exemplo.toml comandos.local.toml # opcional: atalhos pessoais
```

Baixe as vozes do Piper (não vêm no repositório) conforme [`docs/contexto.md`](docs/contexto.md), seção "Baixar as vozes do Piper"; os comandos conferem o SHA-256.

O `pyproject.toml` declara os mesmos pins dos `requirements*.txt` (ao mudar uma versão, mude nos dois). `pip install .` instala os comandos `jarvis-claps` e `jarvis-voz-mcp`, mas o serviço roda da pasta (o `tela.html` não vai no wheel nesta fase).

No `config.toml`, revise o que depende da sua máquina: `[audio] microfone_sem_fone` (nome do nó em `wpctl status` / `wpctl inspect <id>`, ou `""`), os programas de `[comandos.*]` (`ptyxis`, `nautilus`...) e os atalhos `github`/`projeto`.

### 5. Serviços na nuvem (opcionais)

Gemini, Fish Audio e Routinely vêm ativos no `config.toml`, mas sem a chave cada um avisa no log e usa a reserva local. Para usá-los, crie `.env` nesta pasta:

```bash
cat > .env <<'FIM'
GEMINI_API_KEY=...
FISH_API_KEY=...
FIM
chmod 600 .env
```

Para conversar pelo Claude usando o programa oficial `claude` (desligado por padrão), ative `[llm_claude] ativo = true` e `[llm] provedor = "claude"` no `config.toml`, e teste com `.venv/bin/python claps.py --testar-claude`. Cada pessoa usa a própria conta do Claude, gastando o limite do próprio plano (o mesmo do Claude Code); o código não lê token de login nem usa chave da API.

O Routinely (`ROUTINELY_API`, `ROUTINELY_TOKEN`) é um app pessoal do autor; deixe `[routinely] ativo = false`. Para rodar 100% local, desative também `[llm_nuvem]` e `[voz.fish]`.

### 6. Testar e calibrar

```bash
~/.openjarvis/src/.venv/bin/jarvis start          # sobe a API em 127.0.0.1:8000
JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest discover -s tests    # ~835 testes, sem microfone
.venv/bin/python claps.py --testar-servidor       # API e modelo
.venv/bin/python claps.py --testar-voz "Olá, eu sou o Jarvis."
.venv/bin/python claps.py --testar-nuvem          # só com GEMINI_API_KEY
.venv/bin/python claps.py --calibrar --salvar     # mede ruído, palmas e fala e grava os limiares no config.toml
.venv/bin/python claps.py -v                      # roda com medidor e tempos por turno
```

### 7. Serviços (início com a sessão gráfica)

Os arquivos de `systemd/` são modelos com `@REPO@` no lugar da pasta do clone:

```bash
mkdir -p ~/.config/systemd/user ~/.local/bin
for f in jarvis-api.service jarvis-claps.service; do
  sed "s#@REPO@#$PWD#g" systemd/$f > ~/.config/systemd/user/$f
done
install -m 755 systemd/jarvis-escuta ~/.local/bin/
systemctl --user daemon-reload
systemctl --user enable --now jarvis-api jarvis-claps
```

`jarvis-escuta` pausa e retoma a escuta (bom para um atalho de teclado do GNOME). Log: `journalctl --user -u jarvis-claps -f`. Com o serviço ativo, não rode o `claps.py` à mão: os dois disputam o microfone e as portas.

### 8. Extras

- **Servidor MCP no Claude Code:**
  ```bash
  claude mcp add --transport stdio jarvis-voz -- "$PWD/.venv/bin/python" -I "$PWD/mcp_voz.py"
  ```
- **Extensão do Chrome:** [`extensao-musica/README.md`](extensao-musica/README.md).
- Arquitetura detalhada, armadilhas e pendências: [`docs/contexto.md`](docs/contexto.md); próximos passos: [`docs/roadmap.md`](docs/roadmap.md).

## Licença

[GPL-3.0-or-later](LICENSE). O `claps.py` importa o `piper-tts` (GPL-3.0-or-later) no mesmo processo, então o projeto adota uma licença compatível. O OpenJarvis (Apache 2.0) é usado como serviço separado e não é redistribuído aqui.
