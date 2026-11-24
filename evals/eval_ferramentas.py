"""Mede o LLM escolhendo ferramentas ([ferramentas]) em frases livres, pela API local.

Usa as definições reais (ferramentas.definicoes) e o system_prompt de [ferramentas], com o
prefixo de data como na sessão. NÃO executa nenhuma ferramenta: só compara a escolha.
Precisa da API do OpenJarvis no ar. Rodar da raiz do projeto:
    .venv/bin/python -I evals/eval_ferramentas.py
Referência (2026-11-23, qwen3.5:4b): 29/30, ~0,9 s por frase; a falha ("não abre o
chrome") é bloqueada pelo código (negação), não pelo modelo.
"""

import json
import sys
import time
import tomllib
import urllib.request
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))
import ferramentas  # noqa: E402

DATA = "[Agora é segunda-feira, 23 de novembro de 2026, 22:40, horário de Manaus] "
CASOS = [  # (frase, ferramenta esperada ou None, argumento-chave esperado ou None)
 ("dá pra abrir aquele editor de código?", "abrir_programa", "vscode"),
 ("quero ver meu github", "abrir_programa", "github"),
 ("bota a disney aí pra mim", "abrir_programa", "disney"),
 ("preciso da calculadora", "abrir_programa", "calculadora"),
 ("me abre um terminal rapidinho", "abrir_programa", "terminal"),
 ("abre o projeto do assistente", "abrir_programa", "projeto"),
 ("joga no google quanto custa uma rtx 5060", "pesquisar_na_internet", None),
 ("quem ganhou o jogo do flamengo ontem?", "pesquisar_na_internet", None),
 ("qual a cotação do dólar hoje?", "pesquisar_na_internet", None),
 ("como tá a bateria?", "estado_do_pc", "bateria"),
 ("quanto de ram eu tô usando?", "estado_do_pc", "memoria"),
 ("o pc tá pesado, como tá o processador?", "estado_do_pc", "processador"),
 ("tem espaço no disco ainda?", "estado_do_pc", "disco"),
 ("a placa de vídeo tá esquentando?", "estado_do_pc", "gpu"),
 ("tá muito alto esse som", "volume", "diminuir"),
 ("aumenta o volume", "volume", "aumentar"),
 ("silencia o computador", "volume", "mudo"),
 ("coloca o volume em trinta por cento", "volume", "definir"),
 ("me explica o que é DNS", None, None),
 ("conta uma piada", None, None),
 ("o que é o github?", None, None),
 ("como eu abro o terminal no linux?", None, None),
 ("não abre o chrome", None, None),
 ("qual a capital da França?", None, None),
 ("me dá uma dica pra estudar", None, None),
 ("o que você acha do VS Code?", None, None),
 ("obrigado pela ajuda", None, None),
 ("bateria de carro dura quanto tempo?", None, None),
 ("volume de um cubo de lado 3", None, None),
 ("qual a diferença entre RAM e disco?", None, None),
]


def main() -> None:
    cfg = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))
    tools = ferramentas.definicoes(cfg)
    system = cfg["ferramentas"]["system_prompt"]
    url = f"http://127.0.0.1:{cfg['servidor'].get('porta', 8000)}/v1/chat/completions"
    ok, tempos = 0, []
    for frase, esperada, arg in CASOS:
        corpo = {"model": cfg["servidor"]["modelo"], "max_tokens": 160, "stream": False,
                 "tools": tools, "messages": [{"role": "system", "content": system},
                                              {"role": "user", "content": DATA + frase}]}
        t0 = time.monotonic()
        req = urllib.request.Request(url, json.dumps(corpo).encode(),
                                     {"Content-Type": "application/json"})
        msg = json.load(urllib.request.urlopen(req, timeout=120))["choices"][0]["message"]
        tempos.append(time.monotonic() - t0)
        tc = msg.get("tool_calls") or []
        nome = tc[0]["function"]["name"] if tc else None
        args = json.loads(tc[0]["function"]["arguments"]) if tc else {}
        certo = nome == esperada and (arg is None or arg in args.values())
        ok += certo
        if not certo:
            print(f"  ✗ {frase!r}: esperado {esperada}/{arg}, veio {nome} {args}")
    print(f"acertos {ok}/{len(CASOS)}; média {sum(tempos) / len(tempos):.2f}s, "
          f"máx {max(tempos):.2f}s")


if __name__ == "__main__":
    main()
