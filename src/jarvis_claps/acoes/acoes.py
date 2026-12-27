"""Ações rápidas do modo sessão, sem o LLM (testáveis sem microfone).

- conta(): "quanto é 15% de 230" -> "O resultado é 34,5, senhor." A fala vira uma
  expressão só com números e operadores, avaliada por uma árvore AST restrita
  (nunca eval). Fora desse formato devolve None e a frase segue para o LLM.
- consulta_pesquisa() / separar_site() / comando_pesquisa(): "pesquisa receita de bolo"
  ou "pesquisa lofi no YouTube" abre o navegador na busca. A fala entra no comando só
  codificada (quote_plus em query, quote no caminho) dentro da URL fixa de [pesquisa]
  ou [pesquisa.sites.<nome>]; programa e argumentos vêm do config.
"""

from __future__ import annotations

import ast
import math
import operator
import re
import unicodedata
from functools import lru_cache
from urllib.parse import quote, quote_plus, urlsplit

from jarvis_claps.sessao.regras import Comando


def _sem_acentos(texto: str) -> str:
    s = unicodedata.normalize("NFKD", texto.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


# ---------------------------------------------------------------------------
# Cálculo
# ---------------------------------------------------------------------------

# Começos aceitos (sem acentos), depois de "jarvis", "ei", "ok", "por favor".
_GATILHOS_CONTA = re.compile(
    r"^(?:(?:jarvis|ei|ok|por favor)[\s,]+)*"
    r"(?:quanto (?:que )?(?:e|da|seria)|calcul(?:a|e|ar)(?: pra mim)?(?: quanto e)?"
    r"|qual (?:e )?o resultado de|faz a conta(?: de)?)\s+(.+)$")

_UNIDADES = {"zero": 0, "um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4,
             "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10, "onze": 11,
             "doze": 12, "treze": 13, "quatorze": 14, "catorze": 14, "quinze": 15,
             "dezesseis": 16, "dezessete": 17, "dezoito": 18, "dezenove": 19, "vinte": 20,
             "trinta": 30, "quarenta": 40, "cinquenta": 50, "sessenta": 60, "setenta": 70,
             "oitenta": 80, "noventa": 90, "cem": 100, "cento": 100, "duzentos": 200,
             "trezentos": 300, "quatrocentos": 400, "quinhentos": 500, "seiscentos": 600,
             "setecentos": 700, "oitocentos": 800, "novecentos": 900}

# Trocas feitas em ordem, com o texto entre espaços (as mais longas primeiro).
_OPERADORES = (
    (" raiz quadrada de ", " raiz "), (" raiz de ", " raiz "),
    (" multiplicado por ", " * "), (" vezes ", " * "), (" x ", " * "), ("×", " * "),
    (" dividido por ", " / "), (" divido por ", " / "), (" dividido ", " / "), ("÷", " / "),
    (" elevado ao quadrado ", " ^ 2 "), (" ao quadrado ", " ^ 2 "),
    (" elevado ao cubo ", " ^ 3 "), (" ao cubo ", " ^ 3 "),
    (" elevado ao ", " ^ "), (" elevado a ", " ^ "), (" elevado na ", " ^ "),
    (" por cento de ", " % de "), (" por cento ", " % "),
    (" mais ", " + "), (" menos ", " - "),
)

_BINARIOS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
             ast.Div: operator.truediv, ast.Pow: operator.pow}
_LIMITE = 1e15


class _ForaDoFormato(Exception):
    pass


def _numeros_por_extenso(palavras: list[str]) -> list[str]:
    """['vinte', 'e', 'cinco', '+', 'mil'] -> ['25', '+', '1000']."""
    saida: list[str] = []
    total = parcial = None
    i = 0
    while i < len(palavras):
        p = palavras[i]
        if p in _UNIDADES or p == "mil":
            if p == "mil":
                total = (total or 0) + (parcial if parcial is not None else 1) * 1000
                parcial = None
            else:
                parcial = (parcial or 0) + _UNIDADES[p]
            i += 1
            # "e" só junta partes de um mesmo número ("vinte e cinco", "mil e duzentos").
            if i + 1 < len(palavras) and palavras[i] == "e" and palavras[i + 1] in _UNIDADES:
                i += 1
            continue
        if total is not None or parcial is not None:
            saida.append(str((total or 0) + (parcial or 0)))
            total = parcial = None
        saida.append(p)
        i += 1
    if total is not None or parcial is not None:
        saida.append(str((total or 0) + (parcial or 0)))
    return saida


def _expressao(trecho: str) -> str:
    """'15% de 230' -> '(15/100)*230'. Levanta _ForaDoFormato se sobrar palavra."""
    s = f" {trecho.strip().rstrip('?.!').strip()} "
    s = re.sub(r"(\d{1,3}(?:\.\d{3})+)(?!\d)", lambda m: m.group(1).replace(".", ""), s)  # 1.000
    s = re.sub(r"(\d),(\d)", r"\1.\2", s)  # 2,5 -> 2.5
    s = s.replace("%", " % ")
    for de, para in _OPERADORES:
        s = s.replace(de, para)
    palavras = [p for p in re.split(r"\s+|(?=[()+\-*/^])|(?<=[()+\-*/^])", s) if p and p.strip()]
    palavras = [p for p in _numeros_por_extenso(palavras) if p not in ("o", "a", "e")]
    partes: list[str] = []
    i = 0
    while i < len(palavras):
        p = palavras[i]
        if p == "%":
            if i + 1 < len(palavras) and palavras[i + 1] == "de":
                partes.append("/100*")
                i += 2
            else:
                partes.append("/100")
                i += 1
            continue
        if p == "raiz":
            partes.append("raiz")
        elif re.fullmatch(r"\d+(?:\.\d+)?", p) or p in ("+", "-", "*", "/", "^", "(", ")"):
            partes.append(p)
        else:
            raise _ForaDoFormato(p)
        i += 1
    if not any(re.fullmatch(r"\d+(?:\.\d+)?", p) for p in partes):
        raise _ForaDoFormato("sem número")
    # "raiz 16" -> "raiz(16)": a raiz vale só para o número logo depois.
    expr = " ".join(partes)
    expr = re.sub(r"raiz\s+(-\s*)?(\d+(?:\.\d+)?)", r"raiz(\1\2)", expr)
    return expr.replace("/100*", "/ 100 *").replace("/100", "/ 100").replace("^", "**")


def _avaliar(no: ast.AST) -> float:
    if isinstance(no, ast.Expression):
        return _avaliar(no.body)
    if isinstance(no, ast.Constant) and type(no.value) in (int, float):
        return no.value
    if isinstance(no, ast.UnaryOp) and isinstance(no.op, (ast.USub, ast.UAdd)):
        v = _avaliar(no.operand)
        return -v if isinstance(no.op, ast.USub) else v
    if isinstance(no, ast.BinOp) and type(no.op) in _BINARIOS:
        a, b = _avaliar(no.left), _avaliar(no.right)
        if isinstance(no.op, ast.Pow) and (abs(b) > 100 or abs(a) > 1e6):
            raise OverflowError
        r = _BINARIOS[type(no.op)](a, b)
        if isinstance(r, complex) or abs(r) > _LIMITE:
            raise OverflowError
        return r
    if (isinstance(no, ast.Call) and isinstance(no.func, ast.Name) and no.func.id == "raiz"
            and len(no.args) == 1 and not no.keywords):
        v = _avaliar(no.args[0])
        if v < 0:
            raise ValueError
        return math.sqrt(v)
    raise _ForaDoFormato(type(no).__name__)


def falar_numero(x: float) -> str:
    """34.5 -> '34,5'; -3 -> 'menos 3'; 1/3 -> 'aproximadamente 0,33'. Vírgula decimal."""
    r = round(x, 2)
    texto = str(int(abs(r))) if r == int(r) else f"{abs(r):.2f}".rstrip("0").replace(".", ",")
    if r < 0:
        texto = f"menos {texto}"
    return f"aproximadamente {texto}" if abs(x - r) > 1e-9 else texto


def conta(texto: str) -> str | None:
    """Resposta falada para um pedido de conta, ou None se não for uma conta."""
    m = _GATILHOS_CONTA.match(_sem_acentos(texto).strip())
    if not m:
        return None
    try:
        expr = _expressao(m.group(1))
        resultado = _avaliar(ast.parse(expr, mode="eval"))
    except (_ForaDoFormato, SyntaxError):
        return None  # "quanto é o dólar hoje" vai para o LLM
    except ZeroDivisionError:
        return "Não dá para dividir por zero, senhor."
    except (OverflowError, ValueError):
        return "Esse número fica grande demais ou não existe, senhor."
    return f"O resultado é {falar_numero(resultado)}, senhor."


# ---------------------------------------------------------------------------
# Status: "tem confirmação pendente?" (C6) e "quanto do limite eu usei?" (C7)
# ---------------------------------------------------------------------------

_STATUS_PONTUACAO = re.compile(r"[^\w\s]+")
_STATUS_BORDAS = re.compile(r"^(?:(?:jarvis|ei|ok|e ai)\s+)*|(?:\s+(?:jarvis|senhor|ai))+$")
_PEDIDO_PERM = r"(?:pedidos?|confirmac(?:ao|oes)|permiss(?:ao|oes)|aprovac(?:ao|oes))"
_ESPERANDO = r"(?:esperando|aguardando)"
_QUE_ESPERA = r"(?:aprovacao|confirmacao|permissao|resposta|eu aprovar)"
_STATUS_PENDENTES = re.compile(
    r"(?:(?:tem|ha|existe|existem)\s+)?(?:(?:algum|alguma|alguns|algumas)\s+)?"
    + _PEDIDO_PERM + r"\s+(?:pendentes?|na tela|" + _ESPERANDO + r"(?:\s+" + _QUE_ESPERA + r")?)"
    r"|(?:o que|(?:tem )?(?:alguma )?coisa) (?:(?:esta|ta|tem)\s+)?" + _ESPERANDO + r"\s+"
    + _QUE_ESPERA +
    r"|(?:quais|que) (?:pedidos|confirmacoes|permissoes|aprovacoes)"
    r"(?:\s+(?:estao|tem|ha))?\s+(?:pendentes|na tela|" + _ESPERANDO + r")")
_STATUS_USO = re.compile(
    r"quanto (?:do|de) (?:meu )?limite (?:do claude )?(?:eu )?(?:ja )?(?:usei|gastei)"
    r"|(?:qual (?:e )?)?(?:o )?(?:meu )?uso do claude"
    r"|quanto de tokens?(?: (?:eu )?(?:ja )?(?:usei|gastei|sobrou|resta|tenho))?"
    r"|quando (?:renova|reseta|volta) o (?:meu )?limite(?: do claude)?")


def pergunta_status(texto) -> str | None:
    """"pendentes" para "tem confirmação pendente?", "uso" para "quanto do limite eu
    usei?"; senão None. A fala inteira tem de ser a pergunta (só "jarvis"/"ei" nas
    bordas), sem acentos e sem pontuação: frases do roteador não casam."""
    if not isinstance(texto, str):
        return None
    t = _STATUS_PONTUACAO.sub(" ", _sem_acentos(texto))
    t = _STATUS_BORDAS.sub("", " ".join(t.split()))
    if _STATUS_PENDENTES.fullmatch(t):
        return "pendentes"
    if _STATUS_USO.fullmatch(t):
        return "uso"
    return None


# ---------------------------------------------------------------------------
# Troca de provedor de LLM por voz: "usa o Claude", "qual modelo você está usando?"
# ---------------------------------------------------------------------------

_LLM_NOMES = {
    "claude": r"(?:claude|claud|clode|cloud|claudio)",
    "gemini": r"(?:gemini|gemine|jemini|geminai)",
    "local": r"(?:(?:modelo )?local|qwen)",
}
_LLM_VERBO = (
    r"(?:usa|use|usar|troca|troque|trocar|muda|mude|mudar|volta|volte|voltar)"
    r"(?: (?:para|pra|pro|por|a|ao))?(?: (?:o|a))?(?: modelo)? "
)
_LLM_TROCA = tuple(
    (nome, re.compile(_LLM_VERBO + padrao)) for nome, padrao in _LLM_NOMES.items()
)
_LLM_QUAL = re.compile(
    r"(?:qual|que) (?:modelo|ia|inteligencia)(?: (?:e que )?(?:voce|tu))?"
    r"(?: (?:esta|ta))? (?:usando|usa)"
)


def pedido_llm(texto) -> str | None:
    """"claude", "gemini", "local", "qual" ou None. A fala inteira tem de ser o
    pedido (mesma limpeza de pergunta_status): frases comuns não casam."""
    if not isinstance(texto, str):
        return None
    t = _STATUS_PONTUACAO.sub(" ", _sem_acentos(texto))
    t = _STATUS_BORDAS.sub("", " ".join(t.split()))
    if _LLM_QUAL.fullmatch(t):
        return "qual"
    for nome, padrao in _LLM_TROCA:
        if padrao.fullmatch(t):
            return nome
    return None


# ---------------------------------------------------------------------------
# Pesquisa
# ---------------------------------------------------------------------------

_VERBOS_PESQUISA = ("pesquisar", "pesquisa", "pesquise", "procurar", "procura", "procure",
                    "buscar", "busca", "busque", "googlar", "googla", "googlea")
# Muletas aceitas antes do pedido ("tá, então pesquisa...", "jarvis, você pode buscar...").
_MULETAS = (r"(?:(?:jarvis|ei|ok|ta|tah|entao|beleza|bom|agora|e|tipo|por favor|pode"
            r"|voce pode|tu pode|consegue|da pra|da para)[\s,]+)*")
_FONTE = r"(?:no google|na internet|na web)"
_PESQUISA = re.compile(
    "^" + _MULETAS +
    r"(?:(?:" + "|".join(_VERBOS_PESQUISA) + r")\b"
    r"|(?:da|de|faz|faca|fazer) uma (?:pesquisa|pesquisada|busca|procurada)\b)[\s,]*"
    r"(?:(?:pra mim|para mim|ai|rapidinho)\b[\s,]*)*"
    r"(?:" + _FONTE + r"\b[\s,]*)?"
    r"(?:(?:sobre|por|pelo|pela|de|do|da)\s+)?(.*)$")
# "verifica quanto está o dólar no google": verbos de olhar só valem com a fonte dita.
_VERIFICA = re.compile(
    "^" + _MULETAS +
    r"(?:verifica|verifique|ve|veja|olha|olhe|confere|confira|consulta|consulte)\b"
    r"(?:[\s,]+(?:pra mim|para mim|ai)\b)*[\s,]*(.*?)[\s,]+" + _FONTE + r"\b(.*)$")
_SUFIXOS = re.compile(r"(?:[\s,]+(?:no google|na internet|na web|pra mim|por favor|jarvis))+$")
MAX_CONSULTA = 200


def consulta_pesquisa(texto: str) -> str | None:
    """'Jarvis, pesquisa no Google receita de pão.' -> 'receita de pão'; senão None.

    O casamento é feito sem acentos, mas a consulta sai do texto original (mesmo
    tamanho: a remoção de acentos de NFKD+combining preserva 1 caractere por letra).
    """
    original = texto.strip()
    base = _sem_acentos(original)
    if len(base) != len(original.lower()):
        base = original = original.lower()  # caracteres raros: casa sem tirar acentos
    m = _PESQUISA.match(base)
    if m:
        trechos = [(m.start(1), m.end(1))]
    else:
        m = _VERIFICA.match(base)
        if not m:
            return None
        trechos = [(m.start(1), m.end(1)), (m.start(2), m.end(2))]
    partes = []
    for ini, fim in trechos:
        resto = base[ini:fim]
        s = _SUFIXOS.search(resto)
        partes.append(original[ini:ini + (s.start() if s else len(resto))])
    consulta = " ".join(p.strip(" \t,.!?;:\"'") for p in partes).strip(" \t,.!?;:\"'")
    if not consulta:
        return None
    return consulta[:MAX_CONSULTA]


# ---------------------------------------------------------------------------
# Pedidos compostos: "pesquisa X e abre o meu github"
# ---------------------------------------------------------------------------

# Começos de pedido que justificam dividir a fala. Só divide antes de um destes: assim
# "pesquisa arroz e feijão" e "abre o chrome e o terminal" continuam uma parte só.
_ACAO_BASE = (r"(?:abre|abra|abrir|pesquisa|pesquise|pesquisar|procura|procure|procurar|busca|"
              r"busque|buscar|calcula|calcule|calcular|quanto e|quanto da|que horas|qual a hora|"
              r"me diz a hora|me diga a hora|quais sao as aulas|quais as aulas|qual a minha proxima|"
              r"qual minha proxima|o que eu tenho|"
              r"como esta o tempo|como ta o tempo|como e que esta o tempo|como e que ta o tempo|"
              r"como fica o tempo|vai chover|qual a temperatura|previsao do tempo|"
              r"qualidade do ar|como esta a fumaca|como ta a fumaca|como e que esta a fumaca|"
              r"como esta o ar|como ta o ar)\b")
_ACAO_MIDIA = (r"(?:pausa|pause|para de tocar|continua a musica|continue a musica|"
               r"continua o video|continua tocando|despausa|despause|volta a tocar|"
               r"proxima musica|pula essa|pula a musica|musica anterior|volta a musica|"
               r"o que esta tocando|o que ta tocando|que musica e essa|"
               r"toca|play|da play|da o play|"
               r"aumenta o volume da musica|aumenta a musica|diminui o volume da musica|"
               r"abaixa o volume da musica|abaixa a musica|muta a musica|desmuta a musica)\b")
_ACAO_LEMBRETE = (r"(?:timer de|cronometro de|temporizador de|coloca um timer|bota um timer|"
                  r"cria um timer|me lembra daqui|me lembra em|me lembra as|me lembra a|"
                  r"me lembra amanha|me lembra de|quais lembretes|cancela os lembretes|"
                  r"cancela todos os lembretes|cancela o timer)\b")
_ACAO = f"(?:{_ACAO_BASE}|{_ACAO_MIDIA}|{_ACAO_LEMBRETE})"
_PREFIXO_PARTE = r"(?:(?:jarvis|tambem|pode|por favor|ai)[\s,]+)*"
_DIVISOR = re.compile(r"(?:\s*[,;]\s*(?:e\s+)?|\s+e\s+)(?:(?:depois|tambem|ai|entao)[\s,]+)?"
                      r"(?=" + _PREFIXO_PARTE + _ACAO + ")")
_INICIO_MIDIA = re.compile(r"^" + _PREFIXO_PARTE + _ACAO_MIDIA)
MAX_PARTES = 4
_SO_MULETA = frozenset({"jarvis", "ta", "tah", "beleza", "ok", "ei", "entao", "bom", "certo",
                        "pode", "por", "favor", "e", "ai", "agora", "fala"})


def dividir_pedidos(texto: str) -> list[str]:
    """'Pesquisa o campeão do brasileirão e abre o meu GitHub, por favor' ->
    ['Pesquisa o campeão do brasileirão', 'abre o meu GitHub, por favor'].

    Divide em " e ", vírgula ou ";" só quando o trecho seguinte começa um pedido
    (_ACAO). Sem divisão, devolve [texto]. No máximo MAX_PARTES partes (o resto fica
    na última).
    """
    original = texto.strip()
    base = _sem_acentos(original)
    if len(base) != len(original.lower()):
        base = original = original.lower()  # caracteres raros: divide sem tirar acentos
    partes, ini = [], 0
    for m in _DIVISOR.finditer(base):
        if len(partes) == MAX_PARTES - 1:
            break
        # Não divide uma pesquisa antes de verbo de mídia ("pesquisa como pausa e despausa").
        if (_INICIO_MIDIA.match(base[m.end():])
                and consulta_pesquisa(original[ini:m.start()]) is not None):
            continue
        partes.append(original[ini:m.start()])
        ini = m.end()
    partes.append(original[ini:])
    # "Jarvis, pesquisa..." / "Tá, abre...": um começo só de vocativo ou muleta não é
    # pedido; vai junto com o seguinte.
    juntas: list[str] = []
    pendente = ""
    for p in partes:
        p = p.strip(" \t,;.")
        if not p:
            continue
        if set(_sem_acentos(p).replace(",", " ").split()) <= _SO_MULETA:
            pendente = f"{pendente} {p}".strip()
            continue
        juntas.append(f"{pendente}, {p}" if pendente else p)
        pendente = ""
    # "Abre, abre o GitHub" / "Jarvis, abre, abre o GitHub": trecho que, sem muletas e
    # vocativos, é só o verbo do trecho seguinte (gagueira do STT).
    def _sem_muleta(t: str) -> list[str]:
        return [w for w in _sem_acentos(t).replace(",", " ").replace(".", " ").split()
                if w not in _SO_MULETA]
    juntas = [p for i, p in enumerate(juntas)
              if not (i + 1 < len(juntas) and len(_sem_muleta(p)) == 1
                      and _sem_muleta(juntas[i + 1])[0:1] == _sem_muleta(p))]
    if pendente and juntas:
        juntas[-1] = f"{juntas[-1]}, {pendente}"
    return juntas or [original]


@lru_cache(maxsize=8)
def _regex_sites(aliases: tuple[str, ...]) -> tuple[re.Pattern[str], re.Pattern[str]]:
    alternativas = "|".join(
        r"\s+".join(re.escape(p) for p in alias.split())
        for alias in aliases
    )
    return (
        re.compile(rf"[\s,]+(?:no|na)\s+({alternativas})[\s,.!?;:]*$"),
        re.compile(rf"^(?:no|na|do|da)\s+({alternativas})[\s,]+(.+)$"),
    )


def separar_site(cfg: dict, consulta: str) -> tuple[str | None, str]:
    """'lofi no YouTube' ou 'no YouTube lofi' -> ('youtube', 'lofi').

    Reconhece 'no/na <nome>' no fim ou 'no/na/do/da <nome>' no começo, sem acento e sem
    diferenciar maiúsculas. Se não houver site ou se só restar vazio, devolve (None, consulta).
    """
    sites = cfg.get("pesquisa", {}).get("sites")
    if not isinstance(sites, dict) or not sites:
        return None, consulta
    mapa: dict[str, str] = {}
    for chave, dados in sites.items():
        if not isinstance(dados, dict):
            continue
        nomes = dados.get("nomes")
        if not isinstance(nomes, list):
            continue
        for nome in nomes:
            if isinstance(nome, str):
                norm = " ".join(_sem_acentos(nome).split())
                if not norm:
                    continue
                if norm in mapa and mapa[norm] != chave:
                    raise ValueError(
                        f"nome de site {nome!r} usado em dois sites ({mapa[norm]} e {chave})"
                    )
                mapa[norm] = chave
    if not mapa:
        return None, consulta
    original = consulta.strip()
    if not original:
        return None, consulta
    base = _sem_acentos(original)
    if len(base) != len(original.lower()):
        base = original = original.lower()
    fim_re, ini_re = _regex_sites(tuple(sorted(mapa, key=len, reverse=True)))
    pontas = " \t,.!?;:\"'"
    fim = fim_re.search(base)
    if fim:
        resto = original[:fim.start()].strip(pontas)
        if resto:
            return mapa[" ".join(fim.group(1).split())], resto
    ini = ini_re.match(base)
    if ini:
        resto = original[ini.start(2):].strip(pontas)
        if resto:
            return mapa[" ".join(ini.group(1).split())], resto
    return None, consulta


def _validar_pesquisa(secao: str, argv: object, url: str) -> tuple[tuple[str, ...], str, bool]:
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
        raise ValueError(f"{secao} cmd precisa ser uma lista de textos não vazios")
    partes = urlsplit(url)
    if (partes.scheme != "https" or not partes.netloc
            or "{consulta}" in partes.netloc or url.count("{consulta}") != 1):
        raise ValueError(f'{secao} url precisa começar com https:// e ter um "{{consulta}}"')
    return tuple(argv), url, "{consulta}" in partes.query


def comando_pesquisa(cfg: dict, consulta: str) -> Comando:
    """Comando com o argv de [pesquisa] (ou [pesquisa.sites.<site>]) + URL codificada."""
    p = cfg.get("pesquisa", {})
    site, termo = separar_site(cfg, consulta)
    if site is not None:
        s = p["sites"][site]
        argv, url, em_query = _validar_pesquisa(
            f"[pesquisa.sites.{site}]", s.get("cmd", p.get("cmd", ["xdg-open"])), str(s.get("url", ""))
        )
        nomes = s.get("nomes")
        rotulo = next((n.strip() for n in nomes if isinstance(n, str) and n.strip()), site) if isinstance(nomes, list) else site
        resposta = str(s.get("resposta", f"Pesquisando {{consulta}} no {rotulo}, senhor."))
    else:
        argv, url, em_query = _validar_pesquisa(
            "[pesquisa]", p.get("cmd", ["xdg-open"]), str(p.get("url", ""))
        )
        resposta = str(p.get("resposta", "Pesquisando {consulta}, senhor."))
    codificada = quote_plus(termo) if em_query else quote(termo, safe="")
    return Comando("pesquisa", (*argv, url.replace("{consulta}", codificada)),
                   resposta.replace("{consulta}", termo))
