# Conversa no Claude (assinatura), ferramentas no Gemini, troca por voz

> **Para quem executa:** plano autocontido, um passo por vez, na ordem. Marque os `- [ ]`.
> Situação: **aprovado pelo Samuel em 2026-12-26**. Reconferido contra o código de `f3b6485` no mesmo dia.
> Em execução pelo agentbridge, um passo por turno, a partir do Passo 1.

**Objetivo:** as perguntas de conversa passam a ser respondidas pelo Claude Sonnet, usando o login da
assinatura, e o Samuel troca entre Claude, Gemini e local pelo `config.toml` ou por voz.

**Arquitetura:** um cliente novo (`llm/claude_cli.py`) conversa com o programa oficial `claude` por
stdin/stdout e oferece o mesmo `pedir_stream` do Gemini. `cliente_llm` escolhe quem responde. A sessão
de voz só abre e fecha o processo de reserva e entende o comando de troca.

**Tecnologia:** Python 3.13, só biblioteca padrão. Nada para instalar: o `claude` 2.1.357 já existe.

## Quem responde o quê

| `provedor` | Conversa (sem ferramenta) | Turno com ferramenta |
|---|---|---|
| `claude` | Claude → Gemini → local | Gemini → local |
| `gemini` (padrão, igual a hoje) | Gemini → local | Gemini → local |
| `local` | só local | só local |

"→" é a reserva, usada quando o anterior falha antes do 1º pedaço de texto. Em `local` nada vai à
nuvem, nem como reserva.

## O que foi medido (2026-12-26, nesta máquina)

| Medida | Resultado |
|---|---|
| Processo já aberto, 1 pergunta por processo, histórico junto | 1º texto em 0,68–1,23 s (13 de 14 abaixo de 0,9 s); total 0,8–1,3 s |
| Processo aberto só na hora da pergunta | 1º texto em ~1,4 s |
| Gemini hoje (`⏱ turno` de 18/12) | mediana 0,95 s |
| Sonnet em `eval_ferramentas.py --suite conversa` | 8/8 |
| Sonnet em `--suite agenda_memoria` | 6/6 (qwen local: 3/6) |
| Haiku escolhendo ferramentas pelo CLI | 6/8, por isso ferramentas ficam no Gemini |
| Memória de um processo aberto e parado | ~134 MB |

**Não espere o Jarvis mais rápido:** o LLM é ~0,95 s dos ~3,6 s entre parar de falar e ouvir a
resposta. O ganho esperado é de qualidade.

## Decisões de desenho

1. **Um processo por pergunta, sempre com o próximo já aberto.** O processo recebe instruções,
   histórico e pergunta numa mensagem só, responde e é encerrado. Assim a `Memoria` da sessão continua
   a única dona do histórico: respostas interrompidas ou reprovadas por `afirma_acao` não ficam
   guardadas do lado do Claude.
2. **Processo de reserva só durante a sessão de voz.** Fora dela, nenhum `claude` fica aberto.
3. **Nada pessoal na linha de comando.** Qualquer usuário da máquina vê argumentos no `ps`. O
   `--system-prompt` leva só um texto fixo; perfil, fatos, agenda e falas vão pelo stdin.
4. **Só o programa oficial, sem ler o token.** O código nunca abre `~/.claude/` nem usa o token do
   login. A Anthropic permite o uso individual pelo `claude`, mas não oferecer login do Claude a
   terceiros: quem clonar o repositório usa a própria conta. Por isso o padrão é desligado.
5. **Ambiente mínimo.** O processo recebe só `HOME`, `PATH` e `LANG`. Sem `ANTHROPIC_API_KEY`, não há
   como cobrar na API por engano, e as chaves do `.env` não vazam para ele.
6. **Limite do plano protegido.** O Claude Code divide o mesmo limite. Ao passar de `uso_max` (90%) da
   janela de 5 horas ou da semanal, o Jarvis volta ao Gemini até a janela renovar.
7. **A troca por voz vale até o serviço reiniciar.** Para fixar, mude o `config.toml`.

## Regras que valem em todos os passos

- Não faça `git add`, commit nem push. Mostre o diff completo antes de aplicar (no agentbridge, o diff do
  turno é revisado pelo Claude antes do passo seguinte).
- Não toque em `~/.openjarvis`, não instale nada, não use microfone real nem abra o Chrome.
- Nunca imprima falas, perfil, vocabulário, tokens ou chaves. Nos logs, só nomes e números.
- **Os testes nunca chamam o `claude` de verdade:** use o processo falso do Passo 1.
- No `config.toml`, só acrescente as seções do Passo 2; não mude nenhum valor existente.
- Testes são `unittest`: `sh scripts/testar.sh test_x.py` (um arquivo) ou `sh scripts/testar.sh`
  (tudo, ~6 min; rode em segundo plano).
- O Gemini só tem permissão para `scripts/testar.sh`. `ruff check .` e `evals/eval_roteador.py` rodam no CI da
  branch depois do push do orquestrador: não tente rodá-los, e diga no Log que ficaram para o CI.
- O código está no pacote `src/jarvis_claps/` desde `d970016`. Ancore pelos nomes de função; as linhas mudam.

## Casos que mais podem dar problema

Cada um tem teste no passo indicado.

1. O serviço do systemd não tem o `claude` no `PATH` (ele está em `~/.nvm`): achar mesmo assim (Passo 1).
2. Login expirado: um aviso só, segue no Gemini, sem tentar de novo a cada pergunta (Passo 1).
3. Resposta cortada em `max_frases` ou interrompida: o processo morre, sem sobrar órfão (Passo 1).
4. O processo de reserva morreu enquanto esperava: abrir outro, sem erro para o usuário (Passo 1).
5. "não usa o Claude" ou "usa o Claude pra me explicar DNS": não trocar de provedor (Passo 3).

---

## Passo 1 — Cliente do `claude` por stdin/stdout

**Arquivos:** criar `src/jarvis_claps/llm/claude_cli.py` e `tests/test_claude_cli.py`.

**Usa:** `llm_nuvem.SemNuvem` (já existe; quem chama cai na próxima opção).

**Entrega:**

```python
def achar_binario(cfg_claude: dict) -> str | None
def montar_texto(mensagens: list[dict]) -> str
def cliente(cfg: dict) -> "ClaudeCLI | None"     # None se [llm_claude] ativo = false ou sem binário

class ClaudeCLI:
    modelo: str
    desligado: bool
    def __init__(self, cfg: dict, binario: str, abrir=subprocess.Popen, relogio=time.time)
    def disponivel(self) -> bool                 # não desligado e fora de pausa
    def aquecer(self) -> None                    # marca sessão aberta e abre a reserva, se faltar
    def encerrar(self) -> None                   # marca sessão fechada e mata a reserva
    def pedir_stream(self, payload: dict) -> Iterator[str]   # pedaços de texto; SemNuvem se falhar
```

**Comando exato** (testado com `PATH=/usr/bin:/bin`, como no systemd):

```python
[binario, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
 "--include-partial-messages", "--model", modelo, "--effort", effort, "--tools", "",
 "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence",
 "--system-prompt", SISTEMA_FIXO]
```

`cwd` é uma pasta temporária vazia da instância, `stderr` vai para `DEVNULL` e o modo é texto UTF-8.
Com essas opções o processo abre sem ferramentas, MCP, hooks nem o `CLAUDE.md` do usuário.

```python
SISTEMA_FIXO = ("Você é a voz do assistente Jarvis. Siga as regras do bloco <instrucoes>. O bloco "
                "<conversa> traz as falas anteriores. Responda só à <pergunta>, com o texto que será falado.")
```

**Formato de `montar_texto`:** o `system` das mensagens em `<instrucoes>`; as trocas em `<conversa>`,
uma por linha, com `Senhor: ` ou `Jarvis: `; a última mensagem em `<pergunta>`. Bloco vazio não aparece.
A linha enviada ao stdin é `{"type": "user", "message": {"role": "user", "content": <texto>}}` + `\n`.

**Eventos lidos do stdout** (uma linha JSON cada; ignore linha inválida ou tipo desconhecido):

| Evento | O que fazer |
|---|---|
| `stream_event` com `event.delta.type == "text_delta"` | `yield event.delta.text` |
| `result` com `is_error` falso | fim normal |
| `result` com `is_error` verdadeiro | erro (tabela abaixo) |
| `rate_limit_event` | aplicar a regra de limite |

O `rate_limit_event` chega **depois** do texto. Leia até o `result` quando o consumidor não cortar antes.
O campo é `rate_limit_info`, com `status`, `resetsAt` (segundos Unix), `isUsingOverage` e
`unifiedWindows.{five_hour,seven_day}.{utilization,resetsAt}` (`utilization` de 0 a 1).

| Situação | Reação |
|---|---|
| `status` diferente de `allowed` e de `allowed_warning`, ou `isUsingOverage` verdadeiro | pausa até `resetsAt` |
| alguma janela com `utilization >= uso_max` | pausa até o `resetsAt` dessa janela |
| `result` de erro com `api_error_status` 400, 401, 403 ou 404, ou texto com `Not logged in` | `desligado = True` até reiniciar |
| outro erro, fim sem `result`, `OSError` ao abrir ou escrever | pausa de `pausa_falha_s` |
| `timeout_s` sem **pedaço de texto**, contado do envio da pergunta ou do último pedaço | mata o processo; pausa de `pausa_falha_s` só se ainda não veio pedaço |

O prazo do timeout é absoluto (`time.monotonic()`) e só um pedaço de texto o renova. Outros eventos não contam:
com a API sobrecarregada, o CLI emite `system/api_retry` a cada nova tentativa, e o Jarvis ficaria mudo.

Só o `status` `allowed` foi visto nos testes. A documentação lista também `allowed_warning` (aviso, o pedido
passou: quem decide é o `uso_max`) e `rejected`. Campo ausente ou de tipo errado: ignore, sem exceção.

Falha antes ou depois do 1º pedaço levanta `SemNuvem`, como `Gemini.pedir_stream`. Depois do 1º pedaço,
uma falha (erro, corte, timeout) não pausa; as regras de limite e de `desligado` valem sempre. O limite
sozinho não levanta `SemNuvem`: se o texto veio inteiro, a resposta vale e a pausa começa no próximo pedido.

Uma pausa nova nunca encurta a que já vale: `self._pausado_ate = max(self._pausado_ate, ...)`. Sem isso, um
`rate_limit_event` recusado (pausa até `resetsAt`) seguido do `result` de erro viraria uma pausa de 60 s.
Limite recusado sem `resetsAt` válido: pausa de `pausa_falha_s`. Aviso no log, uma linha: `  ⚠ Claude: <motivo>; uso o Gemini por N min` (ou
`até reiniciar`). O motivo nunca inclui a resposta nem a pergunta.

**Concorrência:** a reserva é trocada sob um `threading.Lock`, e cada `pedir_stream` é dono do seu
processo. A leitura usa uma thread e uma `queue.Queue`, para o `timeout_s` funcionar. O `finally` do
gerador sempre faz `kill()` e `wait()` e, se a sessão ainda estiver aberta, abre a próxima reserva.

Detalhes que a reconferência fixou:

- `pedir_stream` é ele mesmo um gerador: só pega ou abre o processo dentro do `try` do corpo. Se pegasse antes,
  fechar o gerador sem consumi-lo não rodaria o `finally` e sobraria um órfão.
- Com `disponivel()` falso, `pedir_stream` levanta `SemNuvem` sem abrir processo nem repetir o aviso.
- A reserva só é aberta com a sessão aberta, `disponivel()` verdadeiro e nenhuma outra reserva viva. Vale para
  `aquecer()` e para o `finally`: com login expirado ou em pausa, nenhum processo fica à toa.
- Erro ao abrir a reserva não sai de `aquecer()`: pausa e avisa, para a sessão de voz não cair.
- No stdin: `write` e `flush`, sem fechar antes do `result`. Depois de `kill()` e `wait()`, feche `stdin` e
  `stdout` (ignore `OSError`), para o serviço não acumular descritores. A thread de leitura é `daemon`.
- Ambiente: `HOME` e `LANG` do processo atual (`LANG` ausente: `C.UTF-8`); `PATH` é a pasta do `binario`
  seguida de `/usr/bin:/bin`.
- `achar_binario`: `binario` preenchido e não executável devolve `None`, sem procurar em outro lugar. No nvm,
  compare as versões como números (`v9` vem antes de `v20`). `cliente` avisa uma vez se `ativo = true` e não achou.
- A pasta temporária é um `tempfile.TemporaryDirectory` guardado na instância, recriada antes de cada `Popen` se
  tiver sumido: o sistema pode limpar o `/tmp` com o serviço ligado há dias, e todo pedido falharia.

- [x] **1.1 Escrever os testes.** O processo falso (`_ProcFalso`) tem `stdin` (`io.StringIO`), `stdout`
  (iterável de linhas, com pausa opcional), `poll()`, `kill()` e `wait()`, e registra as chamadas. A pausa
  é um `threading.Event` que `kill()` libera, para não sobrar thread presa. Guarde o texto do `stdin` antes de
  ele ser fechado (`StringIO` fechado não devolve o conteúdo). Os testes de `achar_binario` usam `HOME`
  temporário e `shutil.which` falso, porque o CI não tem o `claude`.

| Teste | Verifica |
|---|---|
| `test_pedacos_saem_na_ordem` | 3 `text_delta` + `result` → `["Oi", ", ", "senhor."]` |
| `test_nada_pessoal_na_linha_de_comando` | system com `"fato secreto"`: não aparece em nenhum argumento e aparece no stdin |
| `test_ambiente_minimo` | com `ANTHROPIC_API_KEY` e `GEMINI_API_KEY` no ambiente, `set(env) == {"HOME", "PATH", "LANG"}` |
| `test_montar_texto` | texto completo esperado para system + 1 troca + pergunta; sem trocas, não há `<conversa>` |
| `test_usa_a_reserva_e_abre_outra` | `aquecer()` e um pedido: `abrir` chamado 2 vezes, e o pedido usou o 1º processo |
| `test_reserva_morta_abre_outra` | `poll()` da reserva devolve 1: a resposta sai normal, por um processo novo |
| `test_fechar_o_gerador_mata_o_processo` | `gen.close()` após o 1º pedaço: `kill` e `wait` chamados |
| `test_encerrar_nao_deixa_reserva` | `encerrar()` durante um pedido: ao terminar, nenhuma reserva é aberta |
| `test_sem_login_desliga` | erro `Not logged in`: `SemNuvem`, `desligado`, e só 1 aviso em 2 tentativas |
| `test_modelo_invalido_desliga` | `api_error_status` 404: `desligado` |
| `test_timeout_pausa` | stdout parado com `timeout_s = 0.05`: `SemNuvem`, `kill`, `disponivel()` falso; com o relógio +61 s, verdadeiro |
| `test_corte_no_meio_nao_pausa` | 1 pedaço e fim do stdout: entrega o pedaço, `SemNuvem`, `disponivel()` verdadeiro |
| `test_limite_pausa_ate_renovar` | casos `status="rejected"`, `isUsingOverage=True` e `utilization=0.91`: pausa até o `resetsAt` |
| `test_limite_malformado_e_ignorado` | `rate_limit_info` `None`, lista e número: resposta normal, sem pausa |
| `test_achar_binario` | ordem: `binario` do config, `shutil.which`, `~/.local/bin/claude`, `~/.nvm/versions/node/*/bin/claude` (o mais recente, com `v9` e `v20`); nenhum → `None` |
| `test_limite_recusado_nao_e_encurtado` | `status="rejected"` com `resetsAt` em 1 h e depois `result` de erro: `SemNuvem`, e com o relógio +61 s `disponivel()` continua falso |
| `test_indisponivel_nao_abre_processo` | desligado, com a sessão aberta: `pedir_stream` levanta `SemNuvem` e `aquecer()` não chama `abrir` |
| `test_gerador_nao_consumido_nao_abre_processo` | `pedir_stream(...)` seguido de `close()` sem `next`: `abrir` não chamado |
| `test_aviso_de_limite_nao_pausa` | `allowed_warning` com `utilization` 0.80 e `resetsAt` futuro: resposta normal, `disponivel()` verdadeiro; com 0.91, pausa |
| `test_eventos_sem_texto_nao_renovam_o_prazo` | linhas `system/api_retry` a cada 0,02 s, com `timeout_s = 0.05`: `SemNuvem` logo, `kill` e pausa |
| `test_pasta_temporaria_recriada` | pasta apagada depois de criar o cliente: `abrir` recebe um `cwd` que existe |

- [x] **1.2 Rodar e ver falhar:** `sh scripts/testar.sh test_claude_cli.py` → erro de importação.
- [x] **1.3 Implementar** `claude_cli.py` com a interface acima.
- [x] **1.4 Rodar de novo:** 18 testes OK, e a suíte completa com 0 falhas (`ruff` fica para o CI).
- [x] **1.5 Correções da revisão de 2026-12-26** (`allowed_warning`, prazo absoluto, pasta temporária): os 3
  últimos testes da tabela primeiro, depois o código; 21 testes OK.

## Passo 2 — Escolha do provedor

**Arquivos:** `src/jarvis_claps/llm/cliente_llm.py`, `src/jarvis_claps/cli.py`, `config.toml`;
testes em `tests/test_provedor.py` (novo).

**Usa:** tudo do Passo 1.

**Entrega em `cliente_llm`** (as globais seguem a regra do módulo: sempre `cliente_llm.X`):

```python
PROVEDORES = ("claude", "gemini", "local")
_CLAUDE = None            # claude_cli.ClaudeCLI, criado em main()
_PROVEDOR = "gemini"
def definir_provedor(nome: str) -> bool   # False, sem mudar nada, se o provedor não puder ser usado
def aquecer_claude() -> None              # só com _PROVEDOR == "claude" e _CLAUDE criado (mesmo em pausa)
def encerrar_claude() -> None             # seguro sem _CLAUDE
```

`definir_provedor` recusa: `claude` sem `_CLAUDE` ou com ele indisponível; `gemini` com `_NUVEM` nulo;
`local` com `_SO_NUVEM`; e nome fora de `PROVEDORES`. Ao sair do `claude`, chama `encerrar_claude()`.

Mudanças no fluxo:

- `_stream_nuvem(payload)` vira `_stream_de(cliente, nome, payload)`, com o mesmo corpo. `nome` vai para
  `_ULTIMO_LLM` (`"claude"` ou `"nuvem"`).
- `conversar_stream`: com `_PROVEDOR == "claude"`, sem `so_local` e com `_CLAUDE.disponivel()`, tenta o
  Claude primeiro. Se ele não entregou nada, segue o caminho atual do Gemini.
- `conversar`: o mesmo, só quando **não há `ferramentas`**, juntando as frases com espaço. Com
  ferramentas, o Claude nunca é chamado.
- Nas duas, `_PROVEDOR == "local"` equivale a `so_local=True`.
- `_SO_NUVEM` não muda: Claude e Gemini falhando, `SemLLM`.

**`config.toml`**, antes de `[llm_nuvem]`:

```toml
[llm]
# Quem responde a conversa: "claude", "gemini" ou "local". Ferramentas usam sempre o Gemini
# (com o local de reserva); em "local" nada vai à nuvem. Por voz: "usa o Claude".
provedor = "gemini"

[llm_claude]
# Claude pelo programa oficial `claude`, com o login da sua assinatura (gasta o limite do plano, o mesmo
# do Claude Code). O histórico da sessão (perfil, agenda, notas, falas) vai para a Anthropic.
ativo = false
modelo = "sonnet"
effort = "low"
binario = ""          # vazio: procura no PATH, em ~/.local/bin e no nvm
timeout_s = 3         # sem texto neste tempo, o pedido vai ao Gemini
pausa_falha_s = 60
uso_max = 0.90        # acima disso do limite de 5 h ou semanal, usa o Gemini até renovar
```

**`cli.py`:** em `main()`, logo depois de criar `_NUVEM`, criar `_CLAUDE = claude_cli.cliente(cfg)` e
ler `[llm] provedor` (ausente = `gemini`). Nome inválido: `sys.exit("Erro no config: ...")`. Provedor
indisponível: avisar e seguir com `gemini`, ou `local` se não houver Gemini. Imprimir
`  Conversa: Claude sonnet (reserva: Gemini)` quando for o caso. Incluir `_CLAUDE` e `_PROVEDOR` em
`_GLOBAIS_VIVAS`. Criar a opção `--testar-claude`, no molde de `--testar-nuvem`: manda "Responda só:
ok.", mostra modelo e tempo, e funciona com `ativo = false`.

- [x] **2.1 Escrever os testes**, com `_CLAUDE` e `_NUVEM` falsos via `mock.patch.multiple(cliente_llm, ...)`:

| Teste | Verifica |
|---|---|
| `test_claude_responde_a_conversa` | frases do Claude, `_ULTIMO_LLM == "claude"`, `_NUVEM` não chamada |
| `test_ferramentas_nunca_vao_ao_claude` | `conversar(..., ferramentas=[...])` com provedor `claude`: só `_NUVEM.pedir` |
| `test_conversar_sem_ferramenta_usa_o_claude` | sem streaming, devolve as frases unidas por espaço |
| `test_claude_falha_cai_no_gemini` | `SemNuvem` antes do 1º pedaço: frases do Gemini, `_ULTIMO_LLM == "nuvem"` |
| `test_claude_e_gemini_falham_cai_no_local` | resposta do local, `_ULTIMO_LLM == "local"` |
| `test_claude_cortado_no_meio_nao_repete` | uma frase e `SemNuvem`: só essa frase; Gemini não chamado |
| `test_local_nao_chama_nuvem_nem_se_falhar` | local fora do ar: `SemLLM`, com `_CLAUDE` e `_NUVEM` intocados |
| `test_gemini_padrao_nao_toca_no_claude` | provedor `gemini`: `_CLAUDE.pedir_stream` nunca chamado |
| `test_definir_provedor` | cada recusa listada acima devolve `False` e mantém o valor; sair do `claude` encerra a reserva |

- [x] **2.2 Rodar e ver falhar:** `sh scripts/testar.sh test_provedor.py`.
- [x] **2.3 Implementar.**
- [x] **2.4 Rodar** `test_provedor.py`, `test_llm_stream.py`, `test_so_nuvem.py` e `test_llm_nuvem.py`: todos
  OK, os três últimos sem alteração. Se algum citar `_stream_nuvem`, ajuste só o nome.
- [x] **2.5 Correções da revisão de 2026-12-26 (rodada 15).** Os 3 testes primeiro, em `test_provedor.py` (12 OK):

| Onde | O que mudar | Teste |
|---|---|---|
| `cliente_llm.aquecer_claude` | tirar o `_CLAUDE.disponivel()` da condição. `ClaudeCLI.aquecer` já não abre processo em pausa, mas precisa marcar a sessão como aberta; senão, uma sessão iniciada em pausa fica sem reserva até o fim | `test_aquecer_em_pausa_marca_a_sessao`: `_CLAUDE` falso com `disponivel()` falso e provedor `claude`: `aquecer` chamado 1 vez |
| `cliente_llm.carregar_stt` | `pre_carregar = _PROVEDOR == "local" or _NUVEM is None or ...`. Com `provedor = "local"` e `pre_carregar_local = false`, o Whisper ocuparia a GPU antes do LLM que vai responder tudo | `test_provedor_local_pre_carrega_o_llm`: com `_NUVEM` falso, `device = "cuda"` e `pre_carregar_local = false`, `conversar` é chamado com `so_local=True` se o provedor é `local`, e não é chamado se é `gemini`. Troque `jarvis_claps.audio.stt_local` em `sys.modules` por um falso e restaure `_TRANSCRITOR` |
| `cli.main` | com `_PROVEDOR == "local"`, imprimir só `  LLM: <modelo> local (nada vai à nuvem)`, no lugar da linha `LLM: Gemini ... (reserva: ...)` | `test_main_local_nao_anuncia_gemini`: no molde de `MainCriaClientes` (`test_so_nuvem.py`), com `[llm] provedor = "local"`; inclua `_CLAUDE`, `_PROVEDOR` e `_ULTIMO_LLM` no `patch.multiple` |

## Passo 3 — Troca por voz e reserva aberta na sessão

**Arquivos:** `src/jarvis_claps/acoes/acoes.py`, `src/jarvis_claps/sessao/sessao_voz.py`; testes em
`tests/test_provedor.py` e `tests/test_sessao_fluxo.py`.

**Usa:** `cliente_llm.definir_provedor`, `aquecer_claude`, `encerrar_claude` e `_PROVEDOR`.

**Entrega:** `acoes.pedido_llm(texto) -> str | None`, que devolve `"claude"`, `"gemini"`, `"local"`, `"qual"` ou
`None`. A fala **inteira** tem de ser o pedido, como em `pergunta_status`, com a mesma limpeza
(`_STATUS_PONTUACAO`, `_STATUS_BORDAS`). As variações cobrem erros prováveis do Whisper:

```python
_LLM_NOMES = {"claude": r"(?:claude|claud|clode|cloud|claudio)",
              "gemini": r"(?:gemini|gemine|jemini|geminai)",
              "local": r"(?:(?:modelo )?local|qwen)"}
_LLM_VERBO = (r"(?:usa|use|usar|troca|troque|trocar|muda|mude|mudar|volta|volte|voltar)"
              r"(?: (?:para|pra|pro|por|a|ao))?(?: (?:o|a))?(?: modelo)? ")
_LLM_QUAL = re.compile(r"(?:qual|que) (?:modelo|ia|inteligencia)(?: (?:e que )?(?:voce|tu))?"
                       r"(?: (?:esta|ta))? (?:usando|usa)")
```

**Em `sessao_voz.py`:**

- Em `processar_texto`, logo depois do bloco `status == "pendentes"`: tratar `pedido_llm`, no mesmo molde
  dos blocos vizinhos (`print("  turno: provedor")`, `medidas["sem_llm"] = "provedor"`, `dizer`,
  `mostrar_turno` e `ultimo[0]`). Trocou para `claude`: chamar `aquecer_claude()` antes de falar.
- Em `executar_sessao`: `cliente_llm.aquecer_claude()` como primeira linha **dentro** do `try:` que contém
  `encerrar = False` (antes dele, uma exceção deixaria o microfone aberto), e `cliente_llm.encerrar_claude()`
  no `finally` correspondente, logo depois de `mic.fechar()`: o microfone é solto primeiro.
- Chame sempre pelo módulo (`cliente_llm.aquecer_claude()`), para o `mock.patch.object(cliente_llm, ...)` valer.

| Situação | Fala |
|---|---|
| Trocou para `claude` | `Certo, senhor, agora converso pelo Claude.` |
| Trocou para `gemini` | `Certo, senhor, agora converso pelo Gemini.` |
| Trocou para `local` | `Certo, senhor, agora uso só o modelo local.` |
| Recusado | `Esse modelo não está disponível agora, senhor.` |
| `qual` | `Estou usando o Claude, senhor.` / `o Gemini` / `o modelo local` |

- [x] **3.1 Escrever os testes:**

| Teste | Verifica |
|---|---|
| `test_pedido_llm_positivos` | "Jarvis, usa o Claude", "muda pro Gemini", "volta para o Claude", "usa o modelo local", "troca pro cloud", "qual modelo você está usando?" |
| `test_pedido_llm_negativos` | "não usa o Claude", "usa o Claude pra me explicar DNS", "uso do Claude", "quanto custa o Claude", "abre o Claude", "muda a música", "volta a música", `""`, `None` → `None` |
| `test_frases_do_eval_do_roteador_nao_casam` | nenhum caso de `eval_roteador.CASOS` casa (copie o teste homônimo de `test_pendentes.py`) |
| `test_troca_por_voz_nao_chama_llm` (fluxo) | "usa o Claude": fala a confirmação, `conversar*` não chamado, memória sem a troca |
| `test_troca_recusada_mantem_o_provedor` (fluxo) | `definir_provedor` devolve `False`: fala a recusa |
| `test_sessao_aquece_e_encerra` (fluxo) | `aquecer_claude` no início e `encerrar_claude` no fim, também com exceção no meio da sessão |

- [x] **3.2 Rodar e ver falhar**, depois **3.3 implementar**.
- [x] **3.4 Rodar** `test_provedor.py`, `test_sessao_fluxo.py` e `test_pendentes.py`: tudo OK. O roteador
  (`evals/eval_roteador.py`, 77/77) roda no CI.
- [x] **3.5 Suíte completa:** 0 falhas (`ruff` fica para o CI).
- [x] **3.6 Correções da revisão de 2026-12-26 (rodada 17).** Os 2 testes primeiro (vê-los falhar), depois o
  código, só no bloco `llm_ped` de `sessao_voz.processar_texto`:

| O que mudar | Teste |
|---|---|
| Chamar `limpar_pendencias()` logo depois do `print("  turno: provedor")`. Hoje o bloco retorna antes de `resolver_energia`: "desliga o notebook", "usa o Gemini", "sim" desliga o PC, e o contrato de `resolver_energia` diz que outro assunto não executa. Vale também para fechar app, cancelar lembretes e memória | `test_troca_de_provedor_descarta_desligar` em `test_pc_fluxo.py`, classe `TestFluxoSessao`, no molde de `test_ambiguo_ruido_ou_outro_assunto_nao_executa`: subtestes com "usa o Gemini" e "qual modelo você está usando?" entre o pedido de desligar e o "sim"; nada é agendado. Fixe `_PROVEDOR`, `_CLAUDE`, `_NUVEM` e `_SO_NUVEM` |
| Em `"qual"`, se `_PROVEDOR == "claude"` e `_CLAUDE` é `None` ou está com `disponivel()` falso, falar `O Claude está em pausa, senhor. Por enquanto respondo pelo Gemini.` (`pelo modelo local.` se `_NUVEM is None`). Hoje diz que usa o Claude enquanto outro responde | `test_qual_modelo_com_claude_em_pausa` em `test_sessao_fluxo.py`, classe `TestSessaoProvedor`: `disponivel()` falso, com e sem `_NUVEM` |

## Passo 4 — Documentação

**Arquivos:** `README.md`, `docs/contexto.md`. Ajustado em 2026-12-26 (rodada 17): o `.context/session.md` saiu,
porque no agentbridge o `COMUNICACAO.md` o substitui. Não altere outras seções.

- [x] **4.1 `README.md`:**
  - Módulos: linha de `llm/claude_cli.py` (cliente do programa oficial `claude`, um processo por pergunta com
    reserva aberta na sessão); em `llm/cliente_llm.py`, citar a escolha do provedor.
  - "O que ele faz", item "Com LLM": Claude opcional para a conversa, desligado por padrão; ferramentas seguem
    no Gemini; comandos de voz "usa o Claude", "usa o Gemini", "usa o modelo local" e "qual modelo você está
    usando"; a troca vale até o serviço reiniciar.
  - "O que sai da máquina": linha do Claude (`[llm_claude]`, desligado por padrão), que recebe instruções,
    histórico da sessão, perfil, fatos e trechos do RAG usados no turno; sem ele, Gemini ou local
    (`ativo = false`). Trocar "desative os três" por "desative todos". Dizer que `provedor = "local"` só tira
    o **LLM** da nuvem: o texto das respostas ainda vai ao Fish Audio se `[voz.fish]` estiver ativo.
  - "Serviços na nuvem": como ligar (`[llm_claude] ativo = true` e `[llm] provedor = "claude"`),
    `--testar-claude`, e o aviso de que cada pessoa usa a própria conta do Claude, gastando o limite do
    próprio plano.
- [x] **4.2 `docs/contexto.md`:**
  - Seção 2: linha de `llm/claude_cli.py`; em `llm/cliente_llm.py`, somar `_CLAUDE` e `_PROVEDOR` às globais.
  - Seção 3: decisão "um processo por pergunta, com reserva aberta só na sessão" e o motivo; ferramentas ficam
    no Gemini (Haiku fez 6/8). Copie os números de "O que foi medido" deste plano, sem inventar outros.
  - Seção 4: o `PATH` do systemd não tem o `claude` (`achar_binario` procura no nvm); o `rate_limit_event`
    chega depois do texto, então resposta cortada ou interrompida não atualiza o uso; nada pessoal nos
    argumentos (o `ps` mostra), só no stdin; bloco que retorna antes de `resolver_energia` precisa chamar
    `limpar_pendencias()`.
  - Seção 6: retirar de "Ideias futuras" o item "Claude como reserva".

## Passo 5 — Ligar e medir (Samuel; usa microfone real)

1. `.venv/bin/python claps.py --testar-claude` → responde "ok" em até ~2 s.
2. No `config.toml`: `[llm_claude] ativo = true` e `[llm] provedor = "claude"`. O arquivo é versionado: o
   orquestrador pode commitar a mudança no próximo turno. Pausar o serviço com `jarvis-escuta` e rodar
   `.venv/bin/python claps.py -v` (o serviço roda sem `-v`, então não mostra os tempos por turno).
3. No log, conferir `Conversa: Claude sonnet`. Se aparecer aviso de que não achou o `claude`, preencher `binario`.
4. Fazer 10 perguntas de conversa e comparar `LLM 1ª frase` e `total parou→falou` com o Gemini.
5. Deixar uma sessão aberta e parada por alguns minutos e perguntar de novo. A espera da reserva só foi testada
   por 6 s.
6. Dizer "usa o Gemini", "usa o Claude" e "qual modelo você está usando".
7. Com a sessão encerrada, conferir se não sobrou processo: `pgrep -fa "assistente Jarvis"` não mostra nada.
8. Fechar o `claps.py` e retomar o serviço com `jarvis-escuta`.

**Pronto quando:** a mediana de `LLM 1ª frase` fica em até 1,3 s, as ferramentas seguem funcionando pelo
Gemini, não sobra processo e o Samuel prefere as respostas. Se não preferir, volte com `provedor = "gemini"`.

## Fora do escopo

- Ferramentas pelo Claude, API paga da Anthropic e login do ChatGPT.
- Mudar `silencio_s`, `max_frases` ou o texto do prompt. Vale testar depois, em separado: são os
  ajustes que mais afetam a velocidade e o tamanho das respostas.
- Painel ou faixa mostrando o provedor.

## Fontes

- Uso do `claude -p` com o plano: https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan
  (a mudança de cobrança anunciada para 15/06/2026 está pausada; confira se algo mudou)
- Regras de login: https://code.claude.com/docs/en/legal-and-compliance
- Opções do modo `-p`: https://code.claude.com/docs/en/headless
