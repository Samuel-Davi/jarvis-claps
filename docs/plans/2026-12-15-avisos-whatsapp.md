# Avisos do WhatsApp por voz — plano de implementação

> **Para agentes:** use superpowers:executing-plans (ou subagent-driven-development) tarefa a tarefa.
> Regras do CLAUDE.md valem: mostrar o diff antes de aplicar, **não** fazer `git add`/commit (o
> usuário commita), rodar testes com `JARVIS_SEM_MICROFONE=1`, nada de microfone nem Chrome.

**Objetivo:** quando o celular notificar uma mensagem do WhatsApp, o Jarvis fala
"Mensagem de João no WhatsApp." (só quem mandou), sem nunca ler o texto nem responder.

**Arquitetura:** novo `notificacoes.py` lê `busctl --user monitor --json=short` (chamadas
`org.gtk.Notifications.AddNotification` feitas pelo GSConnect), extrai o remetente, agrupa e
entrega a `avisos.receber` (fila de `mcp_voz.py`). Iniciado em `claps.modo_escuta`.

**Tecnologia:** Python stdlib (`subprocess`, `json`, `threading`, `queue`, `re`), `busctl`
(systemd 259). Nenhuma dependência nova.

**Design:** `docs/plans/2026-12-15-avisos-whatsapp-design.md`.

## Restrições globais
- O texto da mensagem nunca sai de `extrair` (não vai para variável longa, log, exceção, aviso).
- O nome do remetente só vai para o aviso falado; o log mostra só categoria/contagem.
- argv fixo, sem shell: `["busctl", "--user", "monitor", "--json=short", "--match", MATCH]`,
  `MATCH = "type='method_call',interface='org.gtk.Notifications',member='AddNotification'"`.
- Só aceita `app_id == "org.gnome.Shell.Extensions.GSConnect"`.
- Config `[notificacoes]`: `ativo = false`, `pacotes = ["com.whatsapp", "com.whatsapp.w4b"]`,
  `apps = ["WhatsApp", "WhatsApp Business"]`, `juntar_s = 20`, `max_por_minuto = 3`.

## Formato da linha (capturado em 2026-12-15 neste PC)
```json
{"type":"method_call","member":"AddNotification","interface":"org.gtk.Notifications",
 "payload":{"type":"ssa{sv}","data":["org.gnome.Shell.Extensions.GSConnect",
  "dev123|0|com.whatsapp|42|abc",
  {"title":{"type":"s","data":"WhatsApp"},"body":{"type":"s","data":"Fulano: texto"}}]}}
```

## Foco da revisão
1. Grupo: corpo "Família: Ana: oi" → avisa "Família" (nome da conversa), não "Ana: oi".
2. Notificação-resumo ("5 mensagens novas", corpo sem ": ", título == corpo) → nenhum aviso.
3. Linha não-JSON, payload truncado ou de outro app → ignorada sem exceção e sem imprimir conteúdo.
4. `busctl` ausente (FileNotFoundError) → uma linha de aviso e o Jarvis segue sem o recurso.
5. Nome com quebra de linha, emoji ou 200 caracteres → aviso com nome limpo de até 40 caracteres.

---

### Task 1 (Tarefa 1): `extrair` — da linha do busctl ao nome do remetente

**Arquivos:** criar `notificacoes.py`; teste `tests/test_notificacoes.py`.

**Interfaces — produz:**
- `APP_GSCONNECT = "org.gnome.Shell.Extensions.GSConnect"`
- `extrair(linha: str, pacotes: tuple[str, ...], apps: tuple[str, ...]) -> str | None`

- [ ] **Passo 1: testes que falham** (`TestExtrair`), com um helper `linha(app_id, nid, titulo, corpo)`
  que monta o JSON acima:
  - `test_whatsapp_por_pacote`: id `"d|0|com.whatsapp|1|x"`, título "WhatsApp", corpo "João: oi" → `"João"`.
  - `test_whatsapp_por_titulo_sem_pacote_no_id`: id `"d|7"`, título "WhatsApp" → `"João"`.
  - `test_grupo_usa_nome_da_conversa`: corpo "Família: Ana: oi" → `"Família"`.
  - `test_outro_app_ignorado`: título "Gmail", id sem pacote → `None`.
  - `test_outro_app_id_ignorado`: app_id `"org.example.X"` → `None`.
  - `test_resumos_ignorados`: corpos `"5 mensagens novas"`, `"WhatsApp: 3 new messages"`
    (título == trecho antes de ": "), `"oi"` (sem ": ") → `None`.
  - `test_linha_invalida`: `""`, `"não é json"`, `'{"payload": 3}'`, JSON com `data` curto → `None`.
  - `test_nome_limpo`: corpo `"Jo\não 😀: x"` → `"Jo ão 😀"`; nome de 200 caracteres → 40.
  - `test_texto_nunca_volta`: para corpo `"João: SEGREDO"`, `"SEGREDO" not in repr(resultado)`.
- [ ] **Passo 2:** `JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest tests.test_notificacoes -v`
  → falha (módulo não existe).
- [ ] **Passo 3: implementar `extrair`.** `json.loads` em `try` (qualquer erro → `None`); validar
  `member`, `payload.data` lista de 3 com dict; aceitar se algum `f"|{p}|"` estiver no id **ou**
  título em `apps`; remetente = `corpo.split(": ", 1)[0]` só se houver `": "`; descartar se igual
  ao título ou casar `^\d+\s+(mensage|message)`; limpar controles (`\s+` → " "), `strip`, cortar 40.
- [ ] **Passo 4:** mesmo comando → OK.
- [ ] **Passo 5:** mostrar diff ao usuário (ele commita).

### Task 2 (Tarefa 2): `Agrupador` — juntar e limitar

**Arquivos:** `notificacoes.py`, `tests/test_notificacoes.py`.

**Interfaces — produz:**
- `class Agrupador(juntar_s: float = 20, max_por_minuto: int = 3)`
  - `adicionar(nome: str, agora: float) -> None`
  - `prontos(agora: float) -> list[str]` (frases a falar; esvazia o que entregou)
  - `descartados: int` (conversas cortadas pelo limite por minuto, para o log)
- `frase(nome: str, n: int) -> str`: `n == 1` → `"Mensagem de {nome} no WhatsApp."`;
  senão `"{n} mensagens de {nome} no WhatsApp."`

- [ ] **Passo 1: testes** (`TestAgrupador`, relógio passado à mão):
  - `test_junta_mesma_conversa`: João em 0, 5, 10; `prontos(19)` → `[]`; `prontos(20)` →
    `["3 mensagens de João no WhatsApp."]` (janela conta da 1ª mensagem).
  - `test_conversas_separadas`: João em 0, Ana em 1 → em 21, as duas frases na ordem de chegada.
  - `test_limite_por_minuto`: 5 conversas diferentes em 0 → em 20 saem 3; as outras 2 são
    descartadas (contagem disponível em `descartados: int`), e em 81 uma nova sai normalmente.
  - `test_frase`: `frase("João", 1)` e `frase("João", 4)` com os textos exatos acima.
- [ ] **Passo 2:** rodar → falha.
- [ ] **Passo 3:** implementar (dict ordenado nome → [primeiro_t, n]; deque de instantes de envio
  para o limite de 60 s).
- [ ] **Passo 4:** rodar → OK. **Passo 5:** diff ao usuário.

### Task 3 (Tarefa 3): `Monitor` — processo do busctl e entrega

**Arquivos:** `notificacoes.py`, `tests/test_notificacoes.py`.

**Interfaces:**
- Consome: `extrair`, `Agrupador`, `frase`.
- Produz: `class Monitor(cfg: dict, entregar: Callable[[str, str], object], *,
  abrir=subprocess.Popen, relogio=time.monotonic, espera_reinicio=(1, 2, 5, 15, 60))`
  com `iniciar() -> None` e `parar() -> None`; `ARGV` no módulo.

- [ ] **Passo 1: testes** (`TestMonitor`, `abrir` falso devolvendo objeto com `stdout` =
  `io.StringIO` de linhas, `poll()`, `terminate()`, `wait()`; `relogio` controlado):
  - `test_argv_fixo`: `abrir` recebe exatamente `ARGV`, `stdin=DEVNULL`, `stderr=DEVNULL`, `text=True`.
  - `test_entrega_agrupada`: 2 linhas do João → `entregar` chamado uma vez com
    `("2 mensagens de João no WhatsApp.", "normal")` depois de `juntar_s` (use `juntar_s = 0`).
  - `test_reinicia_quando_busctl_cai`: 1º processo termina sem linhas → `abrir` chamado de novo
    (espera_reinicio `(0,)`).
  - `test_busctl_ausente`: `abrir` levanta `FileNotFoundError` → `iniciar()` não levanta, imprime
    uma linha com "busctl" e a thread termina.
  - `test_log_sem_nome`: com `contextlib.redirect_stdout`, a saída não contém "João" nem o texto.
  - `test_parar_encerra_processo`: `parar()` chama `terminate()` e a thread acaba em < 2 s.
- [ ] **Passo 2:** rodar → falha.
- [ ] **Passo 3:** implementar: thread leitora (linhas → `extrair` → `queue.Queue`) e thread de
  entrega (`get(timeout=1)`, `Agrupador.adicionar`, `prontos` → `entregar`); log só
  `"  🔔 aviso whatsapp"` e `"  ⚠ notificações: busctl caiu ({tipo}), reinicia em {s} s"`.
- [ ] **Passo 4:** rodar → OK. **Passo 5:** diff ao usuário.

### Task 4 (Tarefa 4): ligar no Jarvis, config e docs

**Arquivos:** `claps.py` (`modo_escuta`, ~linha 2412 e o `finally` ~2651), `config.toml`,
`README.md` (tabela de módulos), `.context/session.md`; teste em `tests/test_notificacoes.py`.

**Interfaces — consome:** `Monitor(cfg, avisos.receber)`.

- [ ] **Passo 1: teste** `test_config_padrao_desligada`: `tomllib` do `config.toml` →
  `[notificacoes] ativo == False` e os valores das restrições globais.
- [ ] **Passo 2:** adicionar `[notificacoes]` ao `config.toml` (comentários: instalar KDE Connect
  no celular e GSConnect no PC antes de ligar; só quem mandou; nada é enviado).
- [ ] **Passo 3:** em `modo_escuta`, depois do disparador de lembretes:
  `monitor_notif = Monitor(cfg, avisos.receber)` e `iniciar()` só se `avisos is not None` e
  `[notificacoes] ativo`; no `finally`, `parar()`.
- [ ] **Passo 4:** linha no README: `notificacoes.py` | avisos de mensagens do WhatsApp via
  notificações do celular (GSConnect), só quem mandou.
- [ ] **Passo 5:** suíte completa `JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest discover -s tests`
  → OK; `evals/eval_roteador.py` → 77/77; `df -h /` < 90%.
- [ ] **Passo 6:** diff completo ao usuário; atualizar `.context/session.md` (≤ 20 linhas) e claude-mem.
