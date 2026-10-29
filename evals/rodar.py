#!/usr/bin/env python3
"""Mede a extração de campos de um gasto (valor, cartão, parcelas, estabelecimento, data)
a partir de uma frase em português, com o mesmo prompt, em dois modelos.

  --modelo qwen    Ollama local (127.0.0.1:11434), qwen3.5:4b, think desligado, temperatura 0.
  --modelo claude  API da Anthropic (claude-haiku-5-5). Chave só em ANTHROPIC_API_KEY.
  --tabela         junta resultados/*.json e escreve resultado.md (sem chamar modelo nenhum).

Só biblioteca padrão. As frases são fictícias (frases.jsonl). Uso:
  python evals/rodar.py --modelo qwen
  python evals/rodar.py --modelo claude --estimar     # conta tokens (não gera texto) e mostra o custo
  python evals/rodar.py --modelo claude
  python evals/rodar.py --tabela
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import statistics
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

PASTA = Path(__file__).resolve().parent
CAMPOS = ("valor_centavos", "cartao", "parcelas", "estabelecimento", "data")

# Data de referência fixa: o gabarito de datas relativas depende dela, não do dia da execução.
HOJE = "2026-10-28"
DIA_SEMANA = "quarta-feira"

OLLAMA = "http://127.0.0.1:11434/api/chat"  # host fixo: o Qwen nunca sai da máquina
MODELO_OLLAMA = "qwen3.5:4b"

CLAUDE_URL = "https://api.anthropic.com/v1/messages"
MODELO_CLAUDE = "claude-haiku-5-5"
ANTHROPIC_VERSION = "2023-06-01"
MAX_TOKENS = 1024  # folga para o raciocínio do Haiku, que conta como saída
# US$ por 1M de tokens, Claude Haiku 5.5, prompts de até 100K tokens.
# Fonte: https://platform.claude.com/docs/en/about-claude/pricing (consultada em 2026-10-28).
PRECO_ENTRADA = 0.10
PRECO_SAIDA = 0.50

# Ollama sem proxy do ambiente (como no claps.py).
_SEM_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------------------
# Dados e prompt
# ---------------------------------------------------------------------------

def carregar_frases() -> list[dict]:
    with open(PASTA / "frases.jsonl", encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def prompt_sistema() -> str:
    txt = (PASTA / "prompt.txt").read_text(encoding="utf-8")
    return txt.replace("{HOJE}", HOJE).replace("{DIA_SEMANA}", DIA_SEMANA)


# ---------------------------------------------------------------------------
# Chamadas
# ---------------------------------------------------------------------------

def _post(opener, req: urllib.request.Request, timeout: float) -> dict:
    try:
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        # Só o início do corpo do erro; nunca cabeçalhos (a chave vai em x-api-key).
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise RuntimeError(f"Sem resposta: {e}") from None


def chamar_qwen(sistema: str, frase: str) -> dict:
    corpo = {
        "model": MODELO_OLLAMA, "stream": False, "think": False,
        "messages": [{"role": "system", "content": sistema}, {"role": "user", "content": frase}],
        "options": {"temperature": 0, "num_predict": 512},
    }
    req = urllib.request.Request(OLLAMA, data=json.dumps(corpo).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    r = _post(_SEM_PROXY, req, 180)
    dt = time.perf_counter() - t0
    return {"texto": r.get("message", {}).get("content", "") or "", "latencia_s": dt,
            "tokens_in": r.get("prompt_eval_count", 0), "tokens_out": r.get("eval_count", 0),
            "parada": r.get("done_reason", "")}


def _cabecalhos_claude() -> dict:
    chave = os.environ.get("ANTHROPIC_API_KEY", "")
    if not chave:
        sys.exit("Defina ANTHROPIC_API_KEY neste terminal (export ANTHROPIC_API_KEY=...). Não é lida de arquivo.")
    return {"x-api-key": chave, "anthropic-version": ANTHROPIC_VERSION, "content-type": "application/json"}


def chamar_claude(sistema: str, frase: str) -> dict:
    corpo = {
        "model": MODELO_CLAUDE, "max_tokens": MAX_TOKENS, "system": sistema,
        "messages": [{"role": "user", "content": frase}],
        "output_config": {"effort": "low"},  # sem temperature/top_p: o Haiku 5.5 rejeita valores não padrão
    }
    req = urllib.request.Request(CLAUDE_URL, data=json.dumps(corpo).encode(), method="POST",
                                 headers=_cabecalhos_claude())
    t0 = time.perf_counter()
    for tentativa in range(3):  # o SDK também tenta de novo em 429/5xx; aqui, até 3 vezes
        try:
            r = _post(urllib.request.build_opener(), req, 120)
            break
        except RuntimeError as e:
            if tentativa == 2 or not re.match(r"HTTP (429|5\d\d)", str(e)):
                raise
            time.sleep(2 ** tentativa)
    dt = time.perf_counter() - t0
    texto = "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text")
    u = r.get("usage", {})
    return {"texto": texto, "latencia_s": dt, "tokens_in": u.get("input_tokens", 0),
            "tokens_out": u.get("output_tokens", 0), "parada": r.get("stop_reason", "")}


def estimar_claude(sistema: str, frases: list[dict], reps: int) -> None:
    """count_tokens não gera texto nem cobra; dá a entrada exata. A saída é estimada."""
    total_in = 0
    for f in frases:
        corpo = {"model": MODELO_CLAUDE, "system": sistema,
                 "messages": [{"role": "user", "content": f["frase"]}]}
        req = urllib.request.Request(CLAUDE_URL + "/count_tokens", data=json.dumps(corpo).encode(),
                                     method="POST", headers=_cabecalhos_claude())
        total_in += _post(urllib.request.build_opener(), req, 30)["input_tokens"]
    n = len(frases) * reps
    entrada = total_in * reps
    saida_tipica, saida_teto = 300 * n, MAX_TOKENS * n
    custo = lambda tin, tout: tin / 1e6 * PRECO_ENTRADA + tout / 1e6 * PRECO_SAIDA
    print(f"Chamadas: {n} ({len(frases)} frases x {reps})")
    print(f"Entrada (contada pela API): {entrada} tokens")
    print(f"Saída estimada: ~{saida_tipica} tokens (típica), até {saida_teto} (teto de max_tokens)")
    print(f"Custo estimado: US$ {custo(entrada, saida_tipica):.4f} (típico), "
          f"até US$ {custo(entrada, saida_teto):.4f} no teto")
    print(f"Preço: US$ {PRECO_ENTRADA}/MTok entrada, US$ {PRECO_SAIDA}/MTok saída (Haiku 5.5, até 100K tokens)")


# ---------------------------------------------------------------------------
# Pontuação
# ---------------------------------------------------------------------------

def extrair_json(texto: str):
    """Primeiro objeto JSON do texto (tolera cerca de markdown e <think>); None se não houver."""
    texto = re.sub(r"<think>.*?</think>", "", texto, flags=re.S)
    i = texto.find("{")
    if i < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(texto[i:])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _norm(s) -> str:
    s = unicodedata.normalize("NFD", str(s).lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"^(?:(?:no|na|nos|nas|o|a|os|as|do|da)\s+)+", "", " ".join(s.split()))
    return s


def _inteiro(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def comparar(obj: dict | None, esperado: dict) -> dict[str, bool]:
    if obj is None:
        return {c: False for c in CAMPOS}
    ok = {}
    for c in CAMPOS:
        v, e = obj.get(c), esperado[c]
        if c in ("valor_centavos", "parcelas"):
            ok[c] = _inteiro(v) and v == e
        elif e is None:
            ok[c] = v is None
        elif c == "data":
            ok[c] = isinstance(v, str) and v.strip() == e
        else:
            ok[c] = isinstance(v, str) and _norm(v) == _norm(e)
    return ok


def percentil(valores: list[float], p: float) -> float:
    """Posto mais próximo (nearest-rank)."""
    s = sorted(valores)
    return s[max(0, math.ceil(p / 100 * len(s)) - 1)]


def resumir(registros: list[dict], modelo: str) -> dict:
    n = len(registros)
    por_campo = {c: sum(r["campos"][c] for r in registros) / n for c in CAMPOS}
    lat = [r["latencia_s"] for r in registros]
    tin, tout = sum(r["tokens_in"] for r in registros), sum(r["tokens_out"] for r in registros)
    custo = (tin / 1e6 * PRECO_ENTRADA + tout / 1e6 * PRECO_SAIDA) if modelo == "claude" else 0.0
    return {
        "chamadas": n, "acerto_campo": por_campo,
        "acerto_frase": sum(all(r["campos"].values()) for r in registros) / n,
        "json_invalido": sum(r["json_valido"] is False for r in registros),
        "latencia_mediana_s": statistics.median(lat), "latencia_p90_s": percentil(lat, 90),
        "tokens_in": tin, "tokens_out": tout, "custo_usd": custo,
    }


# ---------------------------------------------------------------------------
# Execução e tabela
# ---------------------------------------------------------------------------

def rodar(modelo: str, reps: int, limite: int | None) -> None:
    frases = carregar_frases()[:limite]
    sistema = prompt_sistema()
    chamar = chamar_qwen if modelo == "qwen" else chamar_claude
    if modelo == "qwen":
        print("Aquecendo o Qwen (chamada descartada)...")
        chamar(sistema, frases[0]["frase"])
    registros = []
    for rep in range(1, reps + 1):
        for f in frases:
            try:
                r = chamar(sistema, f["frase"])
            except RuntimeError as e:
                print(f"  frase {f['id']} rep {rep}: FALHOU — {e}")
                r = {"texto": "", "latencia_s": 0.0, "tokens_in": 0, "tokens_out": 0, "parada": "erro"}
            obj = extrair_json(r["texto"])
            r.update(id=f["id"], rep=rep, json_valido=obj is not None, resposta=obj,
                     campos=comparar(obj, f["esperado"]))
            registros.append(r)
            marca = "ok " if all(r["campos"].values()) else "ERR"
            print(f"  [{marca}] frase {f['id']:>2} rep {rep}  {r['latencia_s']:.2f}s")
    resumo = resumir(registros, modelo)
    destino = PASTA / "resultados" / f"{modelo}.json"
    destino.parent.mkdir(exist_ok=True)
    meta = {"modelo": MODELO_OLLAMA if modelo == "qwen" else MODELO_CLAUDE, "reps": reps,
            "hoje": HOJE, "think": False if modelo == "qwen" else None,
            "gerado_em": time.strftime("%Y-%m-%d %H:%M:%S")}
    destino.write_text(json.dumps({"meta": meta, "resumo": resumo, "registros": registros},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n{resumo['chamadas']} chamadas | frase inteira {resumo['acerto_frase']:.0%} | "
          f"JSON inválido {resumo['json_invalido']} | mediana {resumo['latencia_mediana_s']:.2f}s | "
          f"p90 {resumo['latencia_p90_s']:.2f}s | custo US$ {resumo['custo_usd']:.4f}")
    print(f"Salvo em {destino.relative_to(PASTA.parent)}")


def tabela() -> None:
    linhas = ["| Modelo | Valor | Cartão | Parcelas | Estabelecimento | Data | Frase inteira | JSON inválido "
              "| Mediana (s) | p90 (s) | Custo (US$) |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    notas = []
    for modelo in ("qwen", "claude"):
        arq = PASTA / "resultados" / f"{modelo}.json"
        if not arq.exists():
            continue
        d = json.loads(arq.read_text(encoding="utf-8"))
        r, m = d["resumo"], d["meta"]
        c = r["acerto_campo"]
        custo = "0 (local)" if modelo == "qwen" else f"{r['custo_usd']:.4f}"
        linhas.append(f"| {m['modelo']} | " + " | ".join(f"{c[k]:.0%}" for k in CAMPOS) +
                      f" | {r['acerto_frase']:.0%} | {r['json_invalido']}/{r['chamadas']} | "
                      f"{r['latencia_mediana_s']:.2f} | {r['latencia_p90_s']:.2f} | {custo} |")
        notas.append(f"{m['modelo']}: {r['chamadas']} chamadas ({m['reps']} repetições de 20 frases), "
                     f"{m['gerado_em']}.")
    texto = "\n".join(linhas) + "\n\n" + "\n".join(f"- {n}" for n in notas) + (
        f"\n- Prompt único em `evals/prompt.txt`; data de referência {HOJE}. Qwen: Ollama local, "
        f"`think: false`, temperatura 0, GPU compartilhada com os demais serviços. Claude: `effort: low`, "
        f"sem `temperature` (o Haiku 5.5 rejeita valor não padrão), latência inclui a rede.\n"
        f"- Custo do Claude = tokens reais × US$ {PRECO_ENTRADA}/MTok (entrada) e US$ {PRECO_SAIDA}/MTok (saída), "
        f"conforme https://platform.claude.com/docs/en/about-claude/pricing. O Qwen não inclui energia nem hardware.\n"
        f"- Com 60 chamadas por modelo, o p90 depende de poucas amostras; trate como indicativo.\n")
    (PASTA / "resultado.md").write_text(texto, encoding="utf-8")
    print(texto)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--modelo", choices=("qwen", "claude"))
    ap.add_argument("--reps", type=int, default=3, help="repetições por frase (padrão 3)")
    ap.add_argument("--limite", type=int, help="usa só as N primeiras frases (teste rápido)")
    ap.add_argument("--estimar", action="store_true", help="claude: conta tokens e mostra o custo; não gera texto")
    ap.add_argument("--tabela", action="store_true", help="gera resultado.md a partir de resultados/*.json")
    a = ap.parse_args()
    if a.tabela:
        return tabela()
    if not a.modelo:
        ap.error("informe --modelo qwen|claude ou --tabela")
    if a.estimar:
        if a.modelo != "claude":
            ap.error("--estimar só vale para --modelo claude")
        return estimar_claude(prompt_sistema(), carregar_frases()[:a.limite], a.reps)
    rodar(a.modelo, a.reps, a.limite)


if __name__ == "__main__":
    main()
