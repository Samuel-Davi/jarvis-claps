"""Eval offline e custo zero do roteador local do Jarvis (sem LLM, microfone nem rede).

Mede toda a camada determinística antes do LLM usando a mesma ordem de sessao_voz.py:
  1. FiltroTranscricao.avaliar (descarte silencioso) e .incerta ("Não entendi")
  2. Controle de sessão: eh_encerramento, eh_parar, eh_repetir
  3. Divisão de pedidos compostos: acoes.dividir_pedidos + sessao.expandir_abrir
  4. Despacho local (ordem de sessao_voz.acao_local):
       comando:<nome> -> pesquisa -> conta -> hora -> agenda:<intencao>[:periodo] -> llm

Rodar da raiz do projeto:
    .venv/bin/python -I evals/eval_roteador.py
    .venv/bin/python -I evals/eval_roteador.py --estrito
    .venv/bin/python -I evals/eval_roteador.py --salvar evals/resultados/roteador.json
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from collections import defaultdict
from datetime import datetime
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
if str(PASTA / "src") not in sys.path:
    sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.acoes import acoes  # noqa: E402
from jarvis_claps.acoes import agenda  # noqa: E402
from jarvis_claps.llm import memoria_fatos  # noqa: E402
from jarvis_claps.sessao.regras import (  # noqa: E402
    FiltroTranscricao,
    achar_comando,
    carregar_comandos,
    eh_encerramento,
    eh_parar,
    eh_repetir,
    expandir_abrir,
)

# Agora fixo (10:00 = 600 min) para casos determinísticos de agenda.periodo.
AGORA_MIN = 10 * 60


def rotear_fala(cfg: dict, comandos: dict, filtro: FiltroTranscricao,
                entrada: str | dict, agora_min: int = AGORA_MIN) -> list[str]:
    """Classifica uma entrada de STT na mesma ordem de sessao_voz.executar_sessao.

    Retorna uma lista de rotas (1 item para controle/filtro/pedido simples; N itens para
    pedidos compostos):
      - ["filtrado"] / ["incerto"]
      - ["encerra"] / ["parar"] / ["repetir"]
      - ["comando:<nome>", "pesquisa", "conta", "hora",
         "agenda:<intencao>", "agenda:<intencao>:<rotulo>", "llm"]
    """
    r = {"text": entrada, "language": "pt", "confidence": 1.0} if isinstance(entrada, str) else entrada
    if filtro.avaliar(r):
        return ["filtrado"]
    if filtro.incerta(r):
        return ["incerto"]
    texto = (r.get("text") or "").strip()
    if eh_encerramento(cfg, texto):
        return ["encerra"]
    if eh_parar(texto):
        return ["parar"]
    if eh_repetir(texto):
        return ["repetir"]

    pesquisa_ativa = bool(cfg.get("pesquisa", {}).get("ativo", False))
    memoria_ativa = bool(cfg.get("memoria", {}).get("ativo", False))
    if memoria_ativa and memoria_fatos.ocupa_fala_inteira(texto):
        return [f"memoria:{memoria_fatos.intencao(texto)[0]}"]
    partes = [p for parte in acoes.dividir_pedidos(texto)
              for p in expandir_abrir(comandos, parte)]
    rotas: list[str] = []
    for parte in partes:
        pedido_mem = memoria_fatos.intencao(parte) if memoria_ativa else None
        if pedido_mem is not None and pedido_mem[0] != "listar":
            rotas.append(f"memoria:{pedido_mem[0]}")
            continue
        cmd = achar_comando(comandos, parte)
        if cmd is not None:
            rotas.append(f"comando:{cmd.nome}")
            continue
        if pesquisa_ativa and acoes.consulta_pesquisa(parte) is not None:
            rotas.append("pesquisa")
            continue
        if acoes.conta(parte) is not None:
            rotas.append("conta")
            continue
        if pedido_mem is not None:
            rotas.append(f"memoria:{pedido_mem[0]}")
            continue
        intencao = agenda.intencao(parte)
        if intencao is None and agenda.pergunta_hora(parte):
            rotas.append("hora")
            continue
        if intencao is not None:
            janela = agenda.periodo(parte, agora_min) if intencao in ("hoje", "amanha") else None
            rotas.append(f"agenda:{intencao}:{janela[2]}" if janela else f"agenda:{intencao}")
            continue
        rotas.append("llm")
    return rotas


# (categoria, entrada_stt_ou_texto, rota_esperada)
CASOS: list[tuple[str, str | dict, list[str]]] = [
    # --- Filtro de transcrição e confiança ---
    ("filtro", "", ["filtrado"]),
    ("filtro", "...", ["filtrado"]),
    ("filtro", "a", ["filtrado"]),
    ("filtro", "hum", ["filtrado"]),
    ("filtro", "ahm", ["filtrado"]),
    ("filtro", "Obrigado por assistir", ["filtrado"]),
    ("filtro", "Legendas pela comunidade Amara.org", ["filtrado"]),
    ("filtro", "sim sim sim sim", ["filtrado"]),
    ("filtro", {"text": "Xem xong", "language": "pt", "confidence": 1.0, "logprob": -1.35}, ["incerto"]),
    ("filtro", {"text": "Tá bom, 모르겠어", "language": "pt", "confidence": 1.0, "logprob": -0.4}, ["incerto"]),
    ("filtro", {"text": "Que horas são?", "language": "pt", "confidence": 1.0, "logprob": -0.35}, ["hora"]),

    # --- Controle de sessão (encerrar, parar, repetir) ---
    ("sessao", "Tchau", ["encerra"]),
    ("sessao", "Valeu Jarvis", ["encerra"]),
    ("sessao", "Por hoje é só, Jarvis, obrigado", ["encerra"]),
    ("sessao", "Beleza Jarvis, é só isso mesmo, obrigado", ["encerra"]),
    ("sessao", "Tá bom Jarvis, obrigado por hoje", ["encerra"]),
    ("sessao", "Chamei sem querer, Jarvis, obrigado, tchau", ["encerra"]),
    ("sessao", "Não encerra ainda", ["llm"]),
    ("sessao", "Como encerrar a sessão?", ["llm"]),
    ("sessao", "Obrigado pela ajuda", ["llm"]),
    ("sessao", "Para", ["parar"]),
    ("sessao", "Jarvis, chega", ["parar"]),
    ("sessao", "Espera aí", ["parar"]),
    ("sessao", "Pode repetir, por favor?", ["repetir"]),
    ("sessao", "Jarvis, fala de novo", ["repetir"]),

    # --- Comandos fixos locais ---
    ("comando", "Abre o VS Code", ["comando:vscode"]),
    ("comando", "Jarvis, abre o Chrome pra mim", ["comando:chrome"]),
    ("comando", "Abra o terminal", ["comando:terminal"]),
    ("comando", "Abrir a calculadora", ["comando:calculadora"]),
    ("comando", "Abre meu GitHub", ["comando:github"]),
    ("comando", "Abre o projeto do Jarvis", ["comando:projeto"]),
    ("comando", "Abre o Disney Plus", ["comando:disney"]),
    ("comando", "Não abre o Chrome", ["llm"]),
    ("comando", "Como abrir o terminal no Linux?", ["llm"]),

    # --- Pesquisa local ---
    ("pesquisa", "Pesquisa receita de pão de queijo", ["pesquisa"]),
    ("pesquisa", "Jarvis, procura preço da RTX 5060 no Google", ["pesquisa"]),
    ("pesquisa", "Verifica quanto está o dólar no Google", ["pesquisa"]),
    ("pesquisa", "Busca o atual campeão da Champions League", ["pesquisa"]),

    # --- Conta local ---
    ("conta", "Quanto é 15% de 230?", ["conta"]),
    ("conta", "Calcula 12 vezes 7", ["conta"]),
    ("conta", "Quanto dá raiz quadrada de 144?", ["conta"]),
    ("conta", "Volume de um cubo de lado 3", ["llm"]),

    # --- Hora local ---
    ("hora", "Que horas são?", ["hora"]),
    ("hora", "Fala, Jarvis, que horas são?", ["hora"]),
    ("hora", "Verifique o horário pra mim", ["hora"]),

    # --- Agenda e período ---
    ("agenda", "O que eu tenho hoje?", ["agenda:hoje"]),
    ("agenda", "Quais aulas eu tenho amanhã?", ["agenda:amanha"]),
    ("agenda", "Qual a próxima aula?", ["agenda:proxima"]),
    ("agenda", "Que horas é a aula?", ["agenda:hora_aula"]),
    ("agenda", "O que eu tenho hoje à noite?", ["agenda:hoje:à noite"]),
    ("agenda", "Quais compromissos de tarde?", ["agenda:hoje:à tarde"]),
    ("agenda", "O que tenho de manhã?", ["agenda:hoje:de manhã"]),
    ("agenda", "E o que eu tenho a partir das 4 da tarde?", ["agenda:hoje:a partir das dezesseis horas"]),
    ("agenda", "O que eu tenho até as 10?", ["agenda:hoje:até as dez horas"]),
    ("agenda", "O que ainda tenho hoje?", ["agenda:hoje:a partir de agora"]),
    ("agenda", "Não, mas me lembre as aulas de amanhã", ["agenda:amanha"]),
    ("agenda", "Eu tenho prova à noite, me ajuda", ["llm"]),
    ("agenda", "Qual é esse outro compromisso?", ["llm"]),

    # --- Pedidos compostos ---
    ("composto", "Abre o Chrome e o terminal", ["comando:chrome", "comando:terminal"]),
    ("composto", "Jarvis abre o Chrome e o VS Code", ["comando:chrome", "comando:vscode"]),
    ("composto", "Abre o Chrome e pesquisa cotação do dólar", ["comando:chrome", "pesquisa"]),
    ("composto", "Calcula 12 vezes 7 e abre o terminal", ["conta", "comando:terminal"]),
    ("composto", "Abre o meu GitHub e depois pesquisa o atual artilheiro da Champions League",
     ["comando:github", "pesquisa"]),

    # --- Memória persistente ---
    ("memoria", "Lembra que eu prefiro café sem açúcar", ["memoria:guardar"]),
    ("memoria", "Jarvis, anota que meu monitor principal é 144 Hz", ["memoria:guardar"]),
    ("memoria", "Guarda na memória que eu estudo engenharia", ["memoria:guardar"]),
    ("memoria", "Esquece que eu prefiro café sem açúcar", ["memoria:esquecer"]),
    ("memoria", "Perfeito, agora esquece sobre o café", ["memoria:esquecer"]),
    ("memoria", "Apaga da memória sobre monitor", ["memoria:esquecer"]),
    ("memoria", "O que você lembra sobre mim?", ["memoria:listar"]),
    ("memoria", "Não anota que eu gosto de chuva", ["llm"]),

    # --- Deve seguir para o LLM (conversa ou ferramentas) ---
    ("llm", "Me explica o que é DNS", ["llm"]),
    ("llm", "Como tá a bateria?", ["llm"]),
    ("llm", "Tá muito alto esse som", ["llm"]),
    ("llm", "Quem ganhou o jogo do Flamengo ontem?", ["llm"]),
    ("llm", "Me fala a data de hoje", ["llm"]),
    ("llm", "Adiciona uma reunião às 15h na agenda", ["llm"]),
]


def rodar(cfg: dict) -> dict:
    comandos = carregar_comandos(cfg)
    filtro = FiltroTranscricao(cfg)
    por_cat: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    falhas: list[dict] = []

    for cat, entrada, esperado in CASOS:
        obtido = rotear_fala(cfg, comandos, filtro, entrada)
        por_cat[cat][1] += 1
        if obtido == esperado:
            por_cat[cat][0] += 1
        else:
            falhas.append({
                "categoria": cat,
                "entrada": entrada,
                "esperado": esperado,
                "obtido": obtido,
            })

    total = len(CASOS)
    acertos = total - len(falhas)
    return {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "acertos": acertos,
        "total": total,
        "por_categoria": {k: {"acertos": v[0], "total": v[1]} for k, v in por_cat.items()},
        "falhas": falhas,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Eval offline do roteador local do Jarvis.")
    p.add_argument("--estrito", action="store_true",
                   help="Retorna código 1 se houver qualquer falha.")
    p.add_argument("--salvar", type=Path, default=None,
                   help="Salva o relatório JSON neste caminho.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cfg = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))
    res = rodar(cfg)
    for f in res["falhas"]:
        print(f"  ✗ [{f['categoria']}] {f['entrada']!r}: "
              f"esperado {f['esperado']}, obtido {f['obtido']}")
    detalhes = ", ".join(f"{k} {v['acertos']}/{v['total']}"
                         for k, v in res["por_categoria"].items())
    print(f"roteador: {res['acertos']}/{res['total']} ({detalhes})")
    if args.salvar:
        args.salvar.parent.mkdir(parents=True, exist_ok=True)
        args.salvar.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
        print(f"salvo em {args.salvar}")
    return 1 if (args.estrito and res["falhas"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
