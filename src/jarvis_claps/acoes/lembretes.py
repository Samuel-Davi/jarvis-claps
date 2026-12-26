"""Timers e lembretes locais com SQLite e disparo via ServidorAvisos (Bloco 6).

- RepositorioLembretes: persiste em `lembretes.db` (colunas id, quando, texto, feito),
  criado sob demanda já com permissão 0o600 (sem janela com umask padrão).
- intencao(texto, agora) -> (quando_epoch, texto) | None: reconhece timers/cronômetros,
  "daqui a N ..." / "em N ..." (segundos/minutos/horas/dias) e "(amanhã) às HH(h)(MM)"
  (reaproveitando acoes._numeros_por_extenso).
- intencao_gerenciar(texto) -> "listar" | "cancelar_um" | "cancelar_todos" | None.
- Disparador: thread daemon que checa vencidos a cada 1 s, só marca feito = 1 quando a
  entrega é confirmada ("falando" ou "enfileirado"), e recupera atrasados até 1 h ao subir.
- EntregadorVoz: reserva local quando ServidorAvisos não subiu, respeitando em_sessao.
"""

from __future__ import annotations

import os
import queue
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from jarvis_claps.acoes import acoes
from jarvis_claps.sessao.regras import normalizar

MAX_TEXTO = 200
MAX_PENDENTES = 200
MAX_DURACAO_S = 30 * 24 * 3600  # 30 dias
MAX_ATRASO_RECUPERACAO_S = 3600.0  # 1 hora ao subir o serviço (e limite máximo de atraso)
INTERVALO_VERIFICACAO_S = 1.0
MAX_TENTATIVAS_ENTREGA = 5
BACKOFF_BASE_S = 2.0


class LimiteLembretesError(RuntimeError):
    """Levantado quando o limite de lembretes pendentes é atingido."""


@dataclass(frozen=True)
class Lembrete:
    id: int
    quando: float
    texto: str
    feito: bool = False
    tipo: str = "lembrete"


# ---------------------------------------------------------------------------
# Armazenamento SQLite (lembretes.db)
# ---------------------------------------------------------------------------

class RepositorioLembretes:
    """Banco SQLite thread-safe para lembretes. Cria o arquivo apenas na 1ª escrita."""

    def __init__(self, caminho: Path, max_pendentes: int = MAX_PENDENTES):
        self.caminho = Path(caminho)
        self.max_pendentes = max(1, int(max_pendentes))
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

    def _conectar(self, criar: bool) -> sqlite3.Connection | None:
        if self._conn is not None:
            return self._conn
        if not criar and not self.caminho.exists():
            return None
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        if not self.caminho.exists():
            # Cria o arquivo já com 0o600 antes do sqlite3 abrir (sem janela com umask padrão).
            try:
                fd = os.open(self.caminho, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
            except FileExistsError:
                pass
        conn = sqlite3.connect(str(self.caminho), check_same_thread=False)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lembretes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                quando REAL NOT NULL,
                texto TEXT NOT NULL,
                tipo TEXT NOT NULL DEFAULT 'lembrete',
                feito INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        cols = {r[1] for r in conn.execute("PRAGMA table_info(lembretes)").fetchall()}
        if "tipo" not in cols:
            conn.execute("ALTER TABLE lembretes ADD COLUMN tipo TEXT NOT NULL DEFAULT 'lembrete'")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_lembretes_pendentes ON lembretes (feito, quando)"
        )
        conn.commit()
        try:
            os.chmod(self.caminho, 0o600)
        except OSError:
            pass
        self._conn = conn
        return conn

    def adicionar(self, quando: float, texto: str, tipo: str = "lembrete") -> Lembrete:
        limpo = re.sub(r"\s+", " ", texto).strip()[:MAX_TEXTO] or "lembrete"
        tipo_ok = "timer" if tipo == "timer" else "lembrete"
        with self._lock:
            conn = self._conectar(criar=True)
            assert conn is not None
            n_pend = conn.execute("SELECT COUNT(*) FROM lembretes WHERE feito = 0").fetchone()[0]
            if n_pend >= self.max_pendentes:
                raise LimiteLembretesError("limite de lembretes pendentes atingido")
            cur = conn.execute(
                "INSERT INTO lembretes (quando, texto, tipo, feito) VALUES (?, ?, ?, 0)",
                (float(quando), limpo, tipo_ok),
            )
            conn.commit()
            return Lembrete(int(cur.lastrowid), float(quando), limpo, False, tipo_ok)

    def listar_pendentes(self) -> list[Lembrete]:
        with self._lock:
            conn = self._conectar(criar=False)
            if conn is None:
                return []
            rows = conn.execute(
                "SELECT id, quando, texto, feito, tipo FROM lembretes "
                "WHERE feito = 0 ORDER BY quando ASC, id ASC"
            ).fetchall()
            return [Lembrete(int(r[0]), float(r[1]), str(r[2]), bool(r[3]), str(r[4])) for r in rows]

    def listar_vencidos(self, agora_epoch: float) -> list[Lembrete]:
        """Devolve lembretes pendentes com `quando <= agora_epoch` sem marcá-los como feitos."""
        with self._lock:
            conn = self._conectar(criar=False)
            if conn is None:
                return []
            rows = conn.execute(
                "SELECT id, quando, texto, feito, tipo FROM lembretes "
                "WHERE feito = 0 AND quando <= ? ORDER BY quando ASC, id ASC",
                (float(agora_epoch),),
            ).fetchall()
            return [Lembrete(int(r[0]), float(r[1]), str(r[2]), bool(r[3]), str(r[4])) for r in rows]

    def marcar_feito(self, ids: Iterable[int]) -> int:
        lista = [(int(i),) for i in ids]
        if not lista:
            return 0
        with self._lock:
            conn = self._conectar(criar=False)
            if conn is None:
                return 0
            cur = conn.executemany("UPDATE lembretes SET feito = 1 WHERE id = ? AND feito = 0", lista)
            conn.commit()
            return int(cur.rowcount or 0)

    def cancelar_ultimo(self, *, preferir_timer: bool = False) -> Lembrete | None:
        """Cancela apenas 1 lembrete (o mais recente; com `preferir_timer`, prioriza `tipo='timer'`)."""
        with self._lock:
            conn = self._conectar(criar=False)
            if conn is None:
                return None
            row = None
            if preferir_timer:
                row = conn.execute(
                    "SELECT id, quando, texto, tipo FROM lembretes "
                    "WHERE feito = 0 AND tipo = 'timer' "
                    "ORDER BY id DESC LIMIT 1"
                ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT id, quando, texto, tipo FROM lembretes "
                    "WHERE feito = 0 ORDER BY id DESC LIMIT 1"
                ).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE lembretes SET feito = 1 WHERE id = ?", (int(row[0]),))
            conn.commit()
            return Lembrete(int(row[0]), float(row[1]), str(row[2]), True, str(row[3]))

    def cancelar_todos(self) -> int:
        with self._lock:
            conn = self._conectar(criar=False)
            if conn is None:
                return 0
            cur = conn.execute("UPDATE lembretes SET feito = 1 WHERE feito = 0")
            conn.commit()
            return int(cur.rowcount or 0)

    def coletar_vencidos(
        self,
        agora_epoch: float,
        max_atraso_s: float | None = None,
    ) -> tuple[list[Lembrete], int]:
        """Marca todos os vencidos como `feito = 1` e devolve `(para_falar, descartados)`."""
        vencidos = self.listar_vencidos(agora_epoch)
        if not vencidos:
            return [], 0
        self.marcar_feito([r.id for r in vencidos])
        feitos = [Lembrete(r.id, r.quando, r.texto, True, r.tipo) for r in vencidos]
        if max_atraso_s is None:
            return feitos, 0
        falar = [r for r in feitos if (agora_epoch - r.quando) <= max_atraso_s]
        return falar, len(feitos) - len(falar)

    def fechar(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


def abrir(cfg: dict, pasta: Path) -> RepositorioLembretes | None:
    """Retorna RepositorioLembretes se [lembretes] estiver ativo (padrão: True)."""
    sec = cfg.get("lembretes", {})
    if not sec.get("ativo", True):
        return None
    arquivo = Path(sec.get("arquivo", "lembretes.db"))
    caminho = arquivo if arquivo.is_absolute() else pasta / arquivo
    return RepositorioLembretes(caminho, max_pendentes=int(sec.get("max_pendentes", MAX_PENDENTES)))


# ---------------------------------------------------------------------------
# Parser de duração, horário e intenções
# ---------------------------------------------------------------------------

_VOCATIVOS_NEUTROS = (
    r"(?:(?:bom\s+dia|boa\s+tarde|boa\s+noite|tudo\s+bem|"
    r"jarvis|ei|oi|ola|ok|ta|tah|beleza|blz|certo|entao|olha|escuta|"
    r"e|eh|ah|hm|hmm|hum|uh|ai)[\s,]+)*"
)
_VOCATIVOS = (
    r"(?:(?:bom\s+dia|boa\s+tarde|boa\s+noite|tudo\s+bem|"
    r"jarvis|ei|oi|ola|ok|ta|tah|beleza|blz|certo|entao|bom|agora|olha|escuta|"
    r"pode|por\s+favor|voce\s+pode|tu\s+pode|consegue|"
    r"e|eh|ah|hm|hmm|hum|uh|ai)[\s,]+)*"
)
_NEGACAO_INICIO = re.compile(r"^" + _VOCATIVOS_NEUTROS + r"(?:nao|nunca|nem)\b")
_PERGUNTA_INICIO = re.compile(r"^" + _VOCATIVOS_NEUTROS + r"(?:como|quando|porque|por que|sera)\b")
_SINAL_NEGATIVO = re.compile(r"(?:^|[\s,(])-\s*\d|\bmenos\s+(?:\d+|um|uma|dois|duas|tres|quatro|cinco|meia)\b")

_UNIDADE_S = {
    "segundo": 1, "segundos": 1, "seg": 1, "s": 1,
    "minuto": 60, "minutos": 60, "min": 60,
    "hora": 3600, "horas": 3600, "h": 3600, "hr": 3600, "hrs": 3600,
    "dia": 86400, "dias": 86400,
}

_NUM_EXTENSO = (
    r"(?:\d+|meia|meio|"
    r"(?:(?:um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez|"
    r"onze|doze|treze|quatorze|catorze|quinze|dezesseis|dezessete|dezoito|dezenove|"
    r"vinte|trinta|quarenta|cinquenta|sessenta|setenta|oitenta|noventa|cem|cento|"
    r"duzentos|trezentos|quatrocentos|quinhentos|seiscentos|setecentos|oitocentos|novecentos|mil)"
    r"(?:\s+e\s+(?:um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez|"
    r"onze|doze|treze|quatorze|catorze|quinze|dezesseis|dezessete|dezoito|dezenove|"
    r"vinte|trinta|quarenta|cinquenta|sessenta|setenta|oitenta|noventa))*))"
)
_UNID_RE = r"(?:dias?|horas?|hrs?|h|minutos?|min|segundos?|seg|s)"
_DURACAO_COMP = (
    r"(?:"
    + _NUM_EXTENSO + r"\s*" + _UNID_RE
    + r"(?:\s*(?:e\s+)?(?:" + _NUM_EXTENSO + r"\s*" + _UNID_RE + r"|mei[ao]))*"
    + r")"
)

_HORA_COMP = (
    r"(?:"
    r"meio[\s-]+dia|meia[\s-]+noite|"
    r"(?:" + _NUM_EXTENSO + r")\s*(?::|h|hrs?|horas?)\s*(?:e\s+)?(?:" + _NUM_EXTENSO + r"|meia)?|"
    r"(?:" + _NUM_EXTENSO + r")\s+e\s+(?:" + _NUM_EXTENSO + r"|meia)|"
    r"(?:" + _NUM_EXTENSO + r")"
    r")(?:\s*(?:da\s+(?:manha|tarde|noite|madrugada)))?"
)
_RE_SO_HORARIO = re.compile(r"^(?:(?:as|a|ao)\s+)?" + _HORA_COMP + r"$")

# 1) Timer / cronômetro / temporizador ("timer de 5 minutos", "timer 15 segundos")
_RE_TIMER = re.compile(
    r"^" + _VOCATIVOS
    + r"(?:(?:coloc[ae]r?|bot[ae]r?|poe|ponha|p[oô]r|cri[ae]r?|inici[ae]r?|marc[ae]r?|"
    r"defin[ae]r?|faz(?:er)?|faca|ativa|ative|ativar|liga|ligue|ligar)\s+)?"
    + r"(?:um\s+)?(?:timer|cronometro|temporizador)\s+(?:(?:de|para|pra)\s+)?"
    + r"(?P<dur>" + _DURACAO_COMP + r")"
    + r"(?:\s+(?:para|pra|de|do|da|pro|com)\s+(?P<texto>.+))?$"
)

# 2) Alarme para horário fixo ("alarme às 7h", "alarme amanhã às 7h30")
_RE_ALARME_HORA = re.compile(
    r"^" + _VOCATIVOS
    + r"(?:(?:coloc[ae]r?|bot[ae]r?|poe|ponha|cri[ae]r?|marc[ae]r?|defin[ae]r?|ativa|ative|ativar)\s+)?"
    + r"(?:um\s+)?(?:alarme|despertador)\s+(?:(?:para|pra)\s+)?"
    + r"(?P<amanha>amanha\s+)?(?:as|a|ao)\s+(?P<hora>" + _HORA_COMP + r")"
    + r"(?:\s+(?:para|pra|de|do|da|pro)\s+(?P<texto>.+))?$"
)

# 3) "me lembra / me avisa / lembrete" + tempo antes do texto
_GATILHO_LEMBRETE = (
    r"(?:(?:me\s+)?lembr(?:a|e|ar)|me\s+lembro|(?:me\s+)?avis(?:a|e|ar)|"
    r"(?:(?:cri[ae]r?|coloc[ae]r?|bot[ae]r?|marc[ae]r?|defin[ae]r?|adicion[ae]r?|faz(?:er)?|faca)\s+)?"
    r"(?:um\s+)?lembr[ae]te)"
)

_RE_LEMBRETE_DAQUI = re.compile(
    r"^" + _VOCATIVOS + _GATILHO_LEMBRETE
    + r"\s+(?:(?:para|pra)\s+)?(?:daqui(?:\s+a)?|em)\s+(?P<dur>" + _DURACAO_COMP + r")"
    + r"(?:[\s,]+(?:(?:de|para|pra|a|que)\s+)?(?P<texto>.+))?$"
)

_RE_LEMBRETE_HORA = re.compile(
    r"^" + _VOCATIVOS + _GATILHO_LEMBRETE
    + r"\s+(?:(?:para|pra)\s+)?(?P<amanha>amanha\s+)?(?:as|a|ao)\s+(?P<hora>" + _HORA_COMP + r")"
    + r"(?:[\s,]+(?:(?:de|para|pra|a|que)\s+)?(?P<texto>.+))?$"
)

# 4) "me lembra de <texto> daqui (a) <dur>" ou "me lembra de <texto> (amanhã) às <hora>"
_RE_LEMBRETE_TEXTO_DAQUI = re.compile(
    r"^" + _VOCATIVOS + _GATILHO_LEMBRETE
    + r"\s+(?:(?:de|para|pra)\s+)?(?P<texto>.+?)\s+(?:(?:para|pra)\s+)?(?:daqui(?:\s+a)?|em)\s+(?P<dur>" + _DURACAO_COMP + r")$"
)

_RE_LEMBRETE_TEXTO_HORA = re.compile(
    r"^" + _VOCATIVOS + _GATILHO_LEMBRETE
    + r"\s+(?:(?:de|para|pra)\s+)?(?P<texto>.+?)\s+(?:(?:para|pra)\s+)?"
    + r"(?P<amanha>amanha\s+)?(?:as|a|ao)\s+(?P<hora>" + _HORA_COMP + r")$"
)

# Heurística conservadora para privacidade no log (mesmo em STT incerto ou lembrete incompleto),
# sem confundir com agenda ("me lembre as aulas de amanhã").
_RE_PARECE_LEMBRETE = re.compile(
    r"^" + _VOCATIVOS
    + r"(?:(?:me\s+)?lembr(?:a|e|ar)\s+(?:de|daqui|em|amanha|(?:as|a|ao)\s+" + _NUM_EXTENSO + r")\b|"
    r"me\s+lembro\s+(?:daqui|em|amanha|(?:as|a|ao)\s+" + _NUM_EXTENSO + r")\b|"
    r"(?:me\s+)?avis(?:a|e|ar)\s+(?:de|daqui|em|amanha|(?:as|a|ao)\s+" + _NUM_EXTENSO + r")\b|"
    r"(?:(?:cri[ae]r?|coloc[ae]r?|bot[ae]r?|marc[ae]r?|defin[ae]r?|adicion[ae]r?|faz(?:er)?|faca)\s+)?"
    r"(?:um\s+)?(?:lembr[ae]te|timer|cronometro|temporizador|alarme)\b)"
)

# Listar e cancelar (plural = cancelar_todos; singular = cancelar_um)
_RE_LISTAR = re.compile(
    r"^" + _VOCATIVOS
    + r"(?:(?:quais|que)\s+(?:sao\s+)?(?:os\s+)?(?:meus\s+)?(?:lembr[ae]tes|timers|cronometros)(?:\s+(?:eu\s+)?tenho|\s+pendentes|\s+ativos)?|"
    r"(?:eu\s+)?tenho\s+(?:algum|alguns|quais)\s+(?:lembr[ae]tes?|timers?|cronometros?)|"
    r"tem\s+(?:algum|alguns)\s+(?:lembr[ae]tes?|timers?|cronometros?)|"
    r"(?:list(?:a|e|ar)|mostr(?:a|e|ar)|ver|ve|veja|diz|diga|fala)\s+(?:os\s+)?(?:meus\s+)?(?:lembr[ae]tes|timers|cronometros)|"
    r"(?:meus\s+)?(?:lembr[ae]tes|timers)(?:\s+pendentes|\s+ativos)?|"
    r"quanto\s+(?:tempo\s+)?falta\s+(?:no|pro|para\s+o)\s+(?:timer|cronometro|lembr[ae]te))$"
)

_RE_CANCELAR_TODOS = re.compile(
    r"^" + _VOCATIVOS
    + r"(?:cancel(?:a|e|ar)|apag(?:a|ue|ar)|remov(?:a|e|er)|limp(?:a|e|ar)|deslig(?:a|ue|ar)|par(?:a|e|ar))"
    + r"\s+(?:todos\s+)?(?:os\s+)?(?:meus\s+)?(?:lembr[ae]tes|timers|cronometros|alarmes)$"
)

_RE_CANCELAR_UM = re.compile(
    r"^" + _VOCATIVOS
    + r"(?:cancel(?:a|e|ar)|apag(?:a|ue|ar)|remov(?:a|e|er)|deslig(?:a|ue|ar)|par(?:a|e|ar))"
    + r"\s+(?:o\s+)?(?:meu\s+)?(?:ultimo\s+)?(?P<tipo>lembr[ae]te|timer|cronometro|alarme)$"
)

_SUFIXOS_TEXTO = re.compile(
    r"(?:[\s,]+(?:por\s+favor|jarvis|senhor|pra\s+mim|para\s+mim|ai))+$",
    re.IGNORECASE,
)


def _limpar_sujeira(texto: str) -> str:
    return re.sub(r"\s+", " ", texto).strip(" \t.,;:!?\"'")


def _extrair_original(original: str, trecho_norm: str) -> str:
    """Preserva acentos/maiúsculas do trecho no texto original (tolerando pontuação no meio)."""
    limpo_norm = _SUFIXOS_TEXTO.sub("", trecho_norm.strip()).strip()
    if not limpo_norm:
        return ""
    base = acoes._sem_acentos(original)
    if len(base) == len(original):
        palavras = limpo_norm.split()
        if palavras:
            padrao = r"\W+".join(re.escape(w) for w in palavras)
            achados = list(re.finditer(padrao, base))
            if achados:
                m = achados[-1]
                return _limpar_sujeira(original[m.start():m.end()])
    return _limpar_sujeira(limpo_norm)


def _converter_numeros(trecho: str) -> list[str]:
    palavras = re.findall(r"\d+|[a-z]+", trecho)
    return acoes._numeros_por_extenso(palavras)


def _parse_duracao_s(trecho: str) -> int | None:
    """'1 hora e meia' -> 5400; 'vinte minutos' -> 1200; 'dois dias' -> 172800."""
    t = re.sub(r"(\d+)\s*([a-z]+)", r"\1 \2", trecho.strip())
    palavras = _converter_numeros(t)
    total = 0
    ultima_unid = 0
    i = 0
    while i < len(palavras):
        p = palavras[i]
        if p == "e":
            i += 1
            continue
        if p in ("meia", "meio"):
            if i + 1 < len(palavras) and palavras[i + 1] in _UNIDADE_S:
                unid = _UNIDADE_S[palavras[i + 1]]
                total += unid // 2
                ultima_unid = unid
                i += 2
                continue
            if ultima_unid > 0:
                total += ultima_unid // 2
                i += 1
                continue
            return None
        if p.isdigit() and i + 1 < len(palavras) and palavras[i + 1] in _UNIDADE_S:
            val = int(p)
            unid = _UNIDADE_S[palavras[i + 1]]
            total += val * unid
            ultima_unid = unid
            i += 2
            continue
        return None
    if total <= 0 or total > MAX_DURACAO_S:
        return None
    return total


def _formatar_duracao(segundos: int) -> str:
    d, rem = divmod(int(segundos), 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    partes = []
    if d:
        partes.append(f"{d} dia" if d == 1 else f"{d} dias")
    if h:
        partes.append(f"{h} hora" if h == 1 else f"{h} horas")
    if m:
        partes.append(f"{m} minuto" if m == 1 else f"{m} minutos")
    if s:
        partes.append(f"{s} segundo" if s == 1 else f"{s} segundos")
    return " e ".join(partes) if partes else "0 segundos"


_HORA_COMPOSTA_20 = re.compile(r"^(vinte\s+e\s+(?:um|uma|dois|duas|tres))(?:\s+e\s+(.+))?$")


def _parse_int_extenso(trecho: str) -> int | None:
    p = _converter_numeros(trecho)
    if len(p) == 1 and p[0].isdigit():
        return int(p[0])
    return None


def _parse_minuto(trecho: str) -> int | None:
    limpo = re.sub(r"\b(?:minutos?|min)\b", "", trecho).strip()
    limpo = re.sub(r"^e\s+", "", limpo).strip()
    if not limpo:
        return 0
    if limpo == "meia":
        return 30
    return _parse_int_extenso(limpo)


def _parse_horario(trecho: str, agora: datetime, *, forcar_amanha: bool = False) -> float | None:
    """'15h30' / 'oito e meia' / '3 da tarde' / 'meio-dia' -> epoch (amanhã se já passou)."""
    t = trecho.strip()
    periodo = ""
    m_per = re.search(r"\bda\s+(manha|tarde|noite|madrugada)\s*$", t)
    if m_per:
        periodo = m_per.group(1)
        t = t[:m_per.start()].strip()

    if re.fullmatch(r"meio[\s-]+dia", t):
        h, minu = 12, 0
    elif re.fullmatch(r"meia[\s-]+noite", t):
        h, minu = 0, 0
    else:
        m_sep = re.match(r"^(.+?)\s*(?::|hrs?|horas?|h)\s*(.*)$", t)
        if m_sep:
            parte_h, parte_m = m_sep.group(1), m_sep.group(2)
        else:
            m_20 = _HORA_COMPOSTA_20.match(t)
            if m_20:
                parte_h, parte_m = m_20.group(1), (m_20.group(2) or "")
            elif " e " in t:
                parte_h, parte_m = t.split(" e ", 1)
            else:
                parte_h, parte_m = t, ""

        h_val = _parse_int_extenso(parte_h)
        m_val = _parse_minuto(parte_m)
        if h_val is None or m_val is None:
            return None
        h, minu = h_val, m_val

    if periodo == "tarde":
        if 1 <= h <= 11:
            h += 12
    elif periodo == "noite":
        if 1 <= h <= 11:
            h += 12
        elif h == 12:
            h = 0
    elif periodo in ("manha", "madrugada"):
        if h == 12:
            h = 0

    if not (0 <= h <= 23 and 0 <= minu <= 59):
        return None
    alvo = agora.replace(hour=h, minute=minu, second=0, microsecond=0)
    if forcar_amanha:
        alvo += timedelta(days=1)
    elif alvo <= agora:
        alvo += timedelta(days=1)
    return alvo.timestamp()


def intencao_detalhada(texto: str, agora: datetime | None = None) -> tuple[float, str, str] | None:
    """Reconhece criação de timer/lembrete e devolve `(quando_epoch, texto, tipo)` ou None."""
    if not texto or texto.rstrip().endswith("?"):
        return None
    if _SINAL_NEGATIVO.search(acoes._sem_acentos(texto)):
        return None
    # Preserva HH:MM antes de normalizar() trocar ':' por espaço.
    prep = re.sub(r"\b(\d{1,2}):(\d{2})\b", r"\1h\2", texto)
    norm = _SUFIXOS_TEXTO.sub("", normalizar(prep)).strip()
    if not norm or _NEGACAO_INICIO.match(norm) or _PERGUNTA_INICIO.match(norm):
        return None
    ref = agora if agora is not None else datetime.now()
    agora_epoch = ref.timestamp()

    # 1) Timer / cronômetro ("timer de 5 minutos", "timer de 10 minutos pro café")
    m = _RE_TIMER.match(norm)
    if m:
        dur = _parse_duracao_s(m.group("dur"))
        if dur is None:
            return None
        label_norm = (m.group("texto") or "").strip()
        # Evita misturar duração e relógio ("timer de 5 minutos para as 15h").
        if label_norm and _RE_SO_HORARIO.match(label_norm):
            return None
        label = _extrair_original(texto, label_norm) if label_norm else f"timer de {_formatar_duracao(dur)}"
        return agora_epoch + dur, label, "timer"

    # 2) Alarme em horário fixo ("alarme às 7h30", "alarme amanhã às 7h")
    m = _RE_ALARME_HORA.match(norm)
    if m:
        quando = _parse_horario(m.group("hora"), ref, forcar_amanha=bool(m.group("amanha")))
        if quando is None:
            return None
        label_norm = (m.group("texto") or "").strip()
        label = _extrair_original(texto, label_norm) if label_norm else "alarme"
        return quando, label, "lembrete"

    # 3) "me lembra daqui a N minutos/dias de <texto>"
    m = _RE_LEMBRETE_DAQUI.match(norm)
    if m:
        dur = _parse_duracao_s(m.group("dur"))
        if dur is None:
            return None
        label_norm = (m.group("texto") or "").strip()
        label = _extrair_original(texto, label_norm) if label_norm else f"timer de {_formatar_duracao(dur)}"
        return agora_epoch + dur, label, "lembrete"

    # 4) "me lembra (amanhã) às 15h de <texto>"
    m = _RE_LEMBRETE_HORA.match(norm)
    if m:
        quando = _parse_horario(m.group("hora"), ref, forcar_amanha=bool(m.group("amanha")))
        if quando is None:
            return None
        label_norm = (m.group("texto") or "").strip()
        label = _extrair_original(texto, label_norm) if label_norm else "lembrete"
        return quando, label, "lembrete"

    # 5) "me lembra de <texto> daqui a N minutos/dias"
    m = _RE_LEMBRETE_TEXTO_DAQUI.match(norm)
    if m:
        dur = _parse_duracao_s(m.group("dur"))
        label_norm = (m.group("texto") or "").strip()
        if dur is not None and label_norm:
            return agora_epoch + dur, _extrair_original(texto, label_norm), "lembrete"

    # 6) "me lembra de <texto> (amanhã) às 15h"
    m = _RE_LEMBRETE_TEXTO_HORA.match(norm)
    if m:
        quando = _parse_horario(m.group("hora"), ref, forcar_amanha=bool(m.group("amanha")))
        label_norm = (m.group("texto") or "").strip()
        if quando is not None and label_norm:
            return quando, _extrair_original(texto, label_norm), "lembrete"

    return None


def intencao(texto: str, agora: datetime | None = None) -> tuple[float, str] | None:
    """Reconhece criação de timer/lembrete e devolve `(quando_epoch, texto_lembrete)` ou None."""
    res = intencao_detalhada(texto, agora)
    return (res[0], res[1]) if res is not None else None


_SIM_CANC = frozenset({
    "sim", "pode", "pode sim", "claro", "com certeza",
    "confirmo", "confirmar", "isso", "isso mesmo", "exato", "beleza", "ok",
    "ta", "ta bom", "manda ver", "positivo", "afirmativo",
})
_VERBOS_CANC = frozenset({
    "cancelar", "cancela", "cancele",
    "apagar", "apaga", "apague",
    "limpar", "limpa", "limpe",
    "remover", "remove", "remova",
})
_NAO_CANC = frozenset({
    "nao", "deixa", "deixa pra la", "mantem", "manter", "esquece",
    "negativo", "nao precisa", "nao cancela", "nao apaga", "para", "nada", "nem pensar",
})
_NEG_CANC = frozenset({"nao", "nunca", "nem"})
_EXTRAS_CANC = (" jarvis ", " senhor ", " por favor ", " ai ", " ei ")


def resposta_confirmacao_cancelar(texto: str) -> bool | None:
    """Vocabulário próprio para 'Cancela todos, senhor?': 'cancela/apaga/limpa' contam como True."""
    if texto.rstrip().endswith("?"):
        return None
    t = " " + normalizar(texto) + " "
    for extra in _EXTRAS_CANC:
        t = t.replace(extra, " ")
    limpo = re.sub(r"\s+", " ", t).strip()
    if not limpo:
        return None
    palavras = limpo.split()
    tem_neg = bool(_NEG_CANC & set(palavras))
    if limpo in _NAO_CANC:
        return False
    if palavras[0] in ("nao", "mantem", "manter", "deixa") and len(palavras) <= 5 and "mas" not in palavras:
        return False
    if tem_neg:
        return False
    if limpo in _SIM_CANC or limpo in _VERBOS_CANC:
        return True
    if "mas" in palavras or len(palavras) > 6:
        return None
    if palavras[0] in _VERBOS_CANC:
        return True
    if palavras[0] == "sim" and (" ".join(palavras[1:]) in _SIM_CANC or bool(set(palavras[1:]) & _VERBOS_CANC)):
        return True
    if palavras[0] == "pode" and bool(set(palavras[1:]) & _VERBOS_CANC):
        return True
    return None


def parece_lembrete(texto: str) -> bool:
    """True quando a frase parece conter texto de lembrete (para mascarar no log)."""
    if not texto:
        return False
    norm = normalizar(texto)
    if not norm:
        return False
    return bool(_RE_PARECE_LEMBRETE.match(norm))


_PALAVRAS_LEMBRETE = frozenset({"lembrete", "lembretes", "lembra", "lembre", "lembrar"})


def menciona_lembrete(texto: str) -> bool:
    """Conservador, só para mascarar o log: a fala cita lembrete em qualquer lugar
    ("Salva um lembrete pra mim...", "Tá, então eu quero um lembrete..."), mesmo sem o atalho."""
    return bool(texto) and bool(_PALAVRAS_LEMBRETE & set(normalizar(texto).split()))


def intencao_gerenciar(texto: str) -> str | None:
    """Reconhece 'listar', 'cancelar_todos' (plural), 'cancelar_um' ou 'cancelar_timer' (singular)."""
    if not texto:
        return None
    norm = _SUFIXOS_TEXTO.sub("", normalizar(texto)).strip()
    if not norm or _NEGACAO_INICIO.match(norm):
        return None
    if _RE_LISTAR.match(norm):
        return "listar"
    if not texto.rstrip().endswith("?"):
        if _RE_CANCELAR_TODOS.match(norm):
            return "cancelar_todos"
        m_um = _RE_CANCELAR_UM.match(norm)
        if m_um:
            return "cancelar_timer" if m_um.group("tipo") in ("timer", "cronometro") else "cancelar_um"
    return None


def ocupa_fala_inteira(texto: str, agora: datetime | None = None) -> bool:
    """Evita que `dividir_pedidos` corte um lembrete com 'e' dentro do texto."""
    return intencao(texto, agora) is not None


# ---------------------------------------------------------------------------
# Formatação falada (sem expor texto do lembrete na confirmação de criação)
# ---------------------------------------------------------------------------

def _hora_curta(dt: datetime) -> str:
    return f"{dt.hour}h" if dt.minute == 0 else f"{dt.hour}h{dt.minute:02d}"


def formatar_confirmacao(quando_epoch: float, agora: datetime) -> str:
    """'Lembrete para as 15h10, senhor.' (ou 'amanhã às ...', ou 'daqui a N segundos')."""
    delta = round(quando_epoch - agora.timestamp())
    if 0 < delta < 60:
        return f"Lembrete para daqui a {_formatar_duracao(delta)}, senhor."
    dt = datetime.fromtimestamp(quando_epoch, tz=agora.tzinfo)
    hora = _hora_curta(dt)
    if dt.date() == agora.date():
        return f"Lembrete para as {hora}, senhor."
    if dt.date() == (agora.date() + timedelta(days=1)):
        return f"Lembrete para amanhã às {hora}, senhor."
    return f"Lembrete para {dt.day}/{dt.month:02d} às {hora}, senhor."


def formatar_lista(itens: list[Lembrete], agora: datetime, max_itens: int = 5) -> str:
    """Resume lembretes pendentes para fala (marcado como privado no log do claps)."""
    if not itens:
        return "Você não tem nenhum lembrete pendente, senhor."
    partes = []
    for item in itens[:max_itens]:
        dt = datetime.fromtimestamp(item.quando, tz=agora.tzinfo)
        hora = _hora_curta(dt)
        if dt.date() == agora.date():
            quando_str = f"às {hora}"
        elif dt.date() == (agora.date() + timedelta(days=1)):
            quando_str = f"amanhã às {hora}"
        else:
            quando_str = f"dia {dt.day}/{dt.month:02d} às {hora}"
        partes.append(f"{quando_str}, {item.texto}")
    lista = "; ".join(partes)
    if len(itens) == 1:
        return f"Você tem 1 lembrete, senhor: {lista}."
    if len(itens) > max_itens:
        return f"Você tem {len(itens)} lembretes, senhor. Os próximos são: {lista}."
    return f"Você tem {len(itens)} lembretes, senhor: {lista}."


def formatar_cancelamento(n: int) -> str:
    if n <= 0:
        return "Não há lembretes pendentes para cancelar, senhor."
    if n == 1:
        return "Lembrete cancelado, senhor."
    return f"Cancelei {n} lembretes, senhor."


def formatar_aviso(lembrete: Lembrete) -> str:
    """Frase entregue ao ServidorAvisos na hora do disparo."""
    txt = lembrete.texto.strip().rstrip(".!?")
    return f"Senhor, lembrete: {txt}."


# ---------------------------------------------------------------------------
# Entrega direta por voz (reserva quando ServidorAvisos não está ativo)
# ---------------------------------------------------------------------------

class EntregadorVoz:
    """Fila local sem HTTP para disparar lembretes pela `voz` quando `mcp_voz` não subiu."""

    def __init__(
        self,
        voz,
        em_sessao: Callable[[], bool] = lambda: False,
        trava: threading.Lock | None = None,
        max_fila: int = 10,
    ):
        self._voz = voz
        self._em_sessao = em_sessao
        self._trava = trava if trava is not None else threading.Lock()
        self._max_fila = max(1, int(max_fila))
        self._lock = threading.Lock()
        self._adiados: list[str] = []
        self._fila: queue.Queue[str | None] = queue.Queue(maxsize=self._max_fila)
        self._parando = threading.Event()
        self._worker = threading.Thread(target=self._loop, name="lembretes-voz", daemon=True)
        self._worker.start()

    def _loop(self) -> None:
        while not self._parando.is_set():
            try:
                texto = self._fila.get(timeout=0.2)
            except queue.Empty:
                continue
            if texto is None:
                break
            with self._trava:
                adiado = False
                with self._lock:
                    if self._em_sessao():
                        if len(self._adiados) < self._max_fila:
                            self._adiados.append(texto)
                        adiado = True
                if not adiado and self._voz is not None:
                    try:
                        print("  🔔 lembrete por voz")  # só categoria, nunca o texto
                        self._voz.falar(texto)
                    except Exception as e:
                        print(f"  ⚠ lembrete por voz falhou: {e}")
            self._fila.task_done()

    def receber(self, texto: str, _prioridade: str = "urgente") -> dict:
        with self._lock:
            if self._em_sessao():
                if len(self._adiados) >= self._max_fila:
                    return {"status": "fila_cheia", "fila": self._max_fila}
                self._adiados.append(texto)
                return {"status": "enfileirado", "fila": len(self._adiados)}
        try:
            self._fila.put_nowait(texto)
            return {"status": "falando", "fila": self._fila.qsize()}
        except queue.Full:
            return {"status": "fila_cheia", "fila": self._max_fila}

    def drenar_fila(self) -> int:
        with self._lock:
            pendentes = list(self._adiados)
            self._adiados.clear()
        movidos = 0
        for txt in pendentes:
            try:
                self._fila.put_nowait(txt)
                movidos += 1
            except queue.Full:
                with self._lock:
                    self._adiados.insert(0, txt)
                break
        return movidos

    def parar(self) -> None:
        self._parando.set()
        try:
            self._fila.put_nowait(None)
        except queue.Full:
            pass
        self._worker.join(timeout=2)


# ---------------------------------------------------------------------------
# Thread de disparo (1 s) + recuperação ao reiniciar
# ---------------------------------------------------------------------------

class Disparador:
    """Confere lembretes vencidos a cada 1 s e envia para `entregar(texto, "urgente")`.

    Só marca `feito = 1` quando `entregar` confirma `"falando"` ou `"enfileirado"`;
    em `fila_cheia` ou exceção, aplica backoff crescente e descarta após `max_tentativas`
    ou se o atraso ultrapassar `max_atraso_recuperacao_s` (1 h), evitando loop infinito.
    """

    def __init__(
        self,
        repo: RepositorioLembretes,
        entregar: Callable[[str, str], object],
        *,
        relogio: Callable[[], float] = time.time,
        relogio_mono: Callable[[], float] = time.monotonic,
        intervalo_s: float = INTERVALO_VERIFICACAO_S,
        max_atraso_recuperacao_s: float = MAX_ATRASO_RECUPERACAO_S,
        max_tentativas: int = MAX_TENTATIVAS_ENTREGA,
        backoff_base_s: float = BACKOFF_BASE_S,
    ):
        self.repo = repo
        self._entregar = entregar
        self._relogio = relogio
        self._relogio_mono = relogio_mono
        self._intervalo_s = float(intervalo_s)
        self._max_atraso_s = float(max_atraso_recuperacao_s)
        self._max_tentativas = max(1, int(max_tentativas))
        self._backoff_base_s = max(0.0, float(backoff_base_s))
        self._tentativas: dict[int, tuple[int, float]] = {}  # id -> (n_falhas, prox_mono)
        self._parar = threading.Event()
        self._thread: threading.Thread | None = None

    def _descartar_antigos(self, vencidos: list[Lembrete], agora: float) -> tuple[list[Lembrete], int]:
        antigos = [r for r in vencidos if (agora - r.quando) > self._max_atraso_s]
        validos = [r for r in vencidos if (agora - r.quando) <= self._max_atraso_s]
        if antigos:
            self.repo.marcar_feito([r.id for r in antigos])
            for r in antigos:
                self._tentativas.pop(r.id, None)
            print(f"  ⏱ {len(antigos)} lembrete(s) antigo(s) descartado(s)")
        return validos, len(antigos)

    def _tentar_entregar(self, item: Lembrete) -> bool:
        agora_mono = self._relogio_mono()
        n_falhas, prox_mono = self._tentativas.get(item.id, (0, 0.0))
        if agora_mono < prox_mono:
            return False
        estado = self._disparar_item(item)
        if estado == "ok":
            self.repo.marcar_feito([item.id])
            self._tentativas.pop(item.id, None)
            return True
        if estado == "fila_cheia":
            # Fila cheia momentânea (ex.: sessão longa) não conta como erro nem descarta em 30 s;
            # só espera brevemente até a fila esvaziar (limitado pelo descarte de 1 h).
            self._tentativas[item.id] = (n_falhas, agora_mono + self._backoff_base_s)
            return False
        n_falhas += 1
        if n_falhas >= self._max_tentativas:
            self.repo.marcar_feito([item.id])
            self._tentativas.pop(item.id, None)
            print(f"  ⚠ lembrete descartado após {n_falhas} tentativas de entrega")
            return False
        espera = self._backoff_base_s * (2 ** (n_falhas - 1))
        self._tentativas[item.id] = (n_falhas, agora_mono + espera)
        return False

    def recuperar_atrasados(self) -> tuple[int, int]:
        """Ao iniciar o serviço: fala atrasados até 1 h e descarta mais antigos."""
        agora = self._relogio()
        vencidos = self.repo.listar_vencidos(agora)
        if not vencidos:
            return 0, 0
        falar, n_desc = self._descartar_antigos(vencidos, agora)
        entregues = sum(1 for item in falar if self._tentar_entregar(item))
        return entregues, n_desc

    def verificar_uma_vez(self) -> int:
        """Verifica e dispara vencidos agora; retorna quantos foram entregues."""
        agora = self._relogio()
        vencidos = self.repo.listar_vencidos(agora)
        if not vencidos:
            return 0
        validos, _ = self._descartar_antigos(vencidos, agora)
        return sum(1 for item in validos if self._tentar_entregar(item))

    def _disparar_item(self, item: Lembrete) -> str:
        try:
            res = self._entregar(formatar_aviso(item), "urgente")
        except Exception as e:
            print(f"  ⚠ disparo de lembrete falhou: {e}")
            return "erro"
        if isinstance(res, dict):
            st = res.get("status")
            if st in ("falando", "enfileirado"):
                return "ok"
            if st == "fila_cheia":
                return "fila_cheia"
            return "erro"
        return "ok" if res is not False else "erro"

    def _loop(self) -> None:
        while not self._parar.wait(self._intervalo_s):
            try:
                self.verificar_uma_vez()
            except Exception as e:
                print(f"  ⚠ erro ao verificar lembretes: {e}")

    def iniciar(self) -> None:
        if self._thread is not None:
            return
        self.recuperar_atrasados()
        self._thread = threading.Thread(target=self._loop, name="lembretes", daemon=True)
        self._thread.start()

    def parar(self) -> None:
        self._parar.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
