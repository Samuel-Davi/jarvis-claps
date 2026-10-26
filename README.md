# jarvis-claps

Ativador por **duas palmas** para o OpenJarvis rodando localmente.

Bata duas palmas → ouve um bipe → fale → a fala é transcrita pelo servidor do
OpenJarvis e a resposta do modelo aparece no terminal.

## Como funciona

- O áudio vem do `pw-record` (PipeWire) como PCM cru por um pipe. Enquanto
  espera as palmas, o script **só mede o volume**: nada é gravado nem salvo em disco.
- Depois da ativação, a fala é gravada **na memória** até ~1,5 s de silêncio
  (com limite máximo de tempo) e enviada para:
  - `POST http://127.0.0.1:8000/v1/speech/transcribe` (campo `file` + `language`)
  - `POST http://127.0.0.1:8000/v1/chat/completions`
- O host é fixo em `127.0.0.1` no código. Proxies do ambiente são ignorados.
- Não inicia sozinho: nada é instalado na inicialização do sistema.

## Requisitos

- PipeWire com `pw-record` e `pw-play` (padrão no Ubuntu).
- Servidor do OpenJarvis rodando, com STT disponível:
  `jarvis gui` (sobe API + interface) ou `jarvis start` (só a API).
- `uv` (já instalado pelo OpenJarvis) para criar o venv.

## Instalação (venv próprio, separado do OpenJarvis)

```bash
cd ~/Desktop/myarchives/studies/github/jarvis-claps
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

Dependências: `numpy` e `piper-tts` (voz).

## Uso

```bash
# 1) Verificar a API (não usa o microfone)
.venv/bin/python claps.py --testar-servidor

# 2) Calibrar: mede ruído ambiente, 3 palmas e uma frase; mostra sugestões
.venv/bin/python claps.py --calibrar
.venv/bin/python claps.py --calibrar --salvar   # grava limiar e silencio_rms no config.toml

# 3) Testar só a voz (sem microfone e sem servidor)
.venv/bin/python claps.py --testar-voz "Olá, eu sou o Jarvis."

# 4) Escutar
.venv/bin/python claps.py
.venv/bin/python claps.py -v    # com medidor de volume, útil para ajustar o limiar
```

Ajustes ficam em `config.toml` (limiar, intervalo entre palmas, silêncio,
tempo máximo, modelo, idioma, `system_prompt`, bipe).

O silêncio do fim da fala é cortado antes do envio (fica só `manter_silencio_s`).
No servidor, o áudio recebido é gravado num arquivo temporário em `/tmp`
(tmpfs, na memória) só durante a transcrição e apagado logo em seguida.

## Voz (Piper TTS, local)

A resposta é falada pelo [Piper](https://github.com/OHF-voice/piper1-gpl)
(`piper-tts`, licença GPL-3.0-or-later), com a voz `pt_BR-faber-medium`
(dataset CC0) do repositório `rhasspy/piper-voices`. O texto é limpo de
markdown, links e emojis, e tocado frase por frase pelo `pw-play`, por pipe
(nada é gravado em disco). O microfone fica fechado enquanto o Jarvis fala.
Ctrl+C interrompe a fala. Desative em `[voz] ativo = false`.

`[voz] tom` (0,8 a 1,0) deixa a voz mais grave sem mudar muito a duração.
Para testar combinações sem editar o config:

```bash
.venv/bin/python claps.py --testar-voz "Bom dia, senhor." --tom 0.9 --velocidade 1.1
.venv/bin/python claps.py --testar-voz "Bom dia, senhor." --voz pt_BR-jeff-medium
```

`--voz NOME` troca a voz só naquela execução (o arquivo `voices/NOME.onnx` e o
`.onnx.json` precisam estar baixados). Para trocar de forma permanente, edite
`[voz] modelo` no `config.toml`.

Baixar a voz (já feito na instalação; confira o SHA-256):

```bash
mkdir -p voices
B=https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/faber/medium
curl -fL -o voices/pt_BR-faber-medium.onnx      "$B/pt_BR-faber-medium.onnx"
curl -fL -o voices/pt_BR-faber-medium.onnx.json "$B/pt_BR-faber-medium.onnx.json"
echo "858555e3a064209c57088fe6bd70c4c3dc54d03eaa00c45d5ecaf43a33f95aa7  voices/pt_BR-faber-medium.onnx" | sha256sum -c -
```

A pasta `voices/` fica fora do git.

## Comparar transcrições (debug do STT)

`--salvar-audio` grava cada WAV enviado ao servidor em `debug_audio/` (fora do
git). Atenção: são gravações da sua voz em disco; apague a pasta quando não
precisar mais. Depois, `comparar_stt.py` transcreve esses arquivos com o
faster-whisper direto (sem o servidor), em `language="pt"`, e mostra texto e
tempo por arquivo e por configuração. Ele usa um venv separado, `.venv-stt`:

```bash
uv venv --python 3.13 .venv-stt
uv pip install --python .venv-stt/bin/python -r requirements-stt.txt
uv pip install --python .venv-stt/bin/python -r requirements-stt-cuda.txt   # só para --device cuda

.venv/bin/python claps.py --salvar-audio          # fale algumas frases
.venv-stt/bin/python comparar_stt.py --modelo base small --device cpu cuda --permitir-download
```

Sem `--permitir-download`, o script usa só os modelos que já estão no cache do
Hugging Face (`~/.cache/huggingface/hub`).

## Transcrição (STT)

`[stt] backend = "local"` (padrão) transcreve no próprio jarvis-claps com o
faster-whisper (`small`, CPU, int8): o modelo é carregado uma vez na
inicialização e o áudio é passado em memória. O vocabulário de
`vocabulario.txt` (um termo por linha, fora do git) vira o `initial_prompt`,
o que melhora nomes como "Jarvis" e "VS Code":

```bash
cp vocabulario.exemplo.txt vocabulario.txt   # e acrescente seus termos
.venv/bin/python claps.py --testar-stt debug_audio/ALGUM.wav   # sem microfone
```

`backend = "servidor"` usa a rota `/v1/speech/transcribe` do OpenJarvis (sem
vocabulário). Se o modelo local não carregar, o script avisa e usa o servidor.

## Perfil do usuário

O perfil (fatos sobre você) não fica neste repositório: ele é o `USER.md` do
OpenJarvis, que o servidor injeta no system prompt de todos os clientes
(jarvis-claps, interface web, `jarvis chat`). `perfil.exemplo.md` é só um modelo.

- Onde fica: `~/.config/jarvis/USER.md` (perfil) e `~/.config/jarvis/SOUL.md`
  (persona), fora de `~/.openjarvis`, que o `jarvis-uninstall` apaga inteira.
  O OpenJarvis aponta para eles em `[memory_files]` do `~/.openjarvis/config.toml`.
- Depois de reinstalar o OpenJarvis (o `config.toml` dele é recriado), repita:

  ```bash
  jarvis config set memory_files.user_path "~/.config/jarvis/USER.md"
  jarvis config set memory_files.soul_path "~/.config/jarvis/SOUL.md"
  ```
- Limite: 1.500 caracteres (`[system_prompt] user_max_chars`); acima disso o
  texto é cortado.
- O servidor lê o arquivo uma vez: depois de editar, `jarvis stop` e `jarvis start`.
- O `claps.py -v` avisa se o perfil estiver vazio ou acima do limite.

## Modo sessão (conversa contínua)

Com `[sessao] ativo = true`, duas palmas abrem uma sessão: abre a tela local
(Chrome `--app` em `http://127.0.0.1:8765/`, ou o navegador padrão), o Jarvis
cumprimenta por voz e a conversa segue sem palmas, com memória das últimas
`max_trocas` trocas. A sessão encerra com "encerrar"/"tchau"/"até logo", duas
palmas, ou `inatividade_s` sem fala. Transcrições vazias, curtas, repetitivas
ou alucinações conhecidas do Whisper são ignoradas (motivo no `-v`).

A tela é uma visualização em canvas (anéis e partículas, sem chat) que reage
ao estado e ao nível do áudio: o microfone enquanto ouve e a voz do Jarvis
enquanto fala. Abre em tela cheia (`[tela] tela_cheia`, sai com F11) e mostra
só a última frase do Jarvis como legenda (`[tela] legenda`); o texto do
usuário nunca é enviado à página.

Comandos locais ficam em `[comandos.<nome>]` (frases fixas -> programa fixo,
sem shell) e são reconhecidos antes de chamar o modelo. `--sem-tela` desliga a
tela. Com `[sessao] ativo = false` (padrão), duas palmas = uma pergunta.

## Como parar

- `Ctrl+C` no terminal onde está rodando. O `pw-record` é encerrado junto.
- Se o terminal foi fechado de forma abrupta e algo ficou para trás:
  `pgrep -a pw-record` para ver, e `kill <PID>` para encerrar.

## Desinstalar

Tudo fica dentro desta pasta (o venv inclusive). Para remover:

```bash
rm -rf ~/Desktop/myarchives/studies/github/jarvis-claps
```

Nada foi alterado no OpenJarvis, no sistema ou nos arquivos de shell. O `uv`
pode manter uma cópia do numpy no cache compartilhado (`~/.cache/uv`); isso é
opcional de limpar e afeta outros projetos que usam o uv.

## Limitações

- Bater na mesa, estalar os dedos ou portas batendo podem disparar. Calibre e
  ajuste `limiar` / `duracao_max_ms`.
- O microfone fica fechado enquanto a transcrição e o chat estão em andamento.
- A transcrição em CPU leva alguns segundos por frase.
