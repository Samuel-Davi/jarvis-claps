"""Lógica do modo sessão do jarvis-claps (sem áudio, testável sem microfone).

- normalizar(): texto para comparação (minúsculas, sem acentos e pontuação).
- FiltroTranscricao: recusa transcrições vazias, curtas, repetitivas ou
  alucinações conhecidas do Whisper.
- Comandos locais: frases fixas -> argv definido no config (sem shell; nada
  da fala ou do modelo entra no comando).
- tokens(): forma canônica usada para comparar a fala com as frases do config
  (as duas passam pela mesma função).
- Memoria: histórico limitado enviado ao /v1/chat/completions.
- saudacao() / eh_encerramento().
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


# Palavras que não identificam assunto (já normalizadas). Usadas pela busca da memória
# (memoria_fatos) e pelo RAG (rag_fts, que acrescenta as suas).
STOPWORDS = frozenset({
    "o", "a", "os", "as", "um", "uma", "uns", "umas", "de", "do", "da", "dos", "das",
    "em", "no", "na", "nos", "nas", "por", "para", "pra", "com", "sem", "sobre",
    "que", "qual", "quais", "como", "onde", "quando", "quem", "porque",
    "eu", "voce", "vc", "me", "meu", "minha", "meus", "minhas", "seu", "sua",
    "e", "ou", "mas", "se", "nao", "sim", "esta", "ta", "estao", "tem", "tinha",
    "foi", "ser", "sao", "era", "jarvis",
})


def normalizar(texto: str) -> str:
    """'Abrir o VS Code!' -> 'abrir o vs code'."""
    s = unicodedata.normalize("NFKD", texto.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# Formas do verbo -> forma canônica ("abre o chrome" e "abrir o chrome" ficam iguais).
_VERBOS = {
    "abre": "abrir", "abra": "abrir", "abrir": "abrir",
    "encerra": "encerrar", "encerre": "encerrar", "encerrar": "encerrar",
    "fecha": "fechar", "feche": "fechar", "fechar": "fechar",
}
# Artigos, preposições e possessivos ignorados nos dois lados ("projeto de jarvis" =
# "projeto do jarvis"). "para", "pare" e "parar" ficam de fora de propósito: "para"
# também é o verbo parar ("pode parar", "para, jarvis").
_IGNORADAS = frozenset({"o", "a", "os", "as", "um", "uma", "do", "da", "dos", "das", "de",
                        "no", "na", "meu", "minha", "meus", "minhas"})
# Únicas palavras aceitas antes/depois da frase de um comando (lista fechada).
_EXTRAS = (("por", "favor"), ("pra", "mim"), ("jarvis",), ("pode",), ("agora",),
           ("tambem",), ("senhor",), ("ei",), ("ok",),
           # muletas de começo de frase ("Tá, abre o Disney Plus", "Beleza, abre o terminal")
           ("ta",), ("beleza",), ("entao",), ("bom",), ("certo",))
# Só depois de uma frase de encerramento: "por hoje é só, Jarvis, obrigado".
_AGRADECIMENTOS = (("obrigado",), ("obrigada",), ("brigado",), ("valeu",))
_NEGACOES = frozenset({"nao", "nunca", "nem"})
# Antes de uma frase de encerramento, indicam pergunta ("como encerrar?"), não pedido.
_PERGUNTAS = frozenset({"como", "quando", "porque", "qual", "onde", "sera"})


def tokens(texto: str) -> tuple[str, ...]:
    """'Abra o projeto de Jarvis!' -> ('abrir', 'projeto', 'jarvis')."""
    return tuple(_VERBOS.get(p, p) for p in normalizar(texto).split() if p not in _IGNORADAS)


def _so_extras(toks: tuple[str, ...], extras: tuple = _EXTRAS) -> bool:
    """True se `toks` é só uma sequência de itens de `extras` (ou vazio)."""
    i = 0
    while i < len(toks):
        for extra in extras:
            if toks[i:i + len(extra)] == extra:
                i += len(extra)
                break
        else:
            return False
    return True


def _posicoes(toks: tuple[str, ...], frase: tuple[str, ...]) -> list[int]:
    """Índices em que `frase` aparece inteira e contígua em `toks`."""
    n = len(frase)
    return [i for i in range(len(toks) - n + 1) if toks[i:i + n] == frase]


# ---------------------------------------------------------------------------
# Filtro de transcrições
# ---------------------------------------------------------------------------

# Frases que o Whisper costuma "ouvir" em silêncio/ruído (vêm de legendas de vídeo).
ALUCINACOES_PADRAO = (
    "legendas pela comunidade amara org",
    "obrigado por assistir",
    "obrigada por assistir",
    "inscreva se no canal",
    "se inscreva no canal",
    "legendado por",
    "transcricao e legendas",
)


# Hesitações que o Whisper transcreve sozinhas ("Ahm...", "Hum."): não são pedido.
_MULETAS = frozenset({"ah", "ahh", "ahm", "ahn", "eh", "ehh", "e", "hm", "hmm", "hum", "humm",
                      "uh", "uhm", "um", "tipo", "entao"})


def _fora_do_latino(texto: str) -> bool:
    return any(c.isalpha() and not unicodedata.name(c, "").startswith("LATIN") for c in texto)


class FiltroTranscricao:
    def __init__(self, cfg: dict):
        f = cfg.get("filtro", {})
        self.min_caracteres = int(f.get("min_caracteres", 3))
        self.max_repeticoes = int(f.get("max_repeticoes", 4))
        self.min_conf_idioma = float(f.get("min_confianca_idioma", 0.5))
        self.min_logprob = float(f.get("min_logprob", -0.8))
        self.alucinacoes = [normalizar(a) for a in f.get("alucinacoes", ALUCINACOES_PADRAO)]
        self.idioma_forcado = bool(cfg.get("stt", {}).get("idioma", cfg["servidor"].get("idioma", "")))

    def avaliar(self, resultado: dict) -> str | None:
        """Motivo da recusa, ou None se a transcrição for aceita."""
        texto = (resultado.get("text") or "").strip()
        norm = normalizar(texto)
        if not norm:
            return "vazio ou só pontuação/símbolos"
        if len(norm.replace(" ", "")) < self.min_caracteres:
            return f"curto demais ({texto!r})"
        if set(norm.split()) <= _MULETAS:
            return f"só muleta ({texto!r})"
        for a in self.alucinacoes:
            if norm == a or (len(a) >= 12 and a in norm):
                return f"alucinação conhecida ({a!r})"
        palavras = norm.split()
        seguidas = maior = 1
        for anterior, atual in zip(palavras, palavras[1:]):
            seguidas = seguidas + 1 if atual == anterior else 1
            maior = max(maior, seguidas)
        if maior >= self.max_repeticoes:
            return f"palavra repetida {maior}x seguidas"
        # O `confidence` da rota é a probabilidade do idioma detectado
        # (faster_whisper.py: info.language_probability); com idioma forçado vale 1,0.
        if not self.idioma_forcado:
            conf = resultado.get("confidence")
            if conf is not None and conf < self.min_conf_idioma:
                return f"idioma detectado com confiança baixa ({conf:.2f})"
            if resultado.get("language") not in (None, "pt"):
                return f"idioma detectado: {resultado.get('language')}"
        return None

    def incerta(self, resultado: dict) -> bool:
        """Texto transcrito com confiança baixa (só o STT local mede): é fala, mas o
        Whisper chutou ("Xem xong"). Melhor pedir para repetir do que mandar ao LLM."""
        lp = resultado.get("logprob")
        if lp is not None and lp < self.min_logprob:
            return True
        # Com o idioma fixo, letra fora do alfabeto latino ("Tá bom, 모르겠어") é chute.
        return self.idioma_forcado and _fora_do_latino(resultado.get("text") or "")


# ---------------------------------------------------------------------------
# Comandos locais (lista fixa)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Comando:
    nome: str
    argv: tuple[str, ...]
    resposta: str
    fechar: bool = False


_ESCOPOS_LOCK = threading.Lock()
_ESCOPOS: dict[str, list[str]] = {}
_CONTADOR_ESCOPO = 0


def limpar_escopos() -> None:
    """Zera o registro em memória de escopos abertos (útil em testes)."""
    global _CONTADOR_ESCOPO
    with _ESCOPOS_LOCK:
        _ESCOPOS.clear()
        _CONTADOR_ESCOPO = 0


def _nome_unidade(nome: str) -> str:
    limpo = re.sub(r"[^a-zA-Z0-9_-]+", "-", normalizar(nome)).strip("-")
    return limpo or "app"


def em_servico() -> bool:
    """True quando rodando como serviço systemd com `systemctl` disponível."""
    return bool(os.environ.get("INVOCATION_ID")) and shutil.which("systemctl") is not None


def _expandir_home(arg: str) -> str:
    """'~' e '~/...' -> pasta pessoal. Só para o cmd do config, nunca para o texto falado."""
    return os.path.expanduser(arg) if arg == "~" or arg.startswith("~/") else arg


def carregar_comandos(cfg: dict) -> dict[tuple[str, ...], Comando]:
    """[comandos.<nome>] frases = [...], cmd = [...], resposta = "..." -> {tokens(frase): Comando}."""
    por_frase: dict[tuple[str, ...], Comando] = {}
    for nome, c in cfg.get("comandos", {}).items():
        if not isinstance(c, dict):
            raise ValueError(f"[comandos.{nome}] precisa ser uma tabela com frases e cmd")
        frases, argv = c.get("frases"), c.get("cmd")
        if not isinstance(frases, list) or not frases or not all(isinstance(f, str) for f in frases):
            raise ValueError(f"[comandos.{nome}] frases precisa ser uma lista de textos")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
            raise ValueError(f"[comandos.{nome}] cmd precisa ser uma lista de textos não vazios")
        fechar = c.get("fechar", False)
        if not isinstance(fechar, bool):
            raise ValueError(f"[comandos.{nome}] fechar precisa ser true ou false")
        cmd = Comando(nome, tuple(_expandir_home(a) for a in argv),
                      str(c.get("resposta", "Pronto, senhor.")), fechar=fechar)
        for frase in frases:
            chave = tokens(frase)
            if not chave or _so_extras(chave):
                raise ValueError(f"[comandos.{nome}] frase {frase!r} não tem palavras próprias")
            if chave in por_frase and por_frase[chave] != cmd:
                raise ValueError(f"frase {frase!r} usada em dois comandos")
            por_frase[chave] = cmd
    return por_frase


def achar_comando(comandos: dict[tuple[str, ...], Comando], texto: str) -> Comando | None:
    """A frase do comando inteira, com só palavras de _EXTRAS nas pontas.

    'jarvis abre o chrome pra mim' dispara; 'não abre o chrome' e 'abre o chrome e o
    terminal' não. Se mais de uma frase casar, vale a mais longa.
    """
    toks = tokens(texto)
    for frase in sorted(comandos, key=len, reverse=True):
        for i in _posicoes(toks, frase):
            antes, depois = toks[:i], toks[i + len(frase):]
            if not _NEGACOES & set(antes) and _so_extras(antes) and _so_extras(depois):
                return comandos[frase]
    return None


def pedido_fechar(comandos: dict[tuple[str, ...], Comando], texto: str) -> Comando | None:
    """Usa as frases de abrir de `comandos` trocando 'abrir' por 'fechar'.

    'fecha o VS Code' -> Comando('vscode', ...). Negação bloqueia; 'encerra' fica de fora
    para não confundir com o encerramento da sessão.
    """
    toks = tokens(texto)
    if not toks or _NEGACOES & set(toks):
        return None
    candidatos: dict[tuple[str, ...], Comando] = {}
    for frase, cmd in comandos.items():
        if len(frase) >= 2 and frase[0] == "abrir":
            candidatos[("fechar", *frase[1:])] = cmd
            if url_comando(cmd) is not None:
                candidatos[("fechar", "aba", *frase[1:])] = cmd
    for frase in sorted(candidatos, key=len, reverse=True):
        for i in _posicoes(toks, frase):
            antes, depois = toks[:i], toks[i + len(frase):]
            if _so_extras(antes) and _so_extras(depois):
                return candidatos[frase]
    return None


def rotulo_comando(cmd: Comando) -> str:
    """'Abrindo o VS Code, senhor.' -> 'o VS Code'; senão `cmd.nome`."""
    m = re.match(r"\s*abrindo\s+(.+?)(?:\s*,\s*senhor)?[.!]*\s*$", cmd.resposta, re.IGNORECASE)
    return m.group(1) if m else cmd.nome


_ABRIDORES_URL = frozenset({
    "xdg-open", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
})


def url_comando(cmd: Comando) -> str | None:
    """Se `cmd` abre uma URL http(s) no navegador (ex.: `xdg-open https://...`), devolve a URL."""
    if len(cmd.argv) != 2:
        return None
    if Path(cmd.argv[0]).name not in _ABRIDORES_URL:
        return None
    u = cmd.argv[1].strip()
    if not u or any(ord(c) < 32 or c.isspace() for c in u):
        return None
    partes = urlsplit(u)
    if partes.scheme in ("http", "https") and partes.netloc:
        return u
    return None


_FRASES_FECHAR_ABA: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("fechar", "todas", "abas", "que", "voce", "abriu"), "_todas", "as abas que eu abri"),
    (("fechar", "abas", "que", "voce", "abriu"), "_todas", "as abas que eu abri"),
    (("fechar", "todas", "abas"), "_todas", "as abas que eu abri"),
    (("fechar", "abas"), "_todas", "as abas que eu abri"),
    (("fechar", "aba", "que", "voce", "abriu"), "_ultima", "a última aba"),
    (("fechar", "ultima", "aba"), "_ultima", "a última aba"),
    (("fechar", "essa", "aba"), "_ultima", "a última aba"),
    (("fechar", "esta", "aba"), "_ultima", "a última aba"),
    (("fechar", "aba", "pesquisa"), "pesquisa", "a pesquisa"),
    (("fechar", "essa", "pesquisa"), "pesquisa", "a pesquisa"),
    (("fechar", "esta", "pesquisa"), "pesquisa", "a pesquisa"),
    (("fechar", "pesquisa"), "pesquisa", "a pesquisa"),
    (("fechar", "aba", "youtube", "music"), "youtube_music", "o YouTube Music"),
    (("fechar", "youtube", "music"), "youtube_music", "o YouTube Music"),
    (("fechar", "aba", "yt", "music"), "youtube_music", "o YouTube Music"),
    (("fechar", "yt", "music"), "youtube_music", "o YouTube Music"),
    (("fechar", "aba", "musica"), "youtube_music", "o YouTube Music"),
    (("fechar", "aba"), "_ultima", "a última aba"),
)


def pedido_fechar_aba(texto: str) -> tuple[str, str] | None:
    """Reconhece pedidos genéricos de fechar aba aberta pelo Jarvis no Chrome.

    Devolve `(chave, rotulo)` (ex.: `('_ultima', 'a última aba')`, `('pesquisa', 'a pesquisa')`,
    `('youtube_music', 'o YouTube Music')`, `('_todas', 'as abas que eu abri')`), ou None.
    """
    if texto.rstrip().endswith("?"):
        return None
    toks = tokens(texto)
    if not toks or _NEGACOES & set(toks) or _PERGUNTAS & set(toks):
        return None
    for frase, chave, rotulo in _FRASES_FECHAR_ABA:
        for i in _posicoes(toks, frase):
            antes, depois = toks[:i], toks[i + len(frase):]
            if _so_extras(antes) and _so_extras(depois):
                return chave, rotulo
    return None


_ABRIR_VARIOS = re.compile(r"^(?:(?:jarvis|ei|ok|ta|beleza|entao|pode|por favor)\s+)*"
                           r"(abre|abra|abrir)\s+(.+)$")


def expandir_abrir(comandos: dict[tuple[str, ...], Comando], texto: str) -> list[str]:
    """'Abre o Chrome e o terminal' -> ['abre o chrome', 'abre o terminal'], se CADA
    item for um comando conhecido; senão [texto]. (O verbo vale para todos os itens.)"""
    # Como normalizar(), mas mantendo as vírgulas (separam os itens).
    s = unicodedata.normalize("NFKD", texto.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"\s+", " ", re.sub(r"[^\w\s,]", " ", s)).strip()
    m = _ABRIR_VARIOS.match(re.sub(r"^(?:\w+\s*,\s*)+(?=abr)", "", s))
    if not m:
        return [texto]
    itens = [i.strip() for i in re.split(r"\s+e\s+|\s*,\s*", m.group(2)) if i.strip()]
    if len(itens) < 2:
        return [texto]
    partes = [f"{m.group(1)} {i}" for i in itens]
    if all(achar_comando(comandos, p) is not None for p in partes):
        return partes
    return [texto]


def executar_comando(cmd: Comando) -> None:
    """Executa o argv fixo do config, sem shell. Herda DISPLAY/WAYLAND_DISPLAY do terminal."""
    global _CONTADOR_ESCOPO
    exe = shutil.which(cmd.argv[0])
    if exe is None:
        raise RuntimeError(f"programa não encontrado no PATH: {cmd.argv[0]}")
    argv = [exe, *cmd.argv[1:]]
    unit: str | None = None
    # Como serviço systemd: escopo próprio, para "systemctl --user stop jarvis-claps"
    # não fechar junto o programa aberto por voz. Com `fechar = true`, ganha nome fixo.
    if os.environ.get("INVOCATION_ID") and shutil.which("systemd-run"):
        if cmd.fechar:
            with _ESCOPOS_LOCK:
                _CONTADOR_ESCOPO += 1
                unit = f"jarvis-app-{_nome_unidade(cmd.nome)}-{time.time_ns()}-{_CONTADOR_ESCOPO}"
            argv = ["systemd-run", "--user", "--scope", "--quiet", "--collect",
                    f"--unit={unit}", "--", *argv]
        else:
            argv = ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--", *argv]
    # Sessão própria: o programa sobrevive ao Ctrl+C e ao fim do jarvis-claps.
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    if unit is not None:
        with _ESCOPOS_LOCK:
            _ESCOPOS.setdefault(cmd.nome, []).append(unit)


def escopos_ativos(nome: str) -> list[str]:
    """Escopos registrados para `nome` ainda ativos segundo `systemctl --user is-active`."""
    with _ESCOPOS_LOCK:
        unidades = list(_ESCOPOS.get(nome, ()))
    if not unidades:
        return []
    systemctl = shutil.which("systemctl")
    if systemctl is None:
        return []
    ativos: list[str] = []
    inativos: set[str] = set()
    for unit in unidades:
        try:
            r = subprocess.run(
                [systemctl, "--user", "is-active", f"{unit}.scope"],
                capture_output=True, text=True, timeout=2, check=False,
            )
            estado = (r.stdout or "").strip()
            if r.returncode == 0 or estado == "activating":
                ativos.append(unit)
            elif estado != "deactivating":
                inativos.add(unit)
        except (OSError, subprocess.SubprocessError):
            # Erro transitório/timeout: mantém no registro para não perder o controle do app.
            pass
    if inativos:
        with _ESCOPOS_LOCK:
            atuais = [u for u in _ESCOPOS.get(nome, ()) if u not in inativos]
            if atuais:
                _ESCOPOS[nome] = atuais
            else:
                _ESCOPOS.pop(nome, None)
    return ativos


def fechar_escopos(nome: str) -> bool:
    """Envia `systemctl --user stop --no-block <unit>.scope` para os escopos ativos de `nome`.

    Não remove a unidade do registro na hora: como `--no-block` só enfileira a parada,
    `escopos_ativos` faz a limpeza quando o systemd confirmar que o escopo ficou inativo.
    """
    ativos = escopos_ativos(nome)
    if not ativos:
        return False
    systemctl = shutil.which("systemctl")
    if systemctl is None:
        return False
    fechou = False
    for unit in ativos:
        try:
            r = subprocess.run(
                [systemctl, "--user", "stop", "--no-block", f"{unit}.scope"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            if r.returncode == 0:
                fechou = True
        except (OSError, subprocess.SubprocessError):
            pass
    return fechou


# ---------------------------------------------------------------------------
# Memória da sessão, saudação e encerramento
# ---------------------------------------------------------------------------

class Memoria:
    """System prompt + as últimas `max_trocas` perguntas/respostas da sessão."""

    def __init__(self, system_prompt: str, max_trocas: int = 10):
        self.system = system_prompt.strip()
        self.max_trocas = max(0, int(max_trocas))
        self.trocas: list[tuple[str, str]] = []

    def mensagens(self, texto_usuario: str, envio: str | None = None) -> list[dict]:
        """`envio` substitui o texto da última mensagem só neste envio (ex.: com a data);
        o histórico guarda o texto puro, via registrar()."""
        msgs = [{"role": "system", "content": self.system}] if self.system else []
        for pergunta, resposta in self.trocas[-self.max_trocas:] if self.max_trocas else []:
            msgs.append({"role": "user", "content": pergunta})
            msgs.append({"role": "assistant", "content": resposta})
        msgs.append({"role": "user", "content": texto_usuario if envio is None else envio})
        return msgs

    def registrar(self, pergunta: str, resposta: str) -> None:
        self.trocas.append((pergunta, resposta))
        if self.max_trocas:
            del self.trocas[: -self.max_trocas]
        else:
            self.trocas.clear()


def saudacao(cfg: dict, agora: datetime | None = None) -> str:
    """Frase fixa por horário (não chama o LLM): manhã 5–12 h, tarde 12–18 h, noite 18–5 h."""
    s = cfg.get("sessao", {})
    hora = (agora or agora_no_fuso(cfg.get("servidor", {}).get("fuso", ""))).hour
    if 5 <= hora < 12:
        return s.get("saudacao_manha", "Bom dia, senhor. Em que posso ajudar?")
    if 12 <= hora < 18:
        return s.get("saudacao_tarde", "Boa tarde, senhor. Em que posso ajudar?")
    return s.get("saudacao_noite", "Boa noite, senhor. Em que posso ajudar?")


FRASES_ENCERRAR_PADRAO = ("encerrar", "encerrar sessão", "pode encerrar", "pode parar", "tchau",
                          "até logo", "até mais", "valeu jarvis", "obrigado jarvis")
PALAVRAS_DESPERTAR_PADRAO = ("jarvis", "jarves", "djarvis")
FRASES_DESARMAR_PADRAO = ("volta para palmas", "volta pra palmas", "voltar para palmas",
                          "voltar pra palmas", "modo palmas", "modo espera")
_PREFIXOS_DESPERTAR = frozenset({"ei", "ok", "oi"})


_PARAR = frozenset({"para", "pare", "chega", "silencio", "espera", "pera", "perai",
                    "cala boca", "cala a boca", "para por favor", "espera ai"})


def eh_parar(texto: str) -> bool:
    """'Para!', 'Jarvis, chega', 'Espera aí': só calar e voltar a ouvir (sem resposta).
    "Pode parar" encerra a sessão (eh_encerramento é conferido antes)."""
    palavras = [p for p in normalizar(texto).split() if p not in ("jarvis", "ok", "ei", "ta")]
    return " ".join(palavras) in _PARAR


# "Pode repetir?": repete a última fala do Jarvis igual, sem o LLM (que reescreveria).
_REPETIR = frozenset({"repete", "repetir", "repita", "repete isso", "repete ai", "repita isso",
                      "fala de novo", "diz de novo", "fala outra vez", "diz outra vez",
                      "de novo", "o que voce disse", "o que voce falou", "nao ouvi"})


def eh_repetir(texto: str) -> bool:
    """'Pode repetir, por favor?', 'Jarvis, repete aí': a frase inteira é o pedido."""
    t = " " + normalizar(texto) + " "
    for extra in (" jarvis ", " ok ", " ei ", " ta ", " pode ", " por favor ", " senhor ",
                  " pra mim ", " voce ", " poderia ", " consegue ", " me "):
        t = t.replace(extra, " ")
    t = re.sub(r"\s+", " ", t).strip()
    return t in _REPETIR or normalizar(texto) in _REPETIR


# F3: o LLM respondeu em texto (sem tool_calls) como se tivesse feito algo. Cada frase é
# vista em duas formas: palavras normalizadas (sem acento) para casar, e minúsculas COM acento
# para o contexto ("é" verbo != "e" conjunção).
_PARTICIPIOS = (r"ativad|desativad|pausad|bloquead|ligad|desligad|conectad|desconectad|"
                r"retomad|aumentad|diminuid|silenciad")
_ACAO_FEITA = re.compile(
    rf"\b(?:(?:foi|foram) (?:{_PARTICIPIOS}|fechad|abert)[oa]s?|(?:{_PARTICIPIOS})[oa]s?|"
    r"pausando|desligando|reiniciando|tocando (?:\w+ ){0,3}agora|comando ativado|"
    r"lembrete (?:criado|marcado|salvo|anotado)|vou te lembrar|anotei|agendei|marquei|"
    r"pesquisa feita|"
    r"(?:ativei|desativei|liguei|desliguei|pausei|retomei|abri|fechei|bloqueei|conectei|"
    r"desconectei|aumentei|abaixei|baixei|coloquei|silenciei|reiniciei|deixei o volume)|"
    r"vou (?:abrir|fechar|pausar|tocar|ligar|desligar|ativar|desativar|colocar|aumentar|"
    r"baixar))\b")
# Começo de frase: "Abrindo o player", "Pesquisando Paris" (não "Pesquisando rapidamente:"),
# "Feito,", "Pronto!". "Fechando o ano, ..." também casa (falso positivo aceito).
_INICIO_ACAO = re.compile(
    r"^(?:(?:certo|ok|senhor) )*(?:(?:abrindo|fechando) (?:o|a|os|as|um|uma|no|na|nos|nas|seu|sua)\b|"
    r"pesquisando (?!\w+mente\b)\w+)")
_FEITO = re.compile(r"^\W*(?:feito|pronto|tudo pronto)\s*(?:[,.!]|$)")
# Antes da ação, na mesma frase, indicam explicação ("o modo avião deixa o celular desligado",
# "quando a tela fica bloqueada", "o Bluetooth precisa estar ligado", "deixe ligado").
_EXPLICATIVO = frozenset({"deixa", "deixam", "fica", "ficam", "quando", "é", "está", "estão",
                          "estar", "deixe", "deixar", "precisa", "precisam", "mantenha",
                          "manter", "ser", "seja", "são"})
# Logo depois do particípio: passiva com agente ("foi bloqueada pelo banco") ou "ligado ao PSG".
_AGENTE = frozenset({"pelo", "pela", "pelos", "pelas", "ao", "aos", "à", "às"})
_E_PARTICIPIO = re.compile(rf"(?:{_PARTICIPIOS}|fechad|abert)[oa]s?$")
_COPULAS = frozenset({"foi", "foram", "é", "está", "estava", "ficou"})


def _frase_afirma(frase: str) -> bool:
    pares = [(w, normalizar(w)) for w in re.findall(r"\w+", frase.lower())]
    pares = [(a, n) for a, n in pares if n]
    if not pares:
        return False
    acc = [a for a, _ in pares]
    joined = " ".join(n for _, n in pares)
    if _FEITO.match(frase.lower()) or _INICIO_ACAO.match(joined):
        return True
    for m in _ACAO_FEITA.finditer(joined):
        i = joined.count(" ", 0, m.start())
        j = i + len(m.group().split())
        antes = acc[:i]
        if _EXPLICATIVO & set(antes):
            continue
        if antes[-1:] == ["não"] or (len(antes) >= 2 and antes[-2] == "não"
                                     and antes[-1] in _COPULAS):
            continue
        if acc[j:j + 1] and acc[j] in _AGENTE and _E_PARTICIPIO.search(m.group()):
            continue
        return True
    return False


def afirma_acao(texto: str) -> bool:
    """True se a resposta do LLM afirma ter feito (ou estar fazendo) uma ação."""
    return any(_frase_afirma(f) for f in re.split(r"(?<=[.!?…])\s+", texto))


_FIM_DE_FRASE = re.compile(r"(?<=[.!?…])\s+")


def encurtar_resposta(texto: str, max_frases: int = 2) -> str:
    """As primeiras `max_frases` frases do LLM (0 = sem corte). Uma frase final cortada
    pelo max_tokens (sem pontuação) sai se sobrar pelo menos uma frase completa."""
    texto = re.sub(r"\s+", " ", texto).strip()
    # O modelo às vezes repete o "[Agora é ...]" da mensagem do usuário no começo.
    texto = re.sub(r"^(?:\[[^\]]{0,120}\]\s*)+", "", texto)
    if texto[:1].islower():
        texto = texto[0].upper() + texto[1:]
    if max_frases <= 0 or not texto:
        return texto
    frases = _FIM_DE_FRASE.split(texto)
    if len(frases) > 1 and not re.search(r"[.!?…]$", frases[-1]):
        frases = frases[:-1]  # truncada no meio
    return " ".join(frases[:max_frases])


def eh_encerramento(cfg: dict, texto: str) -> bool:
    """Uma frase de [sessao] frases_encerrar no FIM do texto (depois dela, só _EXTRAS
    e agradecimentos: "por hoje é só, Jarvis, obrigado").

    Antes dela pode vir qualquer coisa ("beleza, tchau"), exceto negação ("não
    encerra") ou palavra de pergunta ("como encerrar"); texto terminado em "?" não
    encerra. "valeu jarvis" é comparado com o "jarvis" (não é tirado como vocativo).
    """
    if texto.rstrip().endswith("?"):
        return False
    toks = tokens(texto)
    for f in cfg.get("sessao", {}).get("frases_encerrar", FRASES_ENCERRAR_PADRAO):
        frase = tokens(f)
        for i in _posicoes(toks, frase) if frase else []:
            antes = set(toks[:i])
            depois = toks[i + len(frase):]
            if _so_extras(depois, _EXTRAS + _AGRADECIMENTOS) and not antes & (_NEGACOES | _PERGUNTAS):
                return True
    return False


def eh_despertar(cfg: dict, texto: str) -> str | None:
    """Se `texto` começa pela palavra de despertar (após 'ei'/'ok'/'oi' opcionais),
    devolve o resto do pedido ("" se só chamou), preservando acentos/pontuação; senão None.

    Não usa `tokens()`, de propósito: artigos como "o" ("o jarvis é legal") não são
    ignorados, então a fala sobre o Jarvis não dispara o despertar.
    """
    d = cfg.get("despertar", {})
    palavras = {normalizar(p) for p in d.get("palavras", PALAVRAS_DESPERTAR_PADRAO) if normalizar(p)}
    if not palavras:
        return None
    itens = [(normalizar(m.group(0)), m.end()) for m in re.finditer(r"[^\W_]+", texto)]
    i = 0
    while i < len(itens) and itens[i][0] in _PREFIXOS_DESPERTAR:
        if i + 1 < len(itens) and f"{itens[i][0]} {itens[i + 1][0]}" in palavras:
            return texto[itens[i + 1][1]:].lstrip(" \t,.:;!?-—").strip()
        i += 1
    if i >= len(itens):
        return None
    if itens[i][0] in palavras:
        return texto[itens[i][1]:].lstrip(" \t,.:;!?-—").strip()
    if i + 1 < len(itens) and f"{itens[i][0]} {itens[i + 1][0]}" in palavras:
        return texto[itens[i + 1][1]:].lstrip(" \t,.:;!?-—").strip()
    return None


def eh_desarmar(cfg: dict, texto: str) -> bool:
    """Frase de [despertar] frases_desarmar com apenas extras nas pontas (sem negação/pergunta)."""
    if texto.rstrip().endswith("?"):
        return False
    toks = tokens(texto)
    for f in cfg.get("despertar", {}).get("frases_desarmar", FRASES_DESARMAR_PADRAO):
        frase = tokens(f)
        for i in _posicoes(toks, frase) if frase else []:
            antes = toks[:i]
            depois = toks[i + len(frase):]
            if (not _NEGACOES & set(antes)
                    and _so_extras(antes)
                    and _so_extras(depois, _EXTRAS + _AGRADECIMENTOS)):
                return True
    return False


# ---------------------------------------------------------------------------
# Data e hora no início da mensagem do usuário
# ---------------------------------------------------------------------------

_DIAS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira",
         "sábado", "domingo")
_MESES = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto",
          "setembro", "outubro", "novembro", "dezembro")


def agora_no_fuso(fuso: str) -> datetime:
    """Data e hora atuais no fuso (ex.: "America/Manaus"); vazio = hora local do sistema."""
    if not fuso:
        return datetime.now()
    try:
        return datetime.now(ZoneInfo(fuso))
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"fuso inválido: {fuso!r} ({e})") from None


def prefixo_data(fuso: str, agora: datetime | None = None) -> str:
    """'[Agora é domingo, 25 de outubro de 2026, 23:58, horário de Manaus]'. Vazio sem fuso."""
    if not fuso:
        return ""
    a = agora or agora_no_fuso(fuso)
    cidade = fuso.rsplit("/", 1)[-1].replace("_", " ")
    return (f"[Agora é {_DIAS[a.weekday()]}, {a.day} de {_MESES[a.month - 1]} de {a.year}, "
            f"{a:%H:%M}, horário de {cidade}]")


def com_data(cfg: dict, texto: str, agora: datetime | None = None) -> str:
    """Texto do usuário com a data no início, só para o envio deste turno."""
    prefixo = prefixo_data(cfg["servidor"].get("fuso", ""), agora)
    return f"{prefixo}\n{texto}" if prefixo else texto
