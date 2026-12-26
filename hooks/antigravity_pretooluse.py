"""Hook PreToolUse (matcher "run_command") do Antigravity: aprovação por voz (Bloco C4).

Instalação (exemplo, hook de comando no Antigravity, matcher run_command):
    /usr/bin/python3 -I /caminho/hooks/antigravity_pretooluse.py
O timeout do hook precisa ser >= 30 s (o cliente espera até 25 s pela voz; um alarme de
27 s limita o prazo total, mesmo que o servidor goteje a resposta).
Risco aceito: args.Cwd (diretório do comando) não é enviado; a frase falada não cita o
diretório, então a aprovação por voz não o cobre.

Saída sempre um JSON {"decision": "allow"|"deny"|"ask", "reason": ...}, exit 0; erro ou
dúvida -> "ask" (respeita o cache "Always Allow"). O texto do comando nunca é escrito em
stdout/stderr. Requer Python 3.11+ (tomllib no mcp_voz), só stdlib; a porta de teste vem de
JARVIS_PERMISSAO_PORTA."""

import json
import os
import signal
import sys
from pathlib import Path

LIMITE_STDIN = 8_000_000
TIMEOUT = 25.0
MOTIVOS = {"allow": "Aprovado por voz.", "deny": "Negado por voz.", "ask": "Confirme na tela."}


def porta_do_ambiente(env, padrao: int = 8766) -> int:
    """Porta de JARVIS_PERMISSAO_PORTA se for int 1..65535; senão o padrão."""
    try:
        v = env.get("JARVIS_PERMISSAO_PORTA")
        if v is not None and v.isascii() and v.isdigit() and 1 <= int(v) <= 65535:
            return int(v)
    except Exception:
        pass
    return padrao


def prazo_do_ambiente(env, padrao: int = 27) -> int:
    """Prazo total em segundos (JARVIS_PERMISSAO_PRAZO, 1..27, só para testes); senão 27."""
    try:
        v = env.get("JARVIS_PERMISSAO_PRAZO")
        if v is not None and v.isascii() and v.isdigit() and 1 <= int(v) <= 27:
            return int(v)
    except Exception:
        pass
    return padrao


def _estourou(signum, frame):
    raise TimeoutError("prazo total do hook")


def _decidir() -> str:
    signal.signal(signal.SIGALRM, _estourou)
    signal.alarm(prazo_do_ambiente(os.environ))
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
    from jarvis_claps.integracoes import mcp_voz
    payload = json.loads(sys.stdin.buffer.read(LIMITE_STDIN).decode("utf-8"))
    chamada = payload.get("toolCall") if isinstance(payload, dict) else None
    if not isinstance(chamada, dict):
        return "ask"
    args = chamada.get("args")
    d = mcp_voz.pedir_permissao(
        "antigravity", chamada.get("name"), args if isinstance(args, dict) else {},
        cwd=payload.get("cwd"), porta=porta_do_ambiente(os.environ, mcp_voz.PORTA_PADRAO),
        timeout=TIMEOUT)
    return d if d in MOTIVOS else "ask"


def main() -> int:
    try:
        decisao = _decidir()
    except BaseException:
        decisao = "ask"
    try:
        signal.alarm(0)
        sys.stdout.write(json.dumps({"decision": decisao, "reason": MOTIVOS[decisao]},
                                    ensure_ascii=False))
        sys.stdout.flush()
    except BaseException:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
