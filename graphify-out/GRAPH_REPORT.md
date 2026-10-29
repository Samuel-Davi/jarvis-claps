# Graph Report - jarvis-claps  (2026-10-28)

## Corpus Check
- cluster-only mode — file stats not available

## Summary
- 217 nodes · 432 edges · 10 communities (7 shown, 3 thin omitted)
- Extraction: 95% EXTRACTED · 5% INFERRED · 0% AMBIGUOUS · INFERRED: 23 edges (avg confidence: 0.85)
- Token cost: 29,261 input · 142 output

## Graph Freshness
- Built from commit: `ebed24c6`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Main Config & Loading
- Mic Session & Clap Detection
- Claude vs Qwen Comparison
- Session Commands & Dates
- Screen UI & Chrome
- Speech Audio Levels
- Local STT Transcription
- STT Benchmark & CUDA
- Transcription Filter

## God Nodes (most connected - your core abstractions)
1. `executar_sessao()` - 27 edges
2. `Microfone` - 15 edges
3. `Tela` - 15 edges
4. `modo_escuta()` - 15 edges
5. `main()` - 14 edges
6. `gravar_fala()` - 11 edges
7. `posicionar_apos_bipe()` - 10 edges
8. `rodar()` - 9 edges
9. `normalizar()` - 9 edges
10. `carregar_comandos()` - 8 edges

## Surprising Connections (you probably didn't know these)
- `iniciar_tela()` --calls--> `Tela`  [EXTRACTED]
  claps.py → tela.py
- `carregar_stt()` --calls--> `TranscritorLocal`  [EXTRACTED]
  claps.py → stt_local.py
- `executar_sessao()` --calls--> `FiltroTranscricao`  [EXTRACTED]
  claps.py → sessao.py
- `executar_sessao()` --calls--> `achar_comando()`  [EXTRACTED]
  claps.py → sessao.py
- `conversar()` --calls--> `com_data()`  [EXTRACTED]
  claps.py → sessao.py

## Import Cycles
- None detected.

## Communities (10 total, 3 thin omitted)

### Community 0 - "Main Config & Loading"
Cohesion: 0.07
Nodes (23): carregar_config(), carregar_stt(), carregar_voz(), conversar(), iniciar_tela(), main(), _maiores_picos(), MedianaMovel (+15 more)

### Community 1 - "Mic Session & Clap Detection"
Cohesion: 0.10
Nodes (12): DetectorPalmas, executar_sessao(), dizer(), nivel_voz(), gravar_fala(), medir(), Microfone, coletar() (+4 more)

### Community 2 - "Claude vs Qwen Comparison"
Cohesion: 0.14
Nodes (17): _cabecalhos_claude(), carregar_frases(), chamar_claude(), chamar_qwen(), comparar(), estimar_claude(), extrair_json(), _inteiro() (+9 more)

### Community 3 - "Session Commands & Dates"
Cohesion: 0.12
Nodes (10): achar_comando(), agora_no_fuso(), carregar_comandos(), com_data(), Comando, eh_encerramento(), executar_comando(), prefixo_data() (+2 more)

### Community 4 - "Screen UI & Chrome"
Cohesion: 0.12
Nodes (3): Tela, do_GET(), _sse()

### Community 5 - "Speech Audio Levels"
Cohesion: 0.12
Nodes (4): _AgendaNiveis, _encerrar(), limpar_para_fala(), niveis_por_quadro()

### Community 7 - "STT Benchmark & CUDA"
Cohesion: 0.23
Nodes (4): duracao_wav(), main(), _pastas_libs_nvidia(), preparar_cuda()

## Knowledge Gaps
- **3 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Tela` connect `Screen UI & Chrome` to `Main Config & Loading`, `Local STT Transcription`?**
  _High betweenness centrality (0.177) - this node is a cross-community bridge._
- **Are the 5 inferred relationships involving `executar_sessao()` (e.g. with `.reiniciar()` and `.descartar()`) actually correct?**
  _`executar_sessao()` has 5 INFERRED edges - model-reasoned connections that need verification._
- **Should `Main Config & Loading` be split into smaller, more focused modules?**
  _Cohesion score 0.06956521739130435 - nodes in this community are weakly interconnected._
- **Why does `executar_sessao()` connect `Mic Session & Clap Detection` to `Main Config & Loading`, `Transcription Filter`, `Session Commands & Dates`?**
  _High betweenness centrality (0.090) - this node is a cross-community bridge._
- **Are the 5 inferred relationships involving `modo_escuta()` (e.g. with `.processar()` and `.reiniciar()`) actually correct?**
  _`modo_escuta()` has 5 INFERRED edges - model-reasoned connections that need verification._
- **Should `Mic Session & Clap Detection` be split into smaller, more focused modules?**
  _Cohesion score 0.09581646423751687 - nodes in this community are weakly interconnected._
- **Why does `_AgendaNiveis` connect `Speech Audio Levels` to `Main Config & Loading`?**
  _High betweenness centrality (0.058) - this node is a cross-community bridge._