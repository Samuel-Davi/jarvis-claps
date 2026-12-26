"""Hook PermissionRequest do Claude Code: aprovação por voz via jarvis-claps (Bloco C4).

Instalação (exemplo, em ~/.claude/settings.json, hooks.PermissionRequest, type "command"):
    /usr/bin/python3 -I /caminho/hooks/claude_permissao.py
O timeout do hook precisa ser >= 30 s (o cliente espera até 25 s pela voz; um alarme de
27 s limita o prazo total, mesmo que o servidor goteje a resposta).

Saída: allow/deny em JSON; ask, erro ou qualquer dúvida -> nada impresso, exit 0 (o diálogo
normal aparece). Nunca exit 2. O texto do comando nunca é escrito em stdout/stderr.
Requer Python 3.11+ (tomllib no mcp_voz), só stdlib; a porta de teste vem de JARVIS_PERMISSAO_PORTA."""

import json
import os
import signal
import sys
from pathlib import Path

LIMITE_STDIN = 8_000_000
TIMEOUT = 25.0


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


def _saida(decisao: str) -> str | None:
    if decisao == "allow":
        d = {"behavior": "allow"}
    elif decisao == "deny":
        d = {"behavior": "deny", "message": "Negado por voz pelo usuário."}
    else:
        return None
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                              "decision": d}})


def main() -> int:
    try:
        signal.signal(signal.SIGALRM, _estourou)
        signal.alarm(prazo_do_ambiente(os.environ))
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
        from jarvis_claps.integracoes import mcp_voz
        payload = json.loads(sys.stdin.buffer.read(LIMITE_STDIN).decode("utf-8"))
        if not isinstance(payload, dict):
            return 0
        entrada = payload.get("tool_input")
        decisao = mcp_voz.pedir_permissao(
            "claude", payload.get("tool_name"), entrada if isinstance(entrada, dict) else {},
            cwd=payload.get("cwd"), porta=porta_do_ambiente(os.environ, mcp_voz.PORTA_PADRAO),
            timeout=TIMEOUT)
        signal.alarm(0)
        texto = _saida(decisao)
        if texto:
            sys.stdout.write(texto)
            sys.stdout.flush()
    except BaseException:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
