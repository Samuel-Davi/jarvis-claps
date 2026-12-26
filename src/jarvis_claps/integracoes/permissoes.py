"""Aprovação por voz de pedidos de permissão do Claude Code e do Antigravity (Bloco C).

Funções puras. O claps fala `resumo_falado(...)`, escuta e usa SÓ `decisao(...)`:
"allow", "deny" ou "ask" (diálogo normal na tela).
Princípio: NA DÚVIDA NUNCA APROVA. Ruído, pergunta, confiança baixa ou ausente -> "ask".
Conflito: se a fala começa aprovando ("aprova não") -> "ask"; se começa negando
("não, pode rodar") -> "deny" (o lado seguro: só custa pedir de novo).
Pedido que não dá para conferir só ouvindo (comando longo/com símbolos/pipe, cadeia com
mais de 3 partes ou com bloco/palavra reservada do shell, arquivo oculto ou fora do projeto,
MCP, host estranho) nunca é aprovado por voz: só negado. Cadeia de 2 a 3 comandos simples
por "&&" é aprovável, e a frase falada lê todas as partes ("e se der certo"). Qualquer ";" é
só negável (decisão do usuário, 2026-12-03): a parte seguinte rodaria mesmo com erro.
Nada aqui imprime ou loga: o texto do comando pode ter dados sensíveis.
"""

from __future__ import annotations

import math
import posixpath
import re
import unicodedata
from urllib.parse import urlsplit

from jarvis_claps.sessao.regras import normalizar

# Lista FECHADA. "sim", "pode", "ok"... sozinhos não aprovam: o Whisper alucina "Sim." no ruído.
# "a prova": o Whisper separa "aprova" assim (teste por voz 2026-12-02); só a frase inteira.
_VERBOS_APROVAR = ("aprova", "aprovo", "aprovado", "aprovar", "pode aprovar", "a prova",
                   "pode rodar", "pode executar", "pode fazer", "pode seguir", "autoriza",
                   "autorizo", "autorizado", "permite", "permito", "permitido")
APROVAR_PADRAO: frozenset[str] = frozenset(
    _VERBOS_APROVAR + tuple(f"sim {v}" for v in _VERBOS_APROVAR))

# Palavras neutras: nunca aprovam sozinhas, nem vindas da config.
_NEUTRAS = frozenset({"sim", "pode", "ok", "ta", "vai", "claro", "beleza", "bom", "isso"})
# Alucinações típicas do Whisper em silêncio/ruído: nunca viram frase de aprovação.
_PALAVRAS_ALUCINACAO = frozenset({"obrigado", "obrigada", "brigado", "valeu", "tchau", "uhum",
                                  "hum", "hmm", "legendas", "legenda", "legendado", "amara",
                                  "inscreva", "inscrevase"})
_FRASES_ALUCINACAO = frozenset({"ate a proxima", "ate mais", "se inscreva no canal"})

# Cortesias/vocativos removidos antes de comparar ("pode" NÃO: faz parte das frases).
_CORTESIAS = (" por favor ", " jarvis ", " senhor ", " ai ", " ei ")

# Frase de aprovação (padrão ou da config) nunca contém estas palavras.
_NEGACOES = frozenset({"nao", "nunca", "nem", "nega", "negado", "nego", "cancela", "cancelar",
                       "bloqueia", "recusa", "recuso", "mas"})
_NEGAR_INICIO = frozenset({"nao", "nega", "negado", "nego", "cancela", "cancelar", "bloqueia",
                           "recusa", "recuso"})
# Únicas palavras aceitas depois da negação inicial ("não sei" e "não entendi" são dúvida).
_NEGAR_PERMITIDAS = _NEGAR_INICIO | frozenset({
    "aprova", "aprovo", "aprovado", "aprovar", "autoriza", "autorizo", "autorizado", "permite", "permito",
    "permitido", "pode", "roda", "rodar", "executa", "executar", "faz", "fazer", "segue",
    "seguir", "isso", "obrigado", "obrigada"})

_LOGPROB_MIN_PADRAO = -0.8
# Negar só bloqueia (custa pedir de novo) e palavras curtas como "Não" vêm com logprob baixo
# (-0.79 no teste por voz): para negar, basta o piso do [filtro] do claps.
_LOGPROB_PISO_NEGAR = -1.3


def _limpar_fala(texto: str) -> str:
    t = " " + normalizar(texto) + " "
    for extra in _CORTESIAS:
        while extra in t:
            t = t.replace(extra, " ")
    return re.sub(r"\s+", " ", t).strip()


def _frases_validas(frases) -> frozenset[str]:
    """Normaliza frases de aprovação; descarta vazias, curtas, só-neutras, com negação
    e alucinações do Whisper."""
    saida = set()
    for f in frases or ():
        if not isinstance(f, str):
            continue
        limpa = _limpar_fala(f)
        palavras = set(limpa.split())
        if (not palavras or palavras <= _NEUTRAS or palavras & _NEGACOES
                or palavras & _PALAVRAS_ALUCINACAO or limpa in _FRASES_ALUCINACAO):
            continue
        if len(palavras) < 2 and len(limpa) < 5:
            continue
        saida.add(limpa)
    return frozenset(saida)


def _logprob(valor) -> float | None:
    """Número finito ≤ 0 (não-bool) ou None."""
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    try:
        f = float(valor)
    except OverflowError:
        return None
    return f if math.isfinite(f) and f <= 0 else None


def resposta(texto: str, logprob: float | None = None, *,
             logprob_min: float = _LOGPROB_MIN_PADRAO,
             frases_aprovar: frozenset[str] | None = None) -> bool | None:
    """True = aprova, False = nega, None = na dúvida.

    Aprovar exige logprob numérico válido ≥ logprob_min; sem ele, só dá para negar.
    Negar aceita logprob ≥ min(logprob_min, _LOGPROB_PISO_NEGAR).
    """
    if not isinstance(texto, str):
        return None
    t = unicodedata.normalize("NFKC", texto)
    final = t.rstrip()
    if "?" in t or "¿" in t or final.endswith("…") or final.endswith("..."):
        return None
    minimo = _logprob(logprob_min)
    if minimo is None or minimo < -5:
        minimo = _LOGPROB_MIN_PADRAO
    lp = _logprob(logprob)
    if lp is not None and lp < min(minimo, _LOGPROB_PISO_NEGAR):
        return None
    limpo = _limpar_fala(t)
    if not limpo:
        return None
    palavras = limpo.split()
    frases = APROVAR_PADRAO if frases_aprovar is None else _frases_validas(frases_aprovar)
    if limpo in frases:
        return True if lp is not None and lp >= minimo else None
    if (palavras[0] in _NEGAR_INICIO and len(palavras) <= 5
            and set(palavras[1:]) <= _NEGAR_PERMITIDAS):
        return False
    return None


def decisao(texto: str, logprob: float | None, *, aprovavel: bool,
            logprob_min: float = _LOGPROB_MIN_PADRAO,
            frases_aprovar: frozenset[str] | None = None) -> str:
    """'allow' | 'deny' | 'ask'. Único ponto que o claps consulta."""
    r = resposta(texto, logprob, logprob_min=logprob_min, frases_aprovar=frases_aprovar)
    if r is True:
        return "allow" if aprovavel is True else "ask"
    if r is False:
        return "deny"
    return "ask"


def rotulo_agente(origem: str) -> str:
    return {"claude": "Claude Code", "antigravity": "Antigravity"}.get(
        origem if isinstance(origem, str) else "", "Um agente")


_FERR_COMANDO = frozenset({"Bash", "run_command"})
_FERR_EDICAO = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit", "write_to_file",
                          "replace_file_content"})
_FERR_WEB = frozenset({"WebFetch"})
_CHAVES_COMANDO = ("command", "CommandLine")
_CHAVES_ARQUIVO = ("file_path", "notebook_path", "TargetFile", "path", "AbsolutePath")
_MAX_TRECHO = 60
# Cadeia "a && b && c": até 3 partes simples, comando inteiro ≤ 120. ";" segue proibido.
_MAX_PARTES = 3
_MAX_CADEIA = 120
_RE_SEPARADOR = re.compile(r"(&&)")
_CONECTORES = {"&&": ", e se der certo, "}
# Em cadeia, bloco/função/subshell ou palavra reservada escondem o que roda de fato.
_PROIBIDOS_CADEIA = frozenset("(){}")
_RESERVADAS_SHELL = frozenset({"if", "then", "else", "elif", "fi", "case", "esac", "for",
                               "while", "until", "do", "done", "select", "function", "time",
                               "coproc", "in", "[[", "]]"})
# O TTS engole "~", "*", ".." e "/" ("cd ../.. && rm -rf src" soaria "cd, rm rf src"):
# só a fala muda, o comando não. ".." antes de "/"; "." isolado (a.txt) fica.
_FALA_SIMBOLOS = (("~", " til "), ("*", " asterisco "), ("..", " ponto ponto "),
                  ("/", " barra "))
_MAX_NOME_FALADO = 30  # limite padrão de _nome_falado
# Frase de aprovação ≤ 150 (~10 s de áudio): o servidor espera só 20 s, e depois da frase
# ainda vêm bipe, resposta, silêncio e STT (revisão final do Bloco C). Contada com nome de
# 30; o que não cabe (cadeia longa, muito til/asterisco) é só negável, nunca cortado.
_LIMITE_FRASE_APROVAR = 150
_LIMITE_FRASE = 200  # demais frases (negar)
# Separadores, redirecionamentos, expansões e escapes: a parte perigosa pode se esconder.
# "?" também: o comando não pode forjar um "Aprova? Sim." na fala.
_PROIBIDOS_COMANDO = frozenset(";&|`<>#\\$?")
_RE_HOST = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)*$")
_RE_NETLOC = re.compile(r"^([a-z0-9.-]+)(?::([0-9]{1,5}))?$")
_SUFIXO_APROVAR = ". Aprova?"
_SUFIXO_NEGAR = ". Confira na tela; por voz, só dá para negar. Nega?"


def categoria(ferramenta: str) -> str:
    """Só para logs (nunca o texto do comando)."""
    if ferramenta in _FERR_COMANDO:
        return "comando"
    if ferramenta in _FERR_EDICAO:
        return "edicao"
    if ferramenta in _FERR_WEB:
        return "web"
    return "outra"


def _ascii_imprimivel(s: str) -> bool:
    return all(" " <= c <= "~" for c in s)


def _primeiro(entrada, chaves: tuple[str, ...]) -> str:
    if not isinstance(entrada, dict):
        return ""
    for chave in chaves:
        v = entrada.get(chave)
        if isinstance(v, str) and v.strip():
            return v
    return ""


def _comando_ok(cmd: str) -> bool:
    return (bool(cmd.strip()) and len(cmd) <= _MAX_TRECHO and _ascii_imprimivel(cmd)
            and not _PROIBIDOS_COMANDO & set(cmd))


def _parte_cadeia_ok(parte: str) -> bool:
    if not _comando_ok(parte) or _PROIBIDOS_CADEIA & set(parte):
        return False
    primeira = parte.split()[0]
    return primeira not in _RESERVADAS_SHELL and not primeira.startswith("!")


def _partes_comando(cmd: str) -> list[str] | None:
    """[parte, separador, parte, ...] do comando aprovável (só [cmd] se simples; cadeia de
    2-3 partes por '&&'), ou None. Corta só em '&&': qualquer '&', '|' ou ';' que sobre
    ('&&&', '||', '&' solto, ';') fica numa parte e a regra simples a reprova; parte vazia
    ('a &&') também."""
    if _comando_ok(cmd):
        return [cmd]
    if len(cmd) > _MAX_CADEIA or not _ascii_imprimivel(cmd):
        return None
    itens = [p.strip() for p in _RE_SEPARADOR.split(cmd)]
    partes = itens[::2]
    if not 2 <= len(partes) <= _MAX_PARTES or not all(_parte_cadeia_ok(p) for p in partes):
        return None
    return itens


def _falar_parte(parte: str) -> str:
    for simbolo, falado in _FALA_SIMBOLOS:
        parte = parte.replace(simbolo, falado)
    return " ".join(parte.split())


def _acao_comando(cmd: str) -> str | None:
    """'quer rodar: a, e se der certo, b' lendo o comando inteiro, ou None se não for
    aprovável ou se a frase (com nome de até 30) passar de _LIMITE_FRASE_APROVAR."""
    itens = _partes_comando(cmd)
    if itens is None:
        return None
    acao = "quer rodar: " + "".join(
        _CONECTORES[x] if i % 2 else _falar_parte(x) for i, x in enumerate(itens))
    if _MAX_NOME_FALADO + 1 + len(acao) + len(_SUFIXO_APROVAR) > _LIMITE_FRASE_APROVAR:
        return None
    return acao


def _arquivo_ok(caminho: str, cwd) -> bool:
    if not caminho or not _ascii_imprimivel(caminho) or "\\" in caminho:
        return False
    partes = caminho.split("/")
    if not partes[-1] or any(p.startswith(".") for p in partes):
        return False
    if cwd is None:
        return True
    if not isinstance(cwd, str) or not cwd.startswith("/"):
        return False
    base = posixpath.normpath(cwd)
    alvo = posixpath.normpath(posixpath.join(base, caminho))
    return alvo == base or alvo.startswith(base.rstrip("/") + "/")


def _host(url: str) -> str:
    """Host ASCII simples de uma URL http(s), ou ''.
    A URL INTEIRA tem de ser ASCII imprimível (um valor cortado com "…" falha), sem userinfo
    ("@": "github.com:1…@evil.example" seria lido como github.com) e com porta ausente ou
    numérica válida."""
    if not isinstance(url, str) or not _ascii_imprimivel(url) or "@" in url:
        return ""
    try:
        partes = urlsplit(url.strip())
        host = partes.hostname or ""
        netloc = partes.netloc.lower()
    except ValueError:
        return ""
    if partes.scheme not in ("http", "https") or not _RE_HOST.match(host):
        return ""
    m = _RE_NETLOC.match(netloc)
    if not m or m.group(1) != host or (m.group(2) and not 0 < int(m.group(2)) <= 65535):
        return ""
    if any(rotulo.startswith("xn--") for rotulo in host.split(".")):  # punycode = homóglifo
        return ""
    return host


def aprovavel_por_voz(ferramenta: str, entrada: dict | None, cwd: str | None = None) -> bool:
    """True só quando ouvir o resumo basta para decidir. Senão, por voz só dá para negar."""
    cat = categoria(ferramenta)
    if cat == "comando":
        return _acao_comando(_primeiro(entrada, _CHAVES_COMANDO)) is not None
    if cat == "edicao":
        return _arquivo_ok(_primeiro(entrada, _CHAVES_ARQUIVO), cwd)
    if cat == "web":
        return bool(_host(_primeiro(entrada, ("url",))))
    return False


def _nome_falado(valor, limite: int = _MAX_NOME_FALADO, *, so_ascii: bool = False) -> str:
    """Só letras/dígitos e espaços, cortado no limite de palavra (nada de '?', '.', '\\n')."""
    if not isinstance(valor, str):
        return ""
    if so_ascii:
        s = re.sub(r"[^0-9A-Za-z]+", " ", valor)
    else:
        s = "".join(c if c.isalnum() else " " for c in valor)
    s = " ".join(s.split())
    if len(s) > limite:
        corte = s[:limite]
        s = corte.rsplit(" ", 1)[0] if s[limite] != " " and " " in corte else corte
    return s.strip()


def _acao_nao_aprovavel(ferramenta, entrada) -> str:
    cat = categoria(ferramenta)
    if cat == "comando" and _primeiro(entrada, _CHAVES_COMANDO):
        return "quer rodar um comando composto, longo ou com símbolos"
    if cat == "edicao" and _primeiro(entrada, _CHAVES_ARQUIVO):
        return "quer editar um arquivo protegido ou fora da pasta do projeto"
    if cat == "web" and _primeiro(entrada, ("url",)):
        return "quer acessar um endereço incomum"
    nome = ferramenta if isinstance(ferramenta, str) else ""
    partes = nome.split("__")
    if nome.startswith("mcp__") and len(partes) >= 3:
        servidor = _nome_falado(partes[1], so_ascii=True)
        ferr = _nome_falado("__".join(partes[2:]), so_ascii=True)
        if servidor and ferr:
            return f"quer usar {servidor} {ferr}"
    return f"quer usar a ferramenta {_nome_falado(nome, so_ascii=True) or 'desconhecida'}"


def resumo_falado(agente: str, ferramenta: str, entrada: dict | None, *,
                  cwd: str | None = None) -> str:
    """'Claude Code quer rodar: git status. Aprova?' quando dá para aprovar por voz (cadeia:
    'quer rodar: touch a.txt, e se der certo, ls -l a.txt. Aprova?', todas as partes; '~' e
    '*' falados como 'til' e 'asterisco'); senão um resumo sem o texto do pedido, terminando
    em 'Nega?'. Aprovação ≤ _LIMITE_FRASE_APROVAR (150) caracteres, garantido por
    _acao_comando para comandos; demais ≤ 200."""
    try:
        quem = _nome_falado(agente) or "Um agente"
        if aprovavel_por_voz(ferramenta, entrada, cwd):
            cat = categoria(ferramenta)
            if cat == "comando":
                acao = _acao_comando(_primeiro(entrada, _CHAVES_COMANDO)) or ""
            elif cat == "edicao":
                acao = "quer editar o arquivo " + _primeiro(entrada, _CHAVES_ARQUIVO).split("/")[-1]
            else:
                acao = "quer acessar " + _host(_primeiro(entrada, ("url",)))
            frase = f"{quem} {acao}{_SUFIXO_APROVAR}"
            limite = _LIMITE_FRASE_APROVAR
        else:
            frase = f"{quem} {_acao_nao_aprovavel(ferramenta, entrada)}{_SUFIXO_NEGAR}"
            limite = _LIMITE_FRASE
    except Exception:  # entrada malformada não pode derrubar o pedido
        frase, limite = "", _LIMITE_FRASE
    if not frase or len(frase) > limite:
        frase = f"Um agente quer usar uma ferramenta{_SUFIXO_NEGAR}"
    return frase


def _numero(valor, minimo: float, maximo: float, padrao):
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return padrao
    try:
        if math.isfinite(valor) and minimo <= valor <= maximo:
            return valor
    except OverflowError:
        pass
    return padrao


def ler_config(cfg: dict | None) -> dict:
    """Seção [permissoes] com padrões; valor inválido -> padrão. Desligado por padrão.

    `voz_nuvem` (só `true` literal; padrão False): as frases de permissão vão pela voz
    normal (Fish Audio, com reserva local) em vez de sempre pela local (Piper). Com
    true, o texto do comando vai ao Fish Audio (escolha do usuário)."""
    sec = cfg.get("permissoes") if isinstance(cfg, dict) else None
    if not isinstance(sec, dict):
        sec = {}
    frases = sec.get("frases_aprovar")
    frases = _frases_validas(frases) if isinstance(frases, (list, tuple)) else frozenset()
    return {
        "ativo": sec.get("ativo") is True,
        "timeout_hook": _numero(sec.get("timeout_hook"), 5, 60, 20),
        "janela_escuta": _numero(sec.get("janela_escuta"), 3, 20, 8),
        "logprob_min": float(_numero(sec.get("logprob_min"), -5, 0, _LOGPROB_MIN_PADRAO)),
        "frases_aprovar": frases or APROVAR_PADRAO,
        "voz_nuvem": sec.get("voz_nuvem") is True,
        "pendentes_ttl_s": _numero(sec.get("pendentes_ttl_s"), 60, 3600, PENDENTES_TTL_PADRAO),
    }


# ---- C6: pedidos que caíram na tela ("tem confirmação pendente?") ----------------------

PENDENTES_TTL_PADRAO = 600  # s; o Jarvis não sabe quando o senhor respondeu na tela
_NUM_FALADO = ("zero", "um", "dois", "três", "quatro", "cinco", "seis", "sete", "oito",
               "nove", "dez")
# Ordem fixa dos grupos na frase; "outro" = origem desconhecida.
_ORIGENS_FALADAS = (("claude", "do Claude Code"), ("antigravity", "do Antigravity"),
                    ("outro", "de outro agente"))


def origem_registro(origem) -> str:
    """Origem guardada no registro: só "claude", "antigravity" ou "outro" (nunca o texto
    livre que o cliente mandou)."""
    return origem if origem in ("claude", "antigravity") else "outro"


def _num(n: int) -> str:
    return _NUM_FALADO[n] if 0 <= n < len(_NUM_FALADO) else str(n)


def frase_pendentes(registros, agora: float) -> str:
    """Frase falada para os pedidos que caíram na tela: [{origem, categoria, criado}].
    Só contagens, agentes e há quanto tempo; nunca o comando."""
    if not registros:
        return "Nenhuma confirmação pendente, senhor."
    contagem = {}
    for r in registros:
        o = origem_registro(r.get("origem"))
        contagem[o] = contagem.get(o, 0) + 1
    grupos = []
    for chave, falado in _ORIGENS_FALADAS:
        n = contagem.get(chave, 0)
        if not n:
            continue
        nome = ("pedido" if n == 1 else "pedidos") if not grupos else ""
        grupos.append(" ".join(x for x in (_num(n), nome, falado) if x))
    lista = grupos[0] if len(grupos) == 1 else ", ".join(grupos[:-1]) + " e " + grupos[-1]
    minutos = int(max(0.0, agora - max(r["criado"] for r in registros)) // 60)
    if minutos < 1:
        ha = "há menos de um minuto"
    else:
        ha = f"há {_num(minutos)} {'minuto' if minutos == 1 else 'minutos'}"
    quando = ha if len(registros) == 1 else f"o mais recente {ha}"
    return f"Tem {lista} na tela, {quando}; responda por lá, senhor."
