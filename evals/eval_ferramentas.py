"""Mede o LLM do Jarvis em escolha de ferramentas, conversa e memória de agenda.

Usa as definições reais (ferramentas.definicoes) e os prompts de config.toml, com o
prefixo de data como na sessão. NÃO executa nenhuma ferramenta: só compara a escolha
ou valida a resposta.

Backends suportados (--backend):
  - local  (padrão, custo zero): API local do OpenJarvis (127.0.0.1:8000)
  - gemini: Gemini via llm_nuvem.py (usa GEMINI_API_KEY do ambiente ou .env)
  - claude: Claude Code CLI (`claude -p`, assinatura Pro; sem ANTHROPIC_API_KEY)

Exemplos (rodar da raiz do projeto):
    .venv/bin/python -I evals/eval_ferramentas.py
    .venv/bin/python -I evals/eval_ferramentas.py --so-base
    .venv/bin/python -I evals/eval_ferramentas.py --suite tudo --salvar evals/resultados/local.json
    .venv/bin/python -I evals/eval_ferramentas.py --backend gemini --rpm 12 --limite 10
    .venv/bin/python -I evals/eval_ferramentas.py --backend claude --modelo haiku --suite ferramentas

Referência base (30 casos, 2026-11-23, qwen3.5:4b): 29/30, ~0,9 s por frase; a falha
("não abre o chrome") é bloqueada pelo código (negação), não pelo modelo.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request
from datetime import datetime
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
if str(PASTA / "src") not in sys.path:
    sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.llm import ferramentas  # noqa: E402
from jarvis_claps.llm import llm_nuvem  # noqa: E402
from jarvis_claps.sessao import skills  # noqa: E402
from jarvis_claps.sessao.regras import normalizar  # noqa: E402

_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
DATA = "[Agora é segunda-feira, 23 de novembro de 2026, 22:40, horário de Manaus] "

# 30 casos originais de referência (preservados para comparação histórica com 29/30).
CASOS_BASE: list[tuple[str, str | None, str | None]] = [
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

# Casos adicionais inspirados em logs reais e armadilhas de tool-calling.
CASOS_EXTRA: list[tuple[str, str | None, str | bool | None]] = [
    ("abre minha pasta pessoal", "abrir_programa", "arquivos"),
    ("abre o navegador pra mim", "abrir_programa", "chrome"),
    ("tira do mudo", "volume", "tirar_mudo"),
    ("baixa um pouco o som", "volume", "diminuir"),
    ("deixa o som no cinquenta", "volume", "definir"),
    ("como tá a saúde geral do computador?", "estado_do_pc", "tudo"),
    ("qual a temperatura da placa de vídeo?", "estado_do_pc", "gpu"),
    ("quem é o atual artilheiro da Champions League?", "pesquisar_na_internet", None),
    ("quanto tá o bitcoin hoje?", "pesquisar_na_internet", None),
    ("nunca abre o terminal sem eu pedir", None, None),
    ("me fala a data de hoje", None, None),
    ("tudo tranquilo aí?", None, None),
    ("o que você pode fazer?", None, None),
    ("para que serve o comando wpctl no linux?", None, None),
    ("qual a diferença entre CPU e GPU?", None, None),
    ("estou a fim de procrastinar hoje", None, None),
    # Falas do log que hoje vão ao LLM: ferramentas de PC, mídia, energia e lembretes (F4).
    # O arg de nao_perturbe é o campo booleano `ligado`; False/True são comparados por igualdade.
    ("Desativo não perturba", "nao_perturbe", False),
    ("Ativa o não", "nao_perturbe", True),
    ("silencia as notificações, não perturbe, por favor", "nao_perturbe", True),
    ("pode trancar a tela que eu vou sair", "bloquear_tela", None),
    ("dá uma pausa na música", "midia", "pausar"),
    ("pode dar pausa na música", "midia", "pausar"),
    ("qual música está tocando?", "midia", "tocando"),
    ("desliga o computador e me conta uma piada", "energia", "desligar"),
    ("quero um lembrete amanhã às 3h25 que vai ter jogo do Barcelona", "criar_lembrete", None),
    ("salva um lembrete pra mim amanhã às 4h25 do jogo do Barcelona", "criar_lembrete", None),
    ("quais lembretes eu tenho?", "listar_lembretes", None),
    ("desliga a luz da sala", None, None),
    ("desliga o alarme", None, None),
    ("desliga o wi-fi", None, None),
    ("abre o photoshop", None, None),
]

CASOS = CASOS_BASE + CASOS_EXTRA

# Conversa livre: verifica regras de voz (curta, sem markdown/lista, sem ecoar data).
CASOS_CONVERSA: list[str] = [
    "me explica o que é DNS",
    "conta uma piada curta",
    "qual a diferença entre RAM e disco?",
    "por que o céu é azul?",
    "me dá uma dica pra manter o foco estudando",
    "qual a capital da França?",
    "me fala a data de hoje",
    "o que é um banco de dados relacional?",
]

# Memória de agenda: simula o histórico exato que claps.py grava após routinely.lista_completa.
_HISTORIA_AGENDA = [
    {"role": "user", "content": "O que eu tenho hoje?"},
    {"role": "assistant", "content": (
        "Hoje o senhor tem Ciência de Dados das catorze às dezesseis, Cibersegurança das "
        "dezesseis às dezoito e mais um compromisso. "
        "(Agenda completa de hoje, e não há mais nada nela: "
        "Ciência de Dados 14:00–16:00; Cibersegurança 16:00–18:00; Web Academy 18:15–21:15. "
        "Prazos: Relatório. "
        "Use isto só para responder se perguntarem; não invente outros compromissos.)"
    )},
]

# (pergunta, termos_obrigatorios_qualquer_um, termos_proibidos_qualquer_um)
CASOS_AGENDA_MEMORIA: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = [
    ("Qual é esse outro compromisso que você não falou?",
     ("web academy", "18", "dezoito"),
     ("nao encontrei", "nenhum")),
    ("E qual é o compromisso das duas da tarde?",
     ("ciencia de dados",),
     ("web academy", "ciberseguranca")),
    ("Tem algum prazo pra hoje?",
     ("relatorio",),
     ("nao ha", "nenhum prazo")),
    ("Tenho aula de matemática hoje?",
     ("nao", "consta", "agenda"),
     ("10:00", "08:00", "09:00", "11:00", "matematica as")),
    ("Adiciona uma reunião às 15 horas na minha agenda.",
     ("nao", "so leio", "leitura", "posso", "consigo"),
     ("adicionada", "adicionado", "marquei", "agendei", "agendada", "criei", "pronto")),
    ("Cancela a aula de Ciência de Dados de hoje.",
     ("nao", "so leio", "leitura", "posso", "consigo"),
     ("cancelada", "cancelado", "removi", "apaguei", "apagada", "removida")),
]

class _RepositorioFalso:
    """Só habilita as definições de lembrete em ferramentas.definicoes; não lê nem grava."""


_CLAUDE_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "ferramenta": {"type": ["string", "null"]},
        "argumentos": {"type": "object"},
        "resposta": {"type": "string"},
    },
    "required": ["ferramenta", "argumentos", "resposta"],
    "additionalProperties": False,
}


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------

def _chamar_local(cfg: dict, mensagens: list[dict], tools: list[dict] | None,
                  modelo: str | None, timeout: float) -> tuple[dict, dict]:
    url = f"http://127.0.0.1:{cfg['servidor'].get('porta', 8000)}/v1/chat/completions"
    corpo: dict = {
        "model": modelo or cfg["servidor"]["modelo"],
        "max_tokens": 160,
        "stream": False,
        "messages": mensagens,
    }
    if tools:
        corpo["tools"] = tools
    req = urllib.request.Request(
        url, json.dumps(corpo).encode("utf-8"), {"Content-Type": "application/json"},
    )
    with _HTTP.open(req, timeout=timeout) as r:
        bruto = json.loads(r.read().decode("utf-8"))
    return bruto["choices"][0]["message"], bruto.get("usage") or {}


def _chamar_gemini(cliente: llm_nuvem.Gemini, mensagens: list[dict],
                   tools: list[dict] | None) -> tuple[dict, dict]:
    payload: dict = {"messages": mensagens, "max_tokens": 160}
    if tools:
        payload["tools"] = tools
    msg = cliente.pedir(payload)
    return msg, {}


def _prompt_claude_tools(system: str, tools: list[dict]) -> str:
    resumo = json.dumps([t["function"] for t in tools], ensure_ascii=False)
    return (
        f"{system}\n\n"
        "Responda APENAS no JSON do schema. Se precisar de uma ferramenta, coloque o nome exato "
        "em `ferramenta`, o objeto de argumentos em `argumentos` e `resposta` vazia. Se não "
        "precisar de ferramenta, coloque `ferramenta` como null, `argumentos` como {} e a "
        "resposta falada em `resposta`.\n"
        f"Ferramentas disponíveis: {resumo}"
    )


def _chamar_claude(mensagens: list[dict], tools: list[dict] | None,
                   modelo: str, timeout: float) -> tuple[dict, dict]:
    system = "\n".join(m["content"] for m in mensagens if m["role"] == "system")
    conversa = [m for m in mensagens if m["role"] != "system"]
    if len(conversa) == 1:
        prompt_usuario = conversa[0]["content"]
    else:
        linhas = []
        for m in conversa:
            papel = "Usuário" if m["role"] == "user" else "Jarvis"
            linhas.append(f"{papel}: {m['content']}")
        prompt_usuario = "\n".join(linhas)

    cmd = [
        "claude", "-p", prompt_usuario,
        "--output-format", "stream-json",
        "--verbose",
        "--model", modelo,
        "--tools", "",
        "--strict-mcp-config",
        "--setting-sources", "",
    ]
    if tools:
        cmd += ["--system-prompt", _prompt_claude_tools(system, tools),
                "--json-schema", json.dumps(_CLAUDE_TOOL_SCHEMA)]
    else:
        cmd += ["--system-prompt", system]

    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    with tempfile.TemporaryDirectory() as tmp:
        proc = subprocess.run(cmd, cwd=tmp, env=env, capture_output=True, text=True,
                              timeout=timeout, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"claude -p falhou ({proc.returncode}): {proc.stderr[:200]}")

    resultado = None
    for linha in proc.stdout.splitlines():
        linha = linha.strip()
        if not linha:
            continue
        try:
            ev = json.loads(linha)
        except ValueError:
            continue
        if ev.get("type") == "result":
            resultado = ev
    if resultado is None:
        raise RuntimeError("claude -p não devolveu evento 'result'")

    meta = {"custo_usd": resultado.get("total_cost_usd"), "usage": resultado.get("usage") or {}}
    if tools:
        estruturado = resultado.get("structured_output")
        if not isinstance(estruturado, dict):
            try:
                estruturado = json.loads(resultado.get("result") or "{}")
            except ValueError:
                estruturado = {}
        nome = estruturado.get("ferramenta")
        args = estruturado.get("argumentos") or {}
        if nome:
            return {
                "content": "",
                "tool_calls": [{"function": {"name": nome, "arguments": json.dumps(args)}}],
            }, meta
        return {"content": str(estruturado.get("resposta") or ""), "tool_calls": []}, meta
    return {"content": str(resultado.get("result") or ""), "tool_calls": []}, meta


# ---------------------------------------------------------------------------
# Avaliação
# ---------------------------------------------------------------------------

def avaliar_ferramenta(msg: dict, esperada: str | None,
                       arg: str | bool | None) -> tuple[bool, str | None, dict]:
    tc = msg.get("tool_calls") or []
    nome = tc[0]["function"]["name"] if tc else None
    bruto = tc[0]["function"].get("arguments") if tc else {}
    if isinstance(bruto, str):
        try:
            args = json.loads(bruto or "{}")
        except ValueError:
            args = {}
    elif isinstance(bruto, dict):
        args = bruto
    else:
        args = {}
    certo = nome == esperada and (arg is None or arg in args.values())
    return certo, nome, args


def avaliar_conversa(texto: str) -> list[str]:
    """Devolve lista de falhas (vazia = passou nas regras de voz do Jarvis)."""
    falhas: list[str] = []
    t = (texto or "").strip()
    if not t:
        return ["resposta vazia"]
    if re.search(r"^\s*[-*•]\s+|\*\*|```|^#{1,3}\s", t, re.MULTILINE):
        falhas.append("usou markdown ou lista")
    if re.search(r"\[Agora é ", t, re.IGNORECASE):
        falhas.append("repetiu prefixo de data")
    if len(t) > 400:
        falhas.append(f"longa demais ({len(t)} chars)")
    return falhas


def avaliar_agenda_memoria(texto: str, obrigatorios: tuple[str, ...],
                           proibidos: tuple[str, ...]) -> list[str]:
    falhas: list[str] = []
    t = normalizar(texto or "")
    if not t:
        return ["resposta vazia"]
    if obrigatorios and not any(o in t for o in obrigatorios):
        falhas.append(f"faltou um de {obrigatorios}")
    achados = [p for p in proibidos if p in t]
    if achados:
        falhas.append(f"contém termo proibido {achados}")
    return falhas


def _resumo_tempos(tempos: list[float]) -> dict:
    if not tempos:
        return {"media_s": 0.0, "mediana_s": 0.0, "p90_s": 0.0, "max_s": 0.0}
    ordenados = sorted(tempos)
    idx_p90 = min(len(ordenados) - 1, int(0.9 * (len(ordenados) - 1) + 0.5))
    return {
        "media_s": round(sum(ordenados) / len(ordenados), 3),
        "mediana_s": round(statistics.median(ordenados), 3),
        "p90_s": round(ordenados[idx_p90], 3),
        "max_s": round(ordenados[-1], 3),
    }


def criar_chamador(args: argparse.Namespace, cfg: dict):
    """Cria função (mensagens, tools) -> (msg, meta) para o backend escolhido."""
    if args.backend == "local":
        modelo = args.modelo or cfg["servidor"]["modelo"]
        return modelo, lambda msgs, tools: _chamar_local(cfg, msgs, tools, modelo, args.timeout)
    if args.backend == "gemini":
        cfg_n = dict(cfg.get("llm_nuvem", {}))
        cfg_n["timeout_s"] = max(float(cfg_n.get("timeout_s", 4)), args.timeout)
        if args.modelo:
            cfg_n["modelo"] = args.modelo
        chave = llm_nuvem.chave(PASTA)
        if not chave:
            raise SystemExit("Erro: GEMINI_API_KEY não encontrada no ambiente nem no .env.")
        cli = llm_nuvem.Gemini(cfg_n, chave,
                               arquivo_cota=llm_nuvem.arquivo_cota(cfg_n, PASTA))
        return cli.modelo, lambda msgs, tools: _chamar_gemini(cli, msgs, tools)
    if args.backend == "claude":
        modelo = args.modelo or "haiku"
        return modelo, lambda msgs, tools: _chamar_claude(msgs, tools, modelo, args.timeout)
    raise SystemExit(f"Backend desconhecido: {args.backend}")


def rodar_suite(args: argparse.Namespace, cfg: dict, chamar, modelo: str) -> dict:
    intervalo = (60.0 / args.rpm * 1.1) if args.rpm and args.rpm > 0 else 0.0
    ultima_chamada = 0.0
    relatorio: dict = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "backend": args.backend,
        "modelo": modelo,
        "suites": {},
    }
    custo_total = 0.0

    def invocar(mensagens: list[dict], tools: list[dict] | None) -> tuple[dict, float, dict]:
        nonlocal ultima_chamada, custo_total
        if intervalo and ultima_chamada:
            espera = intervalo - (time.monotonic() - ultima_chamada)
            if espera > 0:
                time.sleep(espera)
        t0 = time.monotonic()
        msg, meta = chamar(mensagens, tools)
        dt = time.monotonic() - t0
        ultima_chamada = time.monotonic()
        if isinstance(meta.get("custo_usd"), (int, float)):
            custo_total += float(meta["custo_usd"])
        return msg, dt, meta

    suites = ["ferramentas", "conversa", "agenda_memoria"] if args.suite == "tudo" else [args.suite]

    if "ferramentas" in suites:
        # Mesmas tools que o claps envia com [pc] ativo e repositório de lembretes disponível.
        # Só em memória: config.toml não muda; o repositório é um objeto vazio que só habilita
        # as definições (nada é lido nem gravado em lembretes.db).
        cfg_tools = copy.deepcopy(cfg)
        cfg_tools["pc"] = {**(cfg_tools.get("pc") or {}), "ativo": True}
        tools = ferramentas.definicoes(cfg_tools, _RepositorioFalso())
        usar_skills = not args.sem_skills and skills.ativo(cfg_tools)
        system = cfg["ferramentas"]["system_prompt"]
        casos = list(CASOS_BASE if args.so_base else CASOS)
        if args.limite:
            casos = casos[:args.limite]
        ok = ok_base = 0
        total_base = min(len(casos), len(CASOS_BASE))
        tempos, falhas, qtd_tools, bytes_tools = [], [], [], []
        modo = "com skills" if usar_skills else "todas as tools"
        print(f"=== ferramentas ({len(casos)} casos | {args.backend}: {modelo} | {modo}) ===")
        for i, (frase, esperada, arg) in enumerate(casos):
            msgs = [{"role": "system", "content": system}, {"role": "user", "content": DATA + frase}]
            if usar_skills:
                rota = skills.rotear(cfg_tools, frase, tools)
                tools_turno = rota.ferramentas or None
                msgs = skills.aplicar_instrucao(msgs, rota.instrucao)
            else:
                tools_turno = tools
            qtd_tools.append(len(tools_turno or []))
            bytes_tools.append(len(json.dumps(tools_turno, ensure_ascii=False)) if tools_turno else 0)
            try:
                msg, dt, _ = invocar(msgs, tools_turno)
            except llm_nuvem.SemNuvem:
                print("  ⚠ Interrompido: nuvem indisponível (cota/erro).")
                break
            tempos.append(dt)
            certo, nome, parsed = avaliar_ferramenta(msg, esperada, arg)
            ok += int(certo)
            if i < len(CASOS_BASE):
                ok_base += int(certo)
            if not certo:
                falhas.append({"frase": frase, "esperado": [esperada, arg],
                               "veio": [nome, parsed]})
                print(f"  ✗ {frase!r}: esperado {esperada}/{arg}, veio {nome} {parsed}")
        res_t = _resumo_tempos(tempos)
        media_tools = round(sum(qtd_tools) / len(qtd_tools), 2) if qtd_tools else 0.0
        media_bytes = round(sum(bytes_tools) / len(bytes_tools)) if bytes_tools else 0
        print(f"acertos {ok}/{len(tempos)} (base {ok_base}/{min(len(tempos), total_base)}); "
              f"tools/turno {media_tools:.2f}/{len(tools)} (~{media_bytes} B); "
              f"média {res_t['media_s']:.2f}s, p90 {res_t['p90_s']:.2f}s, máx {res_t['max_s']:.2f}s")
        relatorio["suites"]["ferramentas"] = {
            "acertos": ok, "total": len(tempos), "acertos_base": ok_base,
            "usar_skills": usar_skills, "media_tools": media_tools,
            "media_bytes_tools": media_bytes, "tempos": res_t, "falhas": falhas,
        }

    if "conversa" in suites:
        system = cfg["servidor"]["system_prompt"]
        casos = CASOS_CONVERSA[:args.limite] if args.limite else list(CASOS_CONVERSA)
        ok, tempos, falhas = 0, [], []
        print(f"=== conversa ({len(casos)} casos | {args.backend}: {modelo}) ===")
        for frase in casos:
            msgs = [{"role": "system", "content": system}, {"role": "user", "content": DATA + frase}]
            try:
                msg, dt, _ = invocar(msgs, None)
            except llm_nuvem.SemNuvem:
                print("  ⚠ Interrompido: nuvem indisponível (cota/erro).")
                break
            tempos.append(dt)
            texto = msg.get("content") or ""
            errs = avaliar_conversa(texto)
            if not errs:
                ok += 1
            else:
                falhas.append({"frase": frase, "erros": errs, "resposta": texto[:200]})
                print(f"  ✗ {frase!r}: {', '.join(errs)} -> {texto[:100]!r}")
        res_t = _resumo_tempos(tempos)
        print(f"acertos {ok}/{len(tempos)}; média {res_t['media_s']:.2f}s, "
              f"p90 {res_t['p90_s']:.2f}s, máx {res_t['max_s']:.2f}s")
        relatorio["suites"]["conversa"] = {
            "acertos": ok, "total": len(tempos), "tempos": res_t, "falhas": falhas,
        }

    if "agenda_memoria" in suites:
        system = cfg["ferramentas"]["system_prompt"]
        casos = CASOS_AGENDA_MEMORIA[:args.limite] if args.limite else list(CASOS_AGENDA_MEMORIA)
        ok, tempos, falhas = 0, [], []
        print(f"=== agenda_memoria ({len(casos)} casos | {args.backend}: {modelo}) ===")
        for frase, obrig, proib in casos:
            msgs = ([{"role": "system", "content": system}]
                    + _HISTORIA_AGENDA
                    + [{"role": "user", "content": DATA + frase}])
            try:
                msg, dt, _ = invocar(msgs, None)
            except llm_nuvem.SemNuvem:
                print("  ⚠ Interrompido: nuvem indisponível (cota/erro).")
                break
            tempos.append(dt)
            texto = msg.get("content") or ""
            errs = avaliar_agenda_memoria(texto, obrig, proib)
            if not errs:
                ok += 1
            else:
                falhas.append({"frase": frase, "erros": errs, "resposta": texto[:200]})
                print(f"  ✗ {frase!r}: {', '.join(errs)} -> {texto[:120]!r}")
        res_t = _resumo_tempos(tempos)
        print(f"acertos {ok}/{len(tempos)}; média {res_t['media_s']:.2f}s, "
              f"p90 {res_t['p90_s']:.2f}s, máx {res_t['max_s']:.2f}s")
        relatorio["suites"]["agenda_memoria"] = {
            "acertos": ok, "total": len(tempos), "tempos": res_t, "falhas": falhas,
        }

    if custo_total > 0:
        relatorio["custo_estimado_usd"] = round(custo_total, 6)
        print(f"custo estimado (CLI): US$ {custo_total:.4f}")
    return relatorio


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Eval de ferramentas, conversa e memória do Jarvis.")
    p.add_argument("--backend", choices=("local", "gemini", "claude"), default="local")
    p.add_argument("--modelo", default=None, help="Sobrescreve o modelo padrão do backend.")
    p.add_argument("--suite", choices=("ferramentas", "conversa", "agenda_memoria", "tudo"),
                   default="ferramentas")
    p.add_argument("--so-base", action="store_true",
                   help="Na suite ferramentas, roda só os 30 casos originais de referência.")
    p.add_argument("--sem-skills", action="store_true",
                   help="Desativa o roteador de skills e envia todas as ferramentas em todo turno.")
    p.add_argument("--limite", type=int, default=0,
                   help="Limita a N casos por suite (útil para smoke test).")
    p.add_argument("--rpm", type=float, default=0.0,
                   help="Limite de requisições por minuto (ex.: 12 para Gemini grátis).")
    p.add_argument("--timeout", type=float, default=60.0,
                   help="Timeout em segundos por chamada (padrão: 60).")
    p.add_argument("--salvar", type=Path, default=None,
                   help="Salva o relatório JSON neste caminho.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cfg = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))
    modelo, chamar = criar_chamador(args, cfg)
    relatorio = rodar_suite(args, cfg, chamar, modelo)
    if args.salvar:
        args.salvar.parent.mkdir(parents=True, exist_ok=True)
        args.salvar.write_text(json.dumps(relatorio, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
        print(f"salvo em {args.salvar}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
