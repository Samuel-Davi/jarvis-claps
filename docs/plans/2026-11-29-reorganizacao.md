# Reorganização do repositório (estrutura de portfólio) — plano autocontido

> Para um agente sem histórico. Leia antes: `CLAUDE.md` (regras), `docs/contexto.md` (arquitetura),
> `.context/session.md` (estado) e `git log -5`. Escrito em 2026-11-29 sobre `master` em `d2239e3`.
> Os números de linha abaixo valem para esse commit; confira com `grep -n` antes de editar.

## Objetivo
Deixar o repositório com cara de projeto profissional (empacotamento, CI, módulos coesos) **sem
quebrar o serviço `jarvis-claps` em uso diário** e sem perder dados locais. Cada fase é pequena,
independente e termina com a suíte de testes passando. Nada de `git add`/commit: ao fim de cada
fase, mostre o diff completo; o usuário commita.

## Regras que valem para todas as fases
- Não instalar nada na máquina local (nem `ruff`, nem `pip install -e .`) sem aprovação. Dependências
  novas só entram **no CI** (máquina do GitHub).
- Nunca usar o microfone real nem abrir o Chrome nos testes; usar `tests/microfone_falso.py`.
- Não rodar `claps.py` à mão com o serviço ativo. Para `--testar-*`: `systemctl --user stop
  jarvis-claps`, testar, `systemctl --user start jarvis-claps` (avise o usuário antes: ele usa o serviço).
- Tudo de rede continua só em `127.0.0.1` (`HOST`, `claps.py:48`; `mcp_voz.py`; `tela.py`). Nada
  pessoal no git: `perfil.md`, `vocabulario.txt`, `.env`, `agenda.toml`, `comandos.local.toml`,
  `memoria.jsonl`, `rag.db`, `lembretes.db`, `voices/`, `debug_audio/` seguem no `.gitignore` e **ficam
  na raiz** (são dados vivos do usuário; nenhuma fase move esses arquivos).
- Medir disco antes e depois (`df -h /`; hoje 78%); parar se passar de 90%.
- Validação padrão de toda fase (sem microfone):
  `.venv/bin/python -m unittest discover -s tests` (hoje 310 testes) e
  `.venv/bin/python evals/eval_roteador.py` (hoje 77/77) sem regressão.

## Decisão: nomes em português ficam
Módulos, funções, chaves do `config.toml` e mensagens continuam em português. Renomear tocaria
~9.000 linhas, todos os `mock.patch.object(claps, "...")` dos testes, as chaves do `config.toml`
(que o `--calibrar --salvar` reescreve, `claps.py:123`) e os documentos — custo alto e risco real de
quebrar o serviço, sem ganho funcional. Para o portfólio, basta o README (já bilíngue) explicar a
escolha. Código **novo** segue o mesmo padrão, por consistência.

## Riscos transversais (ler antes de qualquer fase)
1. **Serviço systemd.** `systemd/jarvis-claps.service` é um modelo: `WorkingDirectory=@REPO@`
   (linha 15) e `ExecStart=@REPO@/.venv/bin/python claps.py` (linha 19), instalado com `sed` trocando
   `@REPO@` pela pasta do clone (README, passo 7). A unidade instalada em `~/.config/systemd/user/`
   é uma cópia: **`claps.py` tem que continuar existindo na raiz e aceitar ser rodado sem argumentos**
   em todas as fases. O serviço roda do checkout principal (não de worktrees): mudanças só valem
   depois do merge em `master` + `systemctl --user restart jarvis-claps`.
2. **`jarvis-escuta`** (`systemd/jarvis-escuta:7-12`) lê `$WorkingDirectory/config.toml` para
   descarregar o modelo do Ollama. Logo, **`config.toml` fica na raiz**.
3. **Testes leem `config.toml` e exemplos pela raiz**: `PASTA = Path(__file__).resolve().parent.parent`
   + `PASTA / "config.toml"` em `tests/test_sessao.py:23`, `tests/test_despertar.py:27`,
   `tests/test_ferramentas.py:21`, `tests/test_evals.py:19`, `tests/test_gravacao.py:19`,
   `tests/test_interrupcao.py:27`; `agenda.exemplo.toml` em `tests/test_agenda.py:23`.
4. **Mocks por nome de módulo.** Os testes trocam colaboradores no namespace de `claps`
   (`mock.patch.object(claps, "Microfone", ...)` em `tests/test_sessao_fluxo.py:66`,
   `tests/test_despertar.py:128`, `tests/test_lembretes.py:536`, `tests/test_interrupcao.py:143`,
   `tests/test_lote1_bugs.py:214,291`; `claps._NUVEM`/`claps._requisitar` em
   `tests/test_llm_nuvem.py:177`; `claps.em_servico` em `tests/test_fechar.py:197`). O patch só tem
   efeito onde a função **que usa** o nome mora. Se `executar_sessao` sair de `claps.py` e o teste
   continuar trocando `claps.Microfone`, a sessão usaria o **microfone real** (`pw-record`,
   `claps.py:189-198`). Daí a trava da Fase 2 e o helper da Fase 3.
5. **`mcp_voz.py` é registrado no Claude Code pelo caminho**:
   `claude mcp add ... "$PWD/.venv/bin/python" -I "$PWD/mcp_voz.py"` (README.md:237). Com `-I`, o
   Python não põe a pasta do script no `sys.path`; por isso `mcp_voz.py:45-47` (e `claps.py:49-54`)
   inserem a própria pasta. `mcp_voz.py` importa `claps` tarde (`mcp_voz.py:290`) para usar
   `claps.Voz`. **`mcp_voz.py` fica na raiz** (ou vira um shim) e `claps.Voz` continua importável.
6. **Plano concorrente `docs/plans/2026-11-29-fase2.md`** (outro agente; ainda sem commit no checkout
   principal). Ele mexe em `claps.py`: Bloco A integra `pc.intencao` em `acao_local`
   (~`claps.py:1397`, ao lado de `midia.intencao` ~`claps.py:1480`) e usa a confirmação de
   `claps.py:1239`; Bloco B1 mascara fatos no log em `claps.py`; Bloco C cria um consumidor de
   permissões em `claps.py` (sessão + janela curta sob `mcp_voz.TRAVA_FALA`) e uma rota em
   `mcp_voz.py`. Também cria `pc.py`, `permissoes.py` e `hooks/`. Ver "Ordem recomendada".
7. **Branch pausada `feat/bloco5-tempo`** (`7f531c8`). Qualquer quebra de `claps.py` deixa o merge dela
   doloroso. Decida com o usuário se ela entra antes da Fase 3.

## Ordem recomendada (em relação à Fase 2)
| # | Fase | Quando | Conflito com a Fase 2 |
|---|---|---|---|
| R1 | `pyproject.toml` | já, antes ou em paralelo ao Bloco A | nenhum (arquivo novo) |
| R2 | CI + trava do microfone | já, logo após R1 | mínimo (uma guarda em `Microfone.abrir`); passa a proteger os Blocos A–C |
| — | **Fase 2 inteira (A → B → C)** e decisão sobre `feat/bloco5-tempo` | depois de R2 | — |
| R3 | quebrar `claps.py` | só com a Fase 2 commitada | alto se feito antes (A, B1 e C editam `claps.py`) |
| R4 | pacote `src/jarvis_claps/` (opcional) | por último, depois de R3 estável alguns dias em uso | alto |

Se o usuário quiser R3 antes da Fase 2, faça só R3a–R3c (folhas: áudio, palmas, voz, cliente LLM),
que a Fase 2 não toca, e atualize as linhas citadas em `docs/plans/2026-11-29-fase2.md`.

---

## Fase R1 — `pyproject.toml`
**Objetivo:** metadados e dependências num lugar padrão, sem mudar como o serviço roda.

**Arquivos:** novo `pyproject.toml`; `README.md` (uma linha em "Instalação"); `requirements*.txt`
ficam como estão (o README e o `.venv` atual usam eles).

**Conteúdo proposto:**
```toml
[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "jarvis-claps"
version = "0.1.0"
description = "Ativador por palmas e voz para um assistente local (OpenJarvis/Ollama), em Linux/PipeWire."
readme = "README.md"
license = "GPL-3.0-or-later"          # mesma do LICENSE; piper-tts é GPL (README.md:244)
requires-python = ">=3.13"            # .venv atual: Python 3.13.17; o código usa tomllib
dependencies = [                       # = requirements.txt
  "numpy==2.5.4",
  "piper-tts==1.8.0",
]

[project.optional-dependencies]
stt = [                                # = requirements-stt.txt
  "faster-whisper==1.2.1",
  "ctranslate2==4.7.1",
  "av==18.1.0",
]
cuda = [                               # = requirements-stt-cuda.txt (CUDA 12 + cuDNN 9)
  "jarvis-claps[stt]",
  "nvidia-cublas-cu12==12.9.2.10",
  "nvidia-cudnn-cu12==9.27.0.42",
]

[project.scripts]
jarvis-claps = "claps:main"            # claps.py:2284
jarvis-voz-mcp = "mcp_voz:main"        # mcp_voz.py:448 (devolve int; o wrapper faz sys.exit)

[tool.setuptools]
py-modules = ["claps", "sessao", "acoes", "agenda", "ferramentas", "lembretes", "llm_nuvem",
              "mcp_voz", "memoria_fatos", "midia", "rag_fts", "routinely", "skills",
              "stt_local", "tela", "voz_fish"]

[tool.ruff]
target-version = "py313"
line-length = 110
extend-exclude = [".venv*", "graphify-out", "extensao-musica"]

[tool.ruff.lint]
select = ["E9", "F63", "F7", "F82"]   # começo estrito só em erros reais; ampliar depois
```
Observações:
- Pins `==` iguais aos `requirements*.txt` (reprodutibilidade; o `.venv` foi montado com eles). Ao
  mudar uma versão, mudar nos dois lugares (anotar isso no README).
- `comparar_stt.py` fica fora de `py-modules` (é script; ver R4). `tela.html` não vai no wheel nesta
  fase: o serviço roda da pasta, não de um wheel instalado. Anotar como limitação.
- `line-length = 110`: hoje há 114 linhas acima de 100 e a maior tem 143. Com as regras
  selecionadas acima, `E501` (tamanho de linha) não é checado; o valor só vale para `ruff format`,
  que **não** será aplicado nesta reorganização (diff gigante sem ganho).
- Os módulos `pc.py` e `permissoes.py` da Fase 2 entram em `py-modules` quando existirem.

**Riscos:** baixo. Um `pyproject.toml` na raiz não muda `python claps.py`. Ferramentas que leem o
pyproject (ruff, uv) passam a achar config — esperado.

**Validar:**
- `python3 -c "import tomllib; tomllib.load(open('pyproject.toml','rb'))"` (só leitura, sem instalar).
- Suíte e eval do roteador passam (nada muda neles).
- No CI (R2): `pip install .` e `pip install '.[stt]'` num ambiente limpo e `jarvis-claps --help`.
- **Não** rodar `pip install -e .` no `.venv` local sem aprovação.

**Aceite:** `pyproject.toml` válido, dependências idênticas aos `requirements*.txt`, README cita o
`pyproject.toml`, suíte 310/310 (ou o número atual) e roteador 77/77.

---

## Fase R2 — CI no GitHub Actions + trava do microfone
**Objetivo:** cada push/PR roda a suíte sem microfone, sem GPU e sem baixar modelos, mais `ruff`.

**Arquivos:** novo `.github/workflows/ci.yml`; `claps.py` (guarda em `Microfone.abrir`, ~4 linhas);
`tests/test_microfone.py` (um teste da guarda); `README.md` (badge e comando de teste).
`.github/copilot-instructions.md` não muda.

**Passo R2.0 — descobrir o que falha num checkout limpo (só leitura):** rodar a suíte num clone sem
`voices/`, `.env`, `perfil.md`, `vocabulario.txt`, `rag.db` etc. Uma worktree nova do git serve
(ela só tem arquivos versionados):
`git worktree add /tmp/ci-teste HEAD && cd /tmp/ci-teste && <repo>/.venv/bin/python -m unittest discover -s tests`.
Remover a worktree no fim. O que já se sabe por leitura:
- `tests/test_interrupcao.py:191` pula sem `voices/` (`skipUnless`) — ok no CI.
- `tests/test_midia.py:812-814` pula sem `node` — o runner do GitHub tem `node`, então roda.
- `tests/test_stt_local.py:58` faz `mock.patch("faster_whisper.WhisperModel", ...)`: exige o pacote
  `faster-whisper` instalado (instalar `requirements-stt.txt` no CI), mas não baixa modelo.
- `numpy` é importado por `tests/microfone_falso.py:13`, `tests/test_interrupcao.py:17`,
  `tests/test_voz_fish.py:11`.
- `pw-record`/`pw-play`, `bluetoothctl`, `gdbus` não existem no runner; os testes atuais trocam
  `subprocess` (`tests/test_microfone.py:37`, `tests/test_interrupcao.py:210`). Qualquer teste que
  falhe por isso recebe `@unittest.skipUnless(shutil.which("..."), ...)` — nunca um mock novo que
  mude o comportamento testado.
- Resultado da sondagem feita ao escrever este plano: ver seção "Sondagem" no fim.

**Passo R2.1 — trava do microfone (defesa para R3/R4):** em `Microfone.abrir` (`claps.py:189`),
antes do `Popen`:
```python
if os.environ.get("JARVIS_SEM_MICROFONE") == "1":
    raise RuntimeError("microfone real bloqueado (JARVIS_SEM_MICROFONE=1)")
```
Variável **opcional**: o serviço systemd não a define, então nada muda em produção. O CI a define;
localmente, o comando de teste documentado passa a ser
`JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest discover -s tests`. Teste novo em
`tests/test_microfone.py`: com a variável, `Microfone(CFG).abrir()` levanta e `subprocess.Popen`
não é chamado. (`tests/microfone_falso.py` substitui a classe inteira, então não é afetado.)

**Passo R2.2 — workflow** `.github/workflows/ci.yml`:
```yaml
name: ci
on: [push, pull_request]
permissions:
  contents: read
jobs:
  testes:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    env:
      JARVIS_SEM_MICROFONE: "1"
      HF_HUB_OFFLINE: "1"          # garante que nada baixa modelo do Whisper
      PYTHONUNBUFFERED: "1"
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"
          cache: pip
      - run: pip install -r requirements.txt -r requirements-stt.txt   # sem CUDA
      - run: python -m unittest discover -s tests -v
      - run: python evals/eval_roteador.py      # determinístico, sem LLM (confirmar em R2.0)
      - run: pip install . && jarvis-claps --help   # valida o pyproject de R1
  lint:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.13" }
      - run: pip install ruff==<versão estável atual, fixa>
      - run: ruff check .
```
- Confirmar em R2.0 que `evals/eval_roteador.py` não chama Ollama/LLM (o docstring em
  `evals/eval_roteador.py:3` diz que mede "a camada determinística antes do LLM"); se chamar, tirar
  do CI. **Não** pôr `evals/rodar.py` no CI (usa Ollama, `evals/rodar.py:49`).
- `ruff check .` com as regras de R1 deve passar sem tocar código. Se acusar algo real (nome
  indefinido etc.), corrigir num diff à parte e mostrar ao usuário. Ampliar regras (`F401`, `I`, `B`)
  fica para depois, em PRs pequenos.
- `jarvis-claps --help` não deve abrir microfone: `main` (`claps.py:2284`) só faz argparse antes; se
  o `--help` carregar algo pesado, trocar por `python -c "import claps"`.

**Riscos:** baixo. A guarda só age com a variável definida. Testes que dependiam sem querer de
arquivo fora do git (perfil, vocabulário) aparecem em R2.0 — corrigir com `skipUnless` ou com
fixture em `tests/`, nunca versionando dado pessoal.

**Validar:** suíte local com e sem `JARVIS_SEM_MICROFONE=1`; R2.0 no checkout limpo; depois do push
(feito pelo usuário), o workflow verde no GitHub (`gh run list`, `gh run view`).

**Aceite:** CI verde em `master`; nenhum passo baixa modelo nem usa GPU; badge no README; teste da
trava passando.

---

## Fase R3 — quebrar `claps.py` (2.432 linhas)
**Pré-requisito:** Fase 2 commitada (ou decisão explícita do usuário de ir só até R3c antes).

**Princípio:** mover sem mudar comportamento. `claps.py` continua na raiz como fachada: reexporta os
nomes movidos (`from microfone import Microfone, ...`) para que `claps.Voz` (`mcp_voz.py:291`),
`claps.carregar_config`, `claps.main` e os testes continuem funcionando, e mantém
`if __name__ == "__main__": main()` (`claps.py:2431`) para o `ExecStart`.

Nomes de módulo escolhidos para **não colidir** com variáveis muito usadas (`voz`, `audio`, `mic`
são parâmetros em todo o código) nem com o `sessao.py` existente (helpers de sessão).

### Divisão concreta
| Módulo novo | O que vai (linha em `claps.py` no `d2239e3`) |
|---|---|
| `configuracao.py` | `HOST` 48, `PASTA` 49, `CONFIG_PADRAO` 50, `_HTTP` 74, `carregar_config` 83, `salvar_valores` 123 |
| `microfone.py` (áudio/microfone + gravação) | `fone_conectado` 138, `Microfone` 161, `EscutaContinua` 233, `medir` 354, `MedianaMovel` 360, `suavizar` 374, `tocar_bipe` 379, `posicionar_apos_bipe` 807, `PALMAS` 829, `CapturaFala` 832, `gravar_fala` 945, `salvar_wav_debug` 1012, `_resumo_gravacao` 1022 |
| `palmas.py` (palmas, interrupção, calibração) | `DetectorPalmas` 720, `Interruptor` 764, `_maiores_picos` 2207, `modo_calibrar` 2218 |
| `sintese.py` (voz: Piper + reserva) | regex `_RE_*`/`_INVISIVEIS` 406-413, `limpar_para_fala` 416, `_encerrar` 438, `QUADRO_NIVEL_S`/`LATENCIA_PLAY_S` 448-449, `niveis_por_quadro` 452, `_AgendaNiveis` 462, `Voz` 518, `VozComReserva` 664, `com_fish` 695, `carregar_voz` 703 |
| `cliente_llm.py` (STT/LLM/HTTP local) | `_url` 1039, `_requisitar` 1043, globais `_TRANSCRITOR`/`_ROUTINELY`/`_NUVEM`/`_ULTIMO_LLM` 1056-1059, `transcrever` 1062, `transcrever_servidor` 1069, `conversar` 1091, `testar_servidor` 1138, `carregar_stt` 1858, `_stt_em_cpu` 1956 |
| `sessao_voz.py` (sessão e roteamento do turno) | `NAO_ENTENDI` 76, `responder` 1154, `executar_sessao` 1176-1856 (com as funções internas `resolver_cancelar_lembretes` 1223, `resolver_fechar` 1234, `_prompt_atual` 1258, `dizer` 1296, `pensar` 1324, `resumo_do_dia` 1355, `acao_memoria` 1377, `abrir_comando` 1385, `acao_local` 1397-1566, `fala_privada` 1567, `processar_texto` 1584, laço 1764-1856), `mostrar_turno` 1883 |
| `escuta.py` (despertar: palmas/voz → sessão) | `modo_escuta` 1962-2206 (com `liberar_avisos` 2014) |
| `claps.py` (CLI + fachada) | imports/reexportações, `verificar_perfil` 1903, `iniciar_tela` 1938, `_sigterm` 2280, `main` 2284-2430, `__main__` 2431 |

Dependências entre os novos módulos (sem ciclos): `configuracao` ← `microfone`, `sintese`,
`cliente_llm` ← `palmas` ← `sessao_voz` ← `escuta` ← `claps`. Cada módulo novo começa com o mesmo
bloco de `sys.path` de `claps.py:52-54` (funciona com `python -I`), até a Fase R4.

### Passos (cada um termina com a suíte verde e vira um commit do usuário)
- **R3.0 — helper de patch nos testes.** Em `tests/microfone_falso.py`, criar
  `trocar(nome, valor)`: context manager que faz `mock.patch.object` em **todo** módulo do projeto
  já importado que tenha o atributo `nome` (`claps`, `sessao_voz`, `escuta`, `microfone`, ...).
  Migrar os testes de `mock.patch.object(claps, "X", ...)` para `trocar("X", ...)`, um arquivo por
  vez (lista no Risco 4 + `tests/test_agenda.py:156`, `tests/test_agenda_periodo.py:106,134`,
  `tests/test_rag_fts.py:250`, `tests/test_llm_nuvem.py:177`). Ainda sem mover código: só prova
  que o helper equivale ao patch atual. Também resolve a Fase R4.
- **R3a — `configuracao.py`, `microfone.py`, `palmas.py`.** Mover; `claps.py` reexporta. Patches em
  módulos globais (`claps.subprocess.run`, `claps.time.sleep`) continuam valendo porque trocam o
  atributo do módulo `subprocess`/`time`, que é o mesmo objeto em todo lugar.
- **R3b — `sintese.py`.** Mover; `claps.Voz` reexportado (para `mcp_voz.py:291`). Validar também
  `tests/test_mcp_voz.py:207` (fallback Piper) e `tests/test_voz_fish.py`.
- **R3c — `cliente_llm.py`.** Cuidado com as globais: `main` faz `global _ROUTINELY, _NUVEM`
  (`claps.py:2285`) e `carregar_stt` faz `global _TRANSCRITOR` (`claps.py:1860`). Depois de mover,
  `main` passa a atribuir `cliente_llm._NUVEM = ...` etc., e quem lê (`conversar`, `resumo_do_dia`,
  `acao_local`) lê `cliente_llm._NUVEM` **pelo módulo**, não por `from ... import` (que copiaria o
  `None`). Testes que trocam `_NUVEM`, `_ROUTINELY`, `_ULTIMO_LLM`, `_requisitar` passam por
  `trocar(...)`.
- **R3d — `sessao_voz.py` e `escuta.py`.** Mover `executar_sessao`, `responder`, `mostrar_turno` e
  `modo_escuta` **como estão** (as funções internas e as células `[valor]` ficam iguais). Este é o
  passo de maior risco do plano: é aqui que um patch esquecido usaria o microfone real — a trava de
  R2.1 vira falha visível. Rodar a suíte **sempre** com `JARVIS_SEM_MICROFONE=1`.
- **R3e (opcional) — desmontar `executar_sessao`.** Transformar o fechamento em uma classe
  `SessaoVoz` (estado da sessão como atributos em vez de listas de um elemento, ex.:
  `ultima_fala = [""]` 1195, `fechar_pendente` 1216; métodos `dizer`, `pensar`, `acao_local`,
  `processar_texto`, `rodar`) e tirar `acao_local` (170 linhas) para um despachante com uma função
  por domínio (agenda, lembretes, mídia, fechar, memória, comandos, pc). Um commit por extração;
  `executar_sessao(...)` continua existindo como função de entrada com a mesma assinatura
  (`claps.py:1176-1180`), chamando a classe. Só fazer se o usuário quiser; o ganho é legibilidade.

### Riscos
- Mock esquecido → microfone real (mitigado por R2.1 + R3.0).
- Globais de cliente copiadas com `from x import _NUVEM` → nuvem/Routinely "somem" em produção sem
  falhar nos testes. Mitigação: teste novo que chama `main`-like setup e confere
  `cliente_llm._NUVEM is not None` com `[llm_nuvem] ativo` mockado; e revisão com `grep -n "_NUVEM\|_ROUTINELY\|_TRANSCRITOR"`.
- Ordem de carga de STT/LLM (o LLM tem que carregar antes do Whisper para ficar 100% na GPU —
  `systemd/jarvis-escuta:4-5`, `claps.py:1866`): não mudar a ordem das chamadas em `main`.
- `evals/eval_roteador.py` e `evals/eval_ferramentas.py` importam módulos pela raiz
  (`evals/eval_roteador.py:26-28`): se importarem algo de `claps`, conferir que a reexportação cobre.
- Merge com `feat/bloco5-tempo`: resolver antes de R3d.

### Validar (a cada passo)
- `JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest discover -s tests` + `evals/eval_roteador.py`.
- `python -I -c "import claps; claps.Voz; claps.main"` e `python -I mcp_voz.py --help` (o `-I` do
  registro MCP).
- Com o serviço parado (avisar o usuário): `.venv/bin/python claps.py --testar-servidor`,
  `--testar-voz "teste"`, `--testar-stt <wav existente em debug_audio/>`; religar o serviço.
- Depois do merge em `master` (usuário): `systemctl --user restart jarvis-claps`,
  `journalctl --user -u jarvis-claps -n 50` sem traceback, e um teste real por palmas/voz **feito
  pelo usuário** (o agente não usa o microfone).
- `wc -l claps.py` caiu para algumas centenas; nenhum módulo novo passa de ~800 linhas (exceto
  `sessao_voz.py` até R3e).

**Aceite:** suíte e roteador verdes; `claps.py` só com CLI + fachada; serviço reiniciado sem erro e
confirmado pelo usuário; `docs/contexto.md` (tabela de módulos, linhas 44-51) e README (tabela,
linhas 38-49) atualizados.

---

## Fase R4 (opcional, por último) — pacote `src/jarvis_claps/`
**Só depois** de R3 estável em uso diário por alguns dias. Ganho: layout padrão de mercado. Custo:
mexe em caminhos, imports e no registro MCP. Se o usuário não fizer questão, parar em R3.

### Layout proposto
```
src/jarvis_claps/
  __init__.py
  caminhos.py          # RAIZ dos dados (ver abaixo)
  cli.py               # main, verificar_perfil, iniciar_tela (ex-claps.py)
  configuracao.py
  audio/   microfone.py, palmas.py, sintese.py, voz_fish.py, stt_local.py
  sessao/  sessao_voz.py, escuta.py, regras.py (ex-sessao.py), skills.py
  llm/     cliente_llm.py, llm_nuvem.py, ferramentas.py, memoria_fatos.py, rag_fts.py
  acoes/   acoes.py, midia.py, lembretes.py, agenda.py, pc.py (Fase 2)
  integracoes/  mcp_voz.py, routinely.py, tela.py, tela.html, permissoes.py (Fase 2)
config/
  agenda.exemplo.toml, comandos.local.exemplo.toml, perfil.exemplo.md, vocabulario.exemplo.txt
scripts/
  comparar_stt.py
claps.py      # shim: põe src/ no sys.path e chama jarvis_claps.cli.main()
mcp_voz.py    # shim: idem para jarvis_claps.integracoes.mcp_voz.main()
config.toml   # FICA na raiz (jarvis-escuta, testes, --calibrar --salvar)
hooks/        # Fase 2: ficam na raiz (registrados por caminho em settings.json)
```
Decisão sobre `config/`: **`config.toml` não sai da raiz** (Riscos 2 e 3; `--calibrar --salvar`
reescreve o arquivo; `CONFIG_PADRAO`, `claps.py:50`; `mcp_voz.py:450`). Só os `*.exemplo.*` vão para
`config/`, com o README e `tests/test_agenda.py:23` atualizados.

### Pontos de atenção
- **`PASTA` muda de sentido.** Hoje `PASTA = Path(__file__).resolve().parent` (`claps.py:49`) é ao
  mesmo tempo pasta do código e dos dados (`voices/` 542, `debug_audio/` 1014, `memoria_fatos`,
  `lembretes.db`, `rag.db`, `.env`, `agenda.toml` 1265...). No pacote, criar
  `caminhos.RAIZ = Path(os.environ.get("JARVIS_CLAPS_RAIZ") or Path(__file__).resolve().parents[2])`
  e trocar todo `PASTA` de **dados** por `RAIZ`. `tela.html` é código: resolver relativo a
  `tela.py`. Testar que nenhum arquivo de dado novo é criado fora da raiz.
- **Imports** viram absolutos do pacote (`from jarvis_claps.acoes import midia`). Os `sys.path.insert`
  de cada módulo saem; ficam só nos shims da raiz e nos testes/evals (que passam a inserir `src/`).
- **Shims** mantêm `ExecStart` (`systemd/jarvis-claps.service:19`) e o registro MCP (README.md:237)
  sem mudança, inclusive com `python -I`. Não exigir `pip install -e .` para o serviço funcionar.
- **Testes**: com R3.0, só trocar a lista de módulos varrida por `trocar(...)` e o `sys.path`;
  `import claps` nos testes vira `from jarvis_claps import cli as claps` onde fizer sentido.
- `scripts/comparar_stt.py`: `PASTA` (`comparar_stt.py:31`) passa a apontar para a raiz
  (`parents[1]`) para achar `debug_audio/` (`comparar_stt.py:73`); `docs/contexto.md:219` atualizado.
- `pyproject.toml`: trocar `py-modules` por `[tool.setuptools.packages.find] where = ["src"]` e
  `package-data` para `tela.html`; scripts `jarvis_claps.cli:main` e
  `jarvis_claps.integracoes.mcp_voz:main`.
- `git mv` (preserva histórico) — quem executa o `git mv` é o usuário, ou o agente propõe a lista de
  comandos; o agente não faz `git add`.

### Passos
R4.0 `caminhos.py` + troca `PASTA`→`RAIZ` ainda no layout plano (suíte verde). R4.1 mover exemplos
para `config/` e `comparar_stt.py` para `scripts/`. R4.2 criar `src/jarvis_claps/` e mover um
subpacote por vez (`audio`, depois `llm`, `acoes`, `integracoes`, `sessao`, por fim `cli` + shims),
suíte verde a cada um.

### Validar
Tudo de R3 + `python -I claps.py --help` e `python -I mcp_voz.py --help` a partir da raiz e de outra
pasta (`cd /tmp && <repo>/.venv/bin/python -I <repo>/claps.py --help`); `git status --ignored` mostra
os dados pessoais ainda ignorados e na raiz; `pip install .` no CI e `jarvis-claps --help`.
Depois do merge: reinício do serviço, `journalctl` limpo, teste real por voz feito pelo usuário,
`jarvis-voz` (MCP) falando no Claude Code.

**Aceite:** layout acima; serviço e MCP sem mudar unidade systemd nem registro; CI verde;
`docs/contexto.md`, README e `CLAUDE.md` (seção "Rodar e testar") com os caminhos novos.

---

## Fora do escopo
Traduzir nomes para inglês; `ruff format` em massa; mudar chaves do `config.toml`; tipagem estrita
(`mypy`); publicar no PyPI; mexer em `~/.openjarvis`, `evals/prompt.txt`, `evals/frases.jsonl`.

## Sondagem (checkout limpo, feita ao escrever o plano)
Rodado em 2026-11-29 numa worktree do git (só arquivos versionados: sem `voices/`, `.env`,
`perfil.md`, `vocabulario.txt`, `rag.db`, `lembretes.db`), com o `.venv` do checkout principal:
`python -m unittest discover -s tests` → **`Ran 310 tests ... OK (skipped=1)`** em ~2 min; o único
pulo é `tests/test_interrupcao.py:191` (sem `voices/`). Os avisos "CUDA out of memory" na saída são
simulados pelo `WhisperModel` falso de `tests/test_stt_local.py:50-79`, não GPU real.
`evals/eval_roteador.py` não tem `urllib`/Ollama (grep vazio), então cabe no CI. Disco: 78%
antes e depois. Diferenças que o runner do GitHub ainda pode mostrar (R2.0 confirma): sem
PipeWire/D-Bus de sessão, sem GPU (o `ctranslate2` de CPU basta, o STT é falso nos testes) e com
`node` presente (o teste de `tests/test_midia.py:812` roda lá).
