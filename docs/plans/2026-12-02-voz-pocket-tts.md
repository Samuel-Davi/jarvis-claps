# Voz local clonada com Kyutai Pocket TTS (teste e, se aprovado, integração)

Objetivo: ter uma voz parecida com a do Fish Audio rodando 100% local, na CPU, no lugar do Piper
(`pt_BR-faber-medium`). A voz do Fish não pode ser baixada; o caminho é clonar a partir de um
trecho de áudio de referência. O Pocket TTS (Kyutai, ~100M parâmetros, CPU, português desde
abril de 2026, clona voz a partir de um `.wav`) foi o escolhido para o primeiro teste.

Por que não um modelo na GPU: a RTX 4050 tem 6 GB e já usa ~5,4 GB (Ollama ~4,1 GB + Whisper do
claps ~1,2 GB). Chatterbox, XTTS, F5 e fish-speech não cabem junto.

O plano tem duas fases separadas por um **portão de decisão do usuário (G1)**. A fase 2 só começa
com aprovação explícita.

## Regras (copiadas do CLAUDE.md, valem para todo o plano)
- Responder em português. Não inventar: citar arquivo e trecho, ou dizer "não encontrei".
- **Não instalar nada nem baixar modelos sem aprovação do usuário.** Medir o disco (`df -h ~`)
  antes e depois; parar se passar de 90% (hoje está em 81%).
- Nunca usar o microfone real nem abrir o Chrome. Testes com `JARVIS_SEM_MICROFONE=1`.
  Tocar áudio no alto-falante (pw-play) é permitido.
- Nunca imprimir perfil, vocabulário, tokens ou chaves (inclusive `HF_TOKEN`).
- Não alterar `~/.openjarvis`, `evals/prompt.txt`, `evals/frases.jsonl`.
- Mostrar o diff completo antes de aplicar. Mudança em `config.toml` só com diff aprovado.
  Não fazer `git add` nem commit.
- O serviço systemd roda desta pasta: não rodar `claps.py` à mão com o serviço ativo
  (pausar com `systemctl --user stop jarvis-claps`; retomar com `start`).
- Testes: `JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest discover tests` (unittest, não pytest).

## Fase 1 — Teste isolado (não mexe no Jarvis)

### P0. Pré-requisitos (usuário)
1. **Áudio de referência**: o usuário coloca em `voices/referencia_jarvis.wav` um trecho
   **limpo** de 10 a 20 s da voz desejada (sem música nem ruído; de preferência áudio original,
   não sintético: clonar de áudio sintético tende a achatar a voz). `voices/` e `*.wav` já estão
   no `.gitignore`. Não gerar esse áudio pelo Fish Audio (sem crédito hoje, e a licença dos
   modelos do Fish proíbe usar a saída para treinar outros modelos).
   Se a voz for de um dublador real: uso pessoal apenas.
2. **Pesos com clonagem**: o repositório `kyutai/pocket-tts` no Hugging Face pode exigir aceitar
   os termos e estar logado (existe um `kyutai/pocket-tts-without-voice-cloning` separado, sinal
   de que o com clonagem é restrito). Se pedir, o usuário aceita os termos no site e faz
   `huggingface-cli login` por conta própria. O agente nunca digita nem imprime o token.

### P1. Instalação isolada (pedir aprovação antes, com o tamanho estimado)
- Venv separado para não tocar no `.venv` do serviço: `.venv-pocket/` (já coberto por `.venv*/`
  no `.gitignore`).
- Comandos (mostrar ao usuário e esperar o "sim"):
  ```bash
  df -h ~ | tail -1
  python3 -m venv .venv-pocket
  .venv-pocket/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu
  .venv-pocket/bin/pip install pocket-tts numpy
  df -h ~ | tail -1
  du -sh .venv-pocket ~/.cache/huggingface
  ```
  O `torch` só de CPU evita baixar as bibliotecas CUDA (vários GB). Se `pocket-tts` puxar outro
  `torch` com CUDA, parar e avisar.
- Ler a API real da versão instalada antes de escrever código (não confiar em memória):
  `.venv-pocket/bin/python -c "import pocket_tts, inspect; print(pocket_tts.__file__)"` e o
  README do pacote. Anotar: como carregar o modelo **em português** (idioma ou bundle
  `portuguese`), como passar o `.wav` de referência, se há geração em streaming, a taxa de
  amostragem e o tipo da saída. Referência da época da pesquisa (conferir):
  `TTSModel.load_model()`, `get_state_for_audio_prompt(wav)`, `generate_audio(estado, texto)`
  devolvendo um tensor 1D, `tts_model.sample_rate`.

### P2. Script de medição `bench_pocket.py` (raiz do projeto, como o `comparar_stt.py`)
Roda só no `.venv-pocket`. Não importa `claps.py` (evita numpy/piper/PipeWire do serviço).
- Argumentos: `--referencia voices/referencia_jarvis.wav`, `--threads N` (padrão 8),
  `--tocar` (toca cada frase com `pw-play --rate <taxa> --channels 1 --format s16 --raw -`),
  `--saida debug_audio/pocket/` (WAVs, já ignorado pelo git).
- Frases fixas em português, cobrindo os casos reais do Jarvis:
  1. "Pois não, senhor."
  2. "São quinze e quarenta e dois. Você tem uma reunião às dezesseis horas."
  3. "Claude Code quer rodar um comando. Aprova?"
  4. "A previsão para amanhã é de vinte e três graus, com chance de chuva à tarde."
  5. Um parágrafo de ~40 palavras com acentos, "ç", "ão" e números por extenso.
- Medir e imprimir por frase: tempo de carga do modelo (uma vez), tempo para calcular o estado da
  voz (uma vez), **tempo até o 1º áudio** (se houver streaming; senão, tempo total da frase),
  tempo de síntese, duração do áudio, RTF = síntese / duração. No fim: pico de RAM
  (`resource.getrusage(resource.RUSAGE_SELF).ru_maxrss`) e o uso de CPU.
- Comparar com o Piper atual nas mesmas frases (o serviço não precisa parar; só gera áudio):
  `.venv/bin/python claps.py --testar-voz "<frase>"` com o serviço parado, **ou** apenas citar os
  números que o `-v` do serviço já mostra no journal ("voz: 1º áudio em …, RTF …").
- Rodar duas vezes: `--threads 4` e `--threads 8` (a máquina tem 16 núcleos; o Ollama e o
  Whisper também usam CPU).

### G1. Portão de decisão (usuário)
Apresentar uma tabela com os números e pedir que o usuário escute os WAVs. Critérios sugeridos:
| Critério | Meta |
|---|---|
| Tempo até o 1º áudio, frase 1 | ≤ 0,8 s |
| RTF médio | ≤ 0,5 |
| Pico de RAM | ≤ 1,5 GB (hoje há ~3,8 GB livres) |
| Português | pronúncia correta de "ão", "ç", números e "senhor", sem sotaque estrangeiro forte |
| Semelhança com a voz de referência | aprovada de ouvido pelo usuário |

- **Reprovado**: parar. Registrar os números em `.context/session.md`. Próxima alternativa:
  treinar uma voz Piper (TextyMcSpeechy, https://github.com/domesticatedviking/TextyMcSpeechy),
  que exige outro plano. Perguntar ao usuário se quer remover o `.venv-pocket` (mostrar o tamanho).
- **Aprovado**: pedir autorização para a fase 2 (inclui instalar `pocket-tts` e o `torch` de CPU
  também no `.venv` do serviço; informar o aumento de RAM medido).

## Fase 2 — Integração (só depois do "sim" no G1)

### I1. Módulo `voz_pocket.py` (novo)
Mesmo papel do `voz_fish.py`: o motor fica fora do `claps.py`, e o `claps.py` só monta a cadeia.
- `def cliente(cfg_voz: dict, pasta: Path, verboso: bool) -> "PocketTTS | None"`: lê
  `[voz.pocket]`; devolve `None` se `ativo` for falso, se o pacote não importar ou se a referência
  não existir (imprime um aviso curto com o motivo, sem o caminho completo do HOME se puder evitar).
- `class PocketTTS`: carrega o modelo e calcula o estado da voz **uma vez** no `__init__`
  (`torch.set_num_threads(threads)`). Atributo `taxa` (Hz do modelo).
  `def blocos(self, texto: str)`: gerador que produz tuplas `(float32 -1..1, bytes s16le)`, o
  mesmo formato que `Voz._tocar` consome (ver `Voz.falar`, que monta
  `(b.audio_float_array, b.audio_int16_bytes)`). Sintetizar por frase (separar em `.`, `!`, `?`,
  `…`, `;`) ou pelo streaming nativo, se existir, para o 1º áudio sair cedo. Converter com
  `np.clip(x, -1, 1)` e `(x * 32767).astype("<i2").tobytes()`.
- Importar `torch` e `pocket_tts` só dentro de `cliente()`/`__init__` (import tardio), para os
  testes não dependerem deles.

### I2. Encaixe no `claps.py`
Ordem desejada: Fish (se houver crédito) → Pocket → Piper.
- Nova classe `VozPocketComReserva` em `claps.py`, perto de `VozComReserva`, com a mesma
  interface que `VozComReserva` usa de `self.local`: `falar(texto, ao_nivel, parar) -> bool`,
  `_tocar(blocos, taxa, ao_nivel, parar) -> bool` e o atributo `ultima_medida`.
  - `falar`: `limpo = limpar_para_fala(texto)`; tenta
    `self.piper._tocar(self.pocket.blocos(limpo), self.pocket.taxa, ao_nivel, parar)`.
    Se der exceção **antes** do 1º áudio (`ultima_medida` nula ou `audio_s == 0`), cai para
    `self.piper.falar(texto, ao_nivel, parar)`, sem repetir fala. Erro depois de já ter tocado
    áudio: registrar só o tipo da exceção (nunca o texto falado) e devolver.
  - `_tocar`: delega para `self.piper._tocar` (o Fish continua tocando pelo mesmo caminho).
  - `ultima_medida`: copiar de `self.piper.ultima_medida` após cada fala.
- Em `carregar_voz`: depois de criar `local = Voz(...)`, se `voz_pocket.cliente(...)` devolver um
  motor, `local = VozPocketComReserva(motor, local, verboso)`; então `com_fish(cfg, local, verboso)`
  como hoje. Fazer o mesmo no ramo `--testar-voz` de `main()` (hoje ele chama `Voz(...)` direto e
  depois `com_fish`). Adicionar `--sem-pocket` para comparar com o Piper sem editar o config.
- `tom` e `velocidade` do `[voz]` valem só para o Piper; o Pocket toca na taxa do modelo.
- `mcp_voz.py` (`_falar_direto`) usa `claps.Voz(self.cfg)` direto quando o serviço está parado:
  **deixar como está** (Piper), porque carregar torch no servidor MCP pesa. Citar isso no resumo.

### I3. Config (mostrar o diff ao usuário antes)
```toml
[voz.pocket]
# Kyutai Pocket TTS local (CPU), voz clonada de um trecho de áudio. Sem ele, fala pelo Piper.
ativo = false               # o usuário liga depois de testar
referencia = "voices/referencia_jarvis.wav"
idioma = "portuguese"       # conferir o nome exato na API instalada (P1)
threads = 8                 # o valor que ganhou no P2
```
Adicionar também a dependência opcional (ex.: `requirements-pocket.txt` com `pocket-tts` e a nota
do `--index-url` do torch de CPU), sem mexer no `requirements.txt`.

### I4. Testes `tests/test_voz_pocket.py` (unittest, sem torch, sem áudio real)
Usar um motor falso com `taxa = 24000` e `blocos()` que devolve 2 blocos de silêncio, e um
`piper` falso com `_tocar` e `falar` que registram chamadas.
1. `falar` usa o Pocket e não chama `piper.falar`.
2. Exceção no 1º bloco do Pocket → cai para `piper.falar` uma única vez.
3. Exceção depois do 1º bloco → não repete pela reserva; o log não contém o texto falado.
4. `parar` setado → devolve True e não cai para o Piper.
5. `voz_pocket.cliente` devolve None com `ativo = false`, com referência ausente e quando o
   import de `pocket_tts` falha (simular com `unittest.mock.patch.dict(sys.modules, {"pocket_tts": None})`).
6. Cadeia em `carregar_voz`: com Fish disponível, `VozComReserva.local` é o `VozPocketComReserva`.
Rodar a suíte completa e o roteador (`.venv/bin/python evals/eval_roteador.py`, sem regressão).

### I5. Teste manual (com o serviço parado)
```bash
systemctl --user stop jarvis-claps
.venv/bin/python claps.py --testar-voz "Pois não, senhor. São quinze horas."
.venv/bin/python claps.py --testar-voz "Pois não, senhor. São quinze horas." --sem-pocket
systemctl --user start jarvis-claps
journalctl --user -u jarvis-claps -n 30
```
Conferir no journal: "voz: 1º áudio em …" e o RSS do processo (`systemctl --user status jarvis-claps`).

## Critério de conclusão
- Fase 1: tabela de números do P2 + WAVs em `debug_audio/pocket/` + decisão do usuário no G1.
- Fase 2: suíte verde, roteador sem regressão, `--testar-voz` falando pelo Pocket com reserva no
  Piper, `[voz.pocket] ativo = false` no repo até o usuário ligar, disco < 90%.
- Atualizar `.context/session.md` (máx. 20 linhas, sem falas do usuário nem tokens).

## Fontes da pesquisa (2026-12-02)
- Pocket TTS: https://github.com/kyutai-labs/pocket-tts , https://huggingface.co/kyutai/pocket-tts
- Seis idiomas na CPU: https://alphasignal.ai/news/kyutai-s-pocket-tts-now-speaks-6-languages-faster-than-real-time-on-cpu.md
- Alternativa (fine-tune Piper): https://github.com/domesticatedviking/TextyMcSpeechy
- Licença dos modelos Fish (restrição de uso da saída): https://huggingface.co/Hashhasapi/s2-pro/blob/main/LICENSE.md
