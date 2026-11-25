# Plano — Fase 1 do roadmap (começando pelo wake-word "Jarvis")

## Contexto
`docs/roadmap.md` (Fase 1) lista 7 itens independentes. Você escolheu começar pelo
**wake-word "Jarvis"**: depois da 1ª sessão aberta por palmas, chamar "Jarvis" abre a
sessão sem palmas (e "Jarvis, que horas são?" já responde). Os outros 6 itens vêm depois,
um bloco por vez, cada um com aprovação própria. Para mídia: **instalar `playerctl`**
(você instala; hoje não está no PATH, nem o `brightnessctl`).

Regras do projeto valem em todos os blocos: diff completo antes de aplicar, sem
git add/commit, testes só com microfone falso, disco medido antes/depois (hoje 76%),
nada de falas do usuário no log, atualizar `.context/session.md` ao fim.

---

## Bloco 1 — Wake-word "Jarvis" (detalhado)

### Como funciona hoje
- `modo_escuta` (`claps.py:1613`) lê blocos de 20 ms do `Microfone`, passa o pico ao
  `DetectorPalmas` (`claps.py:690`) e, com duas palmas, chama `executar_sessao`
  (`claps.py:1077`), que abre a `EscutaContinua`, fala a saudação e entra no laço de turnos.
- O Whisper já fica carregado (`_TRANSCRITOR`, `stt_local.py:67`) com Silero VAD
  (`vad_filter`) e devolve `logprob`; `FiltroTranscricao` (`sessao.py:118`) já recusa
  alucinações e confiança baixa (`[filtro] min_logprob`).

### Abordagem (a do roadmap, sem dependência nova)
RMS suavizado detecta uma fala curta → grava como `gravar_fala` (sem bipe) → Whisper já
carregado → se o texto **começa** com "jarvis" e passa no filtro, abre a sessão.
openWakeWord fica para depois (precisa instalar `onnxruntime` e o modelo é em inglês).

### Mudanças
1. **`config.toml` — nova seção `[despertar]`**
   - `ativo = true`, `apos_palmas = true` (só arma depois da 1ª sessão por palmas),
     `palavras = ["jarvis", "jarves", "djarvis"]` (variantes que o Whisper costuma soltar),
     `max_fala_s = 6.0`, `min_fala_s = 0.3`, `intervalo_min_s = 1.0` (entre tentativas),
     `frases_desarmar = ["volta para palmas", "modo palmas", "modo espera"]`.
2. **`sessao.py` — funções puras (fáceis de testar)**
   - `eh_despertar(cfg, texto) -> str | None`: normaliza (`normalizar`) e, se o 1º token
     (ignorando "ei", "ok", "oi") estiver em `palavras`, devolve o resto do pedido ("" se
     só chamou). Senão `None`. Reaproveitar `tokens`/`_EXTRAS`.
   - `eh_desarmar(cfg, texto) -> bool`: frase de `frases_desarmar`, mesmo estilo de
     `eh_encerramento` (`sessao.py:351`), com negação bloqueando.
3. **`claps.py` — `modo_escuta`**
   - Estado `armado` (em memória, zera ao reiniciar o serviço): vira `True` ao fim da
     1ª sessão por palmas; `False` com `eh_desarmar` dentro da sessão.
   - Com `armado`, cada bloco também alimenta a detecção de fala (mesma lógica de
     início/fim de `gravar_fala`: `silencio_rms`, `inicio_fala_blocos`, `silencio_s`),
     sem parar o `DetectorPalmas` (fala vira `pico_longo`, não conta como palma).
   - Extrair de `gravar_fala` (`claps.py:802`) um passo incremental reutilizável
     (ex.: classe `CapturaFala` com `processar(bloco, t) -> wav | None`) em vez de
     duplicar a lógica; `gravar_fala` passa a usá-la por dentro (mesmo comportamento).
   - Fala capturada com duração entre `min_fala_s` e `max_fala_s` → `transcrever` →
     `FiltroTranscricao.avaliar` + `incerta` → `eh_despertar`. Fora disso: descarta.
   - Não tentar enquanto `mcp_voz.TRAVA_FALA` estiver travada (aviso falando pelo
     alto-falante pode dizer "Jarvis") nem dentro de `intervalo_min_s` da última tentativa.
   - Durante a transcrição o pipe do `pw-record` continua enchendo: ao voltar, descartar
     o atrasado (`mic.descartar`) ou fechar/reabrir como já é feito após o bipe; se o STT
     estiver na reserva de CPU (~7 s), desligar o despertar por voz e avisar no log uma vez.
   - Despertou: `executar_sessao(..., pedido_inicial=resto)`.
4. **`claps.py` — `executar_sessao`**
   - Novo parâmetro `pedido_inicial: str | None = None` e retorno indicando se pediu
     para desarmar.
   - Com `pedido_inicial` não vazio: pula saudação e resumo do dia e processa o texto
     como 1º turno (mesmo caminho de um turno transcrito, sem novo STT). Extrair o corpo
     do turno ("texto → resposta") para uma função interna, chamada pelos dois caminhos.
   - Com `pedido_inicial == ""` (só "Jarvis"): saudação curta normal.
   - No laço de turnos, `eh_desarmar(texto)` → responde "Certo, senhor, só palmas." e marca.
5. **Log e privacidade**: fala recusada pelo despertar não aparece no log (só
   `despertar: ignorado` no `-v`, sem texto); aceita entra como turno normal.

### Testes (microfone falso, sem GPU)
- `tests/test_despertar.py` (novo):
  - `eh_despertar`: "Jarvis" → ""; "ei jarvis que horas são" → "que horas sao";
    "o jarvis é legal" → None; "jarves abre o chrome" → "abre o chrome".
  - `eh_desarmar`: frases positivas, "não volta para palmas" → False.
  - `modo_escuta` com `MicrofoneFalso` + transcritor falso: desarmado ignora fala;
    armado + texto "jarvis que horas são" chama `executar_sessao` com o pedido;
    texto sem "jarvis" não abre; trava de fala ativa não transcreve.
- `tests/test_gravacao.py` e `tests/test_sessao_fluxo.py` seguem passando
  (refator de `gravar_fala`/turno sem mudança de comportamento).
- Rodar a suíte inteira: `.venv/bin/python -m pytest -q`.

### Verificação manual (depois que você aprovar e reiniciar o serviço)
1. Duas palmas → sessão → "encerrar". 2. Dizer "Jarvis" → saudação. 3. "Jarvis, que
horas são?" → hora sem saudação. 4. Conversa/vídeo de fundo sem "Jarvis" por alguns
minutos → não abre (conferir `journalctl` no `-v`). 5. "volta para palmas" → voz para de abrir.

### Decisões que tomei (corrija se discordar)
- Armado só até reiniciar o serviço (não persiste em disco).
- "Jarvis" precisa ser a 1ª palavra (reduz falso disparo em conversa sobre o Jarvis).
- Funciona com e sem fone; sem fone, o bloqueio por `TRAVA_FALA` evita o próprio aviso.

---

## Blocos seguintes (cada um detalhado e aprovado quando chegar a vez)
2. **`comandos.local.toml` + multi-pesquisa por site** — `carregar_config` mescla um
   `comandos.local.toml` opcional (fora do git) em `[comandos]`; `[pesquisa.sites]` com
   URL fixa + `quote_plus` em `acoes.comando_pesquisa` (`acoes.py:294`) e
   `consulta_pesquisa` reconhecendo "no YouTube/GitHub/...".
3. **Mídia MPRIS com `playerctl`** (você instala antes) — ação local em `acao_local`
   (`claps.py:1241`): pausar, continuar, próxima, anterior, "o que está tocando".
4. **Fechar apps abertos pelo Jarvis** — `executar_comando` (`sessao.py:245`) com
   `--unit=jarvis-app-<nome>-<id>`, registro em memória, "fecha o <nome>" →
   `systemctl --user stop`.
5. **Previsão do tempo (Open-Meteo)** — cidade fixa no config, resposta em 1 frase.
6. **Timers e lembretes** — SQLite + thread usando a fila de `mcp_voz.py`.

## Primeiro passo ao executar
Salvar este Bloco 1 como `docs/plans/2026-11-25-fase1-wake-word.md` (autocontido, para
qualquer agente executar) e mostrar o diff do Bloco 1 antes de aplicar.
