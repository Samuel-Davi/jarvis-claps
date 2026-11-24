# jarvis-claps

> **EN —** A clap-and-voice activator for a locally running [OpenJarvis](https://github.com/open-jarvis/OpenJarvis) server. Two claps open a hands-free voice session: speech is transcribed locally (faster-whisper), answered by a local LLM through OpenJarvis/Ollama, and spoken back with Piper TTS, while a fullscreen visualization shows the state. Everything talks to `127.0.0.1` only; nothing in the normal flow leaves the machine. Linux/PipeWire only. Documentation is in Portuguese.

Assistente de voz 100% local. Duas palmas abrem uma conversa contínua: a fala é transcrita na própria máquina, respondida por um modelo local via OpenJarvis e falada de volta, enquanto uma tela mostra o estado em tempo real. Nenhum serviço externo é chamado no fluxo normal.

> **Estado: em desenvolvimento ativo.** Funcionam: palmas, sessão contínua com o microfone sempre aberto, STT local, LLM local, voz Piper, tela, comandos locais por voz, encerramento por voz, agenda, contas e pesquisa no navegador respondidas sem o LLM. Em ajuste: erros de transcrição em nomes próprios (vocabulário) e a validação dessas mudanças com o microfone real.

📹 **Demonstração:** [VÍDEO — link a preencher]

## Como funciona

```mermaid
flowchart LR
    A[👏 Duas palmas<br/>DetectorPalmas] --> B[🎙️ Gravação da fala<br/>RMS sem DC + mediana móvel]
    B --> C[📝 STT local<br/>faster-whisper small + vocabulário]
    C --> D{Filtro e comandos<br/>sessao.py}
    D -- comando fixo --> E[Programa de argv fixo]
    D -- texto --> F[OpenJarvis<br/>agente simple, sem ferramentas]
    F --> G[Ollama<br/>qwen3.5:4b]
    G --> H[🔊 Piper TTS<br/>frase por frase]
    H --> I[🖥️ Tela<br/>estado, níveis e última frase do Jarvis]
```

O áudio vem do `pw-record` (PipeWire) como PCM por pipe; enquanto espera as palmas, o programa só mede o volume e não grava nada em disco. A fala fica em memória até o fim do silêncio.

## O que é meu e o que é de terceiros

**Meu código (este repositório):** detecção de palmas e de fala, STT com vocabulário, modo sessão, filtro de alucinações, comandos fixos, a tela (HTTP + SSE + canvas) e as medições por turno.

**De terceiros (dependências, não incluídas aqui):**

| Projeto | Papel | Licença (fonte, consultada em 2026-10-28) |
|---|---|---|
| [OpenJarvis](https://openjarvis.stanford.edu/) (Stanford) | Servidor de LLM. **Usado como está, o código dele não foi modificado.** Só a configuração dele foi ajustada (ver "Guardrails"). | Apache 2.0 (arquivo `LICENSE` do repositório) |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) / [CTranslate2](https://github.com/OpenNMT/CTranslate2) | Transcrição de fala | MIT (metadados dos pacotes instalados) |
| [Piper](https://github.com/OHF-voice/piper1-gpl) (`piper-tts`) | Síntese de voz | **GPL-3.0-or-later** (metadados do pacote) |
| [Ollama](https://github.com/ollama/ollama) | Execução do modelo local | MIT ([LICENSE](https://github.com/ollama/ollama/blob/main/LICENSE)) |
| [Qwen3.5-4B](https://huggingface.co/Qwen/Qwen3.5-4B) (`qwen3.5:4b`) | Modelo de linguagem, baixado à parte e não redistribuído | Apache 2.0, segundo os metadados da página no Hugging Face. A página do modelo no Ollama não informa a licença. |
| Vozes `pt_BR-*` do [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices) | Baixadas à parte e não redistribuídas | Segundo o model card de cada voz: faber, cadu e jeff, CC0; edresson, CC BY 4.0 (exige atribuição) |
| numpy, av | Áudio | BSD-3-Clause (metadados dos pacotes instalados) |

## Decisões técnicas e números

Referência de hardware: notebook com GPU NVIDIA de 6 GB, 14 GB de RAM, Ubuntu, PipeWire, GNOME (Wayland). Os números abaixo foram medidos nele e não são garantia em outra máquina.

| Decisão | Motivo | Medido |
|---|---|---|
| **STT local (Whisper `small` + `initial_prompt`) em vez do STT do servidor** | O `base` do servidor errava a maioria das frases de teste; o `small` com vocabulário foi melhor (avaliação informal com 7 frases gravadas por mim, sem gabarito formal). A rota do OpenJarvis não aceita `initial_prompt` nem `beam_size`. | 7 WAVs gravados com `--salvar-audio`, transcritos com `comparar_stt.py`. O `base` acertou 2 das 7; o `small` com vocabulário foi melhor, em avaliação informal com 7 frases gravadas por mim, sem gabarito formal. |
| **`beam_size = 5`** | Foi a única configuração que acertou todas as frases. | ~1,3–1,7 s por frase na CPU (int8), nos mesmos 7 WAVs. |
| **`cpu_threads = 8`** | ~25% mais rápido que 4 threads; 12 não ganhou nada. | `comparar_stt.py` variando as threads, nos mesmos WAVs. |
| **CPU em vez de CUDA** | O ctranslate2 4.7.1 exige `libcublas.so.12` (CUDA 12 + cuDNN 9, ~2,5 GB via pip), que não estão instaladas. A CPU bastou. | Não medido em CUDA. |
| **RMS sem DC offset + mediana móvel de 5 blocos** | O microfone tem DC offset, que inflava o RMS. A mediana de 5 blocos de 20 ms ignora cliques de até 40 ms. | Validado em simulação com cliques sintéticos. Cliques de 60–100 ms ainda podem iniciar fala (limitação conhecida). |
| **Piper para a voz** | Local, sem chave, e toca frase por frase por pipe, então o áudio começa antes de a resposta terminar. | RTF ~0,07 na CPU (tempo de síntese ÷ duração do áudio, impresso pelo `claps.py -v`). |

## Guardrails

- **Comandos fixos, sem shell.** Cada comando é uma frase fixa mapeada para um `argv` fixo no `config.toml` (`sessao.py`). **Nada do que é falado ou gerado pelo modelo entra no comando.** Única exceção: em `[pesquisa]` (`acoes.py`), a consulta falada entra só codificada (`quote_plus`) no parâmetro de uma URL `https://` fixa do config. Contas faladas são avaliadas por uma árvore AST restrita a números e operadores, nunca por `eval`.
- **Servidor sem ferramentas.** O OpenJarvis roda com `agent = "simple"` e a requisição não envia `tools`. Com o `orchestrator`, o chat podia ler arquivos e executar Python sem confirmação.
- **Microfone fechado enquanto o Jarvis fala**, para evitar eco e realimentação. Ele reabre descartando o transitório.
- **A tela nunca recebe o texto do usuário.** Ela recebe só o estado, os níveis de áudio e a última frase do Jarvis (`tela.py`). O HTML não usa bibliotecas nem CDN.
- **Tudo em `127.0.0.1`.** O host é fixo no código, as portas são 8000 (API) e 8765 (tela), e proxies do ambiente são ignorados.
- **Privacidade em disco.** O áudio não é gravado, a menos que você use `--salvar-audio`. Os traces do OpenJarvis, que guardavam o texto de cada troca, foram desligados na configuração dele.

## Latência por turno

Medida com `claps.py -v` (linhas `⏱ turno:`). Tabela a preencher depois da gravação.

| Etapa | Mediana (s) | Pior caso (s) | Observação |
|---|---|---|---|
| Espera do silêncio (`silencio_s`) | | | |
| STT (Whisper small, CPU) | | | |
| LLM até a primeira frase | | | |
| Piper até o primeiro som | | | |
| **Total (fim da fala → primeiro som)** | | | |

## Limitações

- **O modelo de 4B inventa fatos.** Não tem acesso a internet, arquivos nem programas, e responde com confiança mesmo quando não sabe.
- **A voz é robótica.** Não há voz pt_BR de qualidade `high` no repositório oficial do Piper.
- **Latência.** São vários segundos entre o fim da fala e a resposta: espera do silêncio, STT (~1,3–1,7 s), LLM e síntese.
- **Só Linux com PipeWire** (`pw-record`, `pw-play`) e sessão gráfica. Não há suporte a Windows nem macOS.
- Bater na mesa, estalar os dedos ou portas batendo podem disparar as palmas.
- Cliques de 60–100 ms ainda podem ser tomados por fala.

## Configuração pessoal

Ficam fora do git; cada um cria os seus a partir dos modelos versionados:

- `~/.config/jarvis/USER.md`: perfil que o OpenJarvis injeta no prompt (modelo: `perfil.exemplo.md`).
- `vocabulario.txt`: termos que o Whisper deve reconhecer, um por linha (modelo: `vocabulario.exemplo.txt`).
- `agenda.toml`: horários das aulas, que o Jarvis responde sem o LLM (modelo: `agenda.exemplo.toml`).

Os `[comandos.*]` ficam no `config.toml`, que é versionado: use `~` em vez de caminhos absolutos e não ponha nada pessoal.

## Como rodar

Requisitos: PipeWire, `uv`, Python 3.13, OpenJarvis instalado e Ollama com o modelo já baixado.

```bash
git clone <este-repo> && cd jarvis-claps
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.txt

# Vozes do Piper (não vêm no repositório): comandos e SHA-256 em
# docs/contexto.md, seção "Baixar as vozes do Piper"
cp vocabulario.exemplo.txt vocabulario.txt   # acrescente seus termos

# Sem microfone:
.venv/bin/python claps.py --testar-servidor
.venv/bin/python claps.py --testar-voz "Olá, eu sou o Jarvis."

# Com microfone:
.venv/bin/python claps.py --calibrar
.venv/bin/python claps.py -v
```

Para iniciar com a sessão gráfica, copie `systemd/` para `~/.config/systemd/user/` e rode `systemctl --user daemon-reload`. Detalhes, armadilhas e pendências estão em [`docs/contexto.md`](docs/contexto.md).

## Licença

[GPL-3.0-or-later](LICENSE). O `claps.py` importa o `piper-tts` (GPL-3.0-or-later) no mesmo processo, então o projeto adota uma licença compatível. O OpenJarvis (Apache 2.0) é usado como serviço separado e não é redistribuído aqui.
