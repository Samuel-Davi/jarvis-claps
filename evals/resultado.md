| Modelo | Valor | Cartão | Parcelas | Estabelecimento | Data | Frase inteira | JSON inválido | Mediana (s) | p90 (s) | Custo (US$) |
|---|---|---|---|---|---|---|---|---|---|---|
| qwen3.5:4b | 75% | 100% | 100% | 100% | 85% | 65% | 0/60 | 1.45 | 1.51 | 0 (local) |

- qwen3.5:4b: 60 chamadas (3 repetições de 20 frases), 2026-10-28 13:00:04.
- Prompt único em `evals/prompt.txt`; data de referência 2026-10-28. Qwen: Ollama local, `think: false`, temperatura 0, GPU compartilhada com os demais serviços. Claude: `effort: low`, sem `temperature` (o Haiku 5.5 rejeita valor não padrão), latência inclui a rede.
- Custo do Claude = tokens reais × US$ 0.1/MTok (entrada) e US$ 0.5/MTok (saída), conforme https://platform.claude.com/docs/en/about-claude/pricing. O Qwen não inclui energia nem hardware.
- Com 60 chamadas por modelo, o p90 depende de poucas amostras; trate como indicativo.
