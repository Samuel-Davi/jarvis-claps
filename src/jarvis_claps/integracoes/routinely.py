"""Rotina do dia no Routinely ([routinely]), só leitura.

GET {api}/integrations/today?date=AAAA-MM-DD com `Authorization: Bearer <token>`. O token
vem de ROUTINELY_TOKEN (ambiente ou o `.env` desta pasta, fora do git) e nunca é
impresso. A API grátis do Render dorme após 15 min e leva até ~1 min para acordar, por
isso uma thread mantém em cache o dia de hoje (atualiza a cada `atualizar_min`); a
sessão só lê o cache, com uma espera curta. Primeira sessão do dia: resumo da
linha do tempo (compromissos + blocos + aulas do agenda.toml que não estejam no
Routinely). Os títulos nunca vão para o log.
"""

from __future__ import annotations

import json
import os
import stat
import threading
import time as relogio
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, time, timedelta
from pathlib import Path

from jarvis_claps.acoes.agenda import Aula, _com_preposicao, extenso

TIMEOUT_S = 90       # a primeira chamada acorda o Render (~1 min)
MAX_ITENS = 6        # itens falados no resumo; o resto vira "e mais N"
JUNTAR_ATE_MIN = 30  # blocos com o mesmo título separados por até isto viram um só


class ErroRoutinely(RuntimeError):
    def __init__(self, codigo: str, mensagem: str = ""):
        super().__init__(mensagem or codigo)
        self.codigo = codigo  # "token", "limite", "rede", "resposta"


# ---------------------------------------------------------------------------
# Credenciais
# ---------------------------------------------------------------------------

def ler_env(caminho: Path) -> dict[str, str]:
    """CHAVE=valor por linha (# comenta; aspas simples/duplas em volta saem)."""
    valores: dict[str, str] = {}
    if not caminho.is_file():
        return valores
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        valores[chave.strip().removeprefix("export ").strip()] = valor.strip().strip("'\"")
    return valores


def credenciais(pasta: Path) -> tuple[str, str] | None:
    """(api, token) do ambiente ou de <pasta>/.env; None se faltar algum."""
    arquivo = pasta / ".env"
    env = ler_env(arquivo)
    api = os.environ.get("ROUTINELY_API") or env.get("ROUTINELY_API", "")
    token = os.environ.get("ROUTINELY_TOKEN") or env.get("ROUTINELY_TOKEN", "")
    if not api or not token:
        return None
    if arquivo.is_file() and arquivo.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        print("  ⚠ o .env pode ser lido por outros usuários; rode: chmod 600 .env")
    return api.rstrip("/"), token


def _validar_api(api: str) -> str:
    p = urllib.parse.urlsplit(api)
    local = p.hostname in ("127.0.0.1", "localhost", "::1")
    if p.scheme != "https" and not (p.scheme == "http" and local):
        raise ValueError("ROUTINELY_API precisa ser https://")
    return api


# ---------------------------------------------------------------------------
# Cliente com cache
# ---------------------------------------------------------------------------

class ClienteRoutinely:
    def __init__(self, api: str, token: str, *, atualizar_min: float = 30,
                 timeout_s: float = TIMEOUT_S):
        self.api = _validar_api(api)
        self._token = token
        self.atualizar_s = max(60.0, float(atualizar_min) * 60)
        self.timeout_s = float(timeout_s)
        self._cache: dict[str, tuple[float, dict]] = {}  # data -> (quando buscou, dados)
        self._lock = threading.Lock()
        self._mudou = threading.Condition(self._lock)
        self.desligado: str | None = None  # motivo ("token") depois de um 401
        self._parar = threading.Event()
        # Sem proxy do ambiente (como o resto do projeto); só HTTPS para a API configurada.
        self._abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def __repr__(self) -> str:  # nunca mostrar o token
        return f"ClienteRoutinely({self.api!r})"

    def buscar(self, dia: date) -> dict:
        """Busca na API (sem cache). Uma nova tentativa em 502/503/timeout."""
        if self.desligado:
            raise ErroRoutinely(self.desligado)
        url = f"{self.api}/integrations/today?date={dia.isoformat()}"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._token}",
                                                   "Accept": "application/json"})
        for tentativa in (1, 2):
            try:
                with self._abridor.open(req, timeout=self.timeout_s) as r:
                    dados = json.load(r)
                break
            except urllib.error.HTTPError as e:
                if e.code == 401:
                    self.desligado = "token"
                    raise ErroRoutinely("token", "token do Routinely recusado (401)") from None
                if e.code == 429:
                    raise ErroRoutinely("limite", "limite de chamadas do Routinely (429)") from None
                if e.code in (502, 503, 504) and tentativa == 1:
                    relogio.sleep(5)
                    continue
                raise ErroRoutinely("resposta", f"Routinely respondeu {e.code}") from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if tentativa == 1:
                    relogio.sleep(5)
                    continue
                raise ErroRoutinely("rede", f"Routinely fora do ar ({type(e).__name__})") from None
            except ValueError:
                raise ErroRoutinely("resposta", "resposta do Routinely não é JSON") from None
        if not isinstance(dados, dict) or not isinstance(dados.get("blocks", []), list):
            raise ErroRoutinely("resposta", "resposta do Routinely fora do formato")
        with self._mudou:
            self._cache[dia.isoformat()] = (relogio.monotonic(), dados)
            self._mudou.notify_all()
        return dados

    def em_cache(self, dia: date, max_idade_s: float | None = None) -> dict | None:
        with self._lock:
            item = self._cache.get(dia.isoformat())
        if item is None:
            return None
        idade = relogio.monotonic() - item[0]
        return item[1] if max_idade_s is None or idade <= max_idade_s else None

    def obter(self, dia: date, espera_s: float = 8.0) -> dict | None:
        """Cache recente (até 2x o intervalo de atualização) ou busca com espera curta
        numa thread. None se não chegar a tempo (a busca continua e enche o cache)."""
        dados = self.em_cache(dia, 2 * self.atualizar_s)
        if dados is not None or self.desligado:
            return dados
        threading.Thread(target=self._buscar_quieto, args=(dia,), daemon=True).start()
        fim = relogio.monotonic() + espera_s
        with self._mudou:
            while relogio.monotonic() < fim:
                item = self._cache.get(dia.isoformat())
                if item is not None:
                    return item[1]
                self._mudou.wait(timeout=max(0.0, fim - relogio.monotonic()))
        return None

    def _buscar_quieto(self, dia: date) -> None:
        try:
            self.buscar(dia)
        except ErroRoutinely as e:
            print(f"  ⚠ {e}")

    def iniciar(self, hoje) -> None:
        """Thread que mantém o dia de hoje no cache (`hoje()` devolve a data no fuso)."""
        def rodar() -> None:
            espera = 0.0
            while not self._parar.wait(espera):
                if self.desligado:
                    return
                dia = hoje()
                if self.em_cache(dia, self.atualizar_s) is None:
                    try:
                        self.buscar(dia)
                        espera = 60.0
                    except ErroRoutinely as e:
                        print(f"  ⚠ {e}")
                        espera = 60.0 if e.codigo == "limite" else 120.0
                else:
                    espera = 60.0
        threading.Thread(target=rodar, name="routinely", daemon=True).start()

    def parar(self) -> None:
        self._parar.set()


# ---------------------------------------------------------------------------
# Resumo falado
# ---------------------------------------------------------------------------

def _hm(valor: str) -> time:
    h, m = (int(x) for x in str(valor).split(":"))
    return time(0, 0) if h == 24 else time(h, m)  # "24:00" = fim do dia


def _minutos(valor: str) -> int:
    h, m = (int(x) for x in str(valor).split(":"))
    return h * 60 + m


def linha_do_tempo(dados: dict, aulas: list[Aula] | None, dia: date,
                   a_partir_de: int | None = None) -> list[tuple[int, int, str]]:
    """[(início, fim, título)] em minutos, ordenado: compromissos, blocos não concluídos
    (os vizinhos de mesmo título juntos) e aulas do agenda.toml que não coincidam com
    um compromisso. `a_partir_de` (minutos) tira o que já terminou."""
    itens: list[tuple[int, int, str]] = []
    for c in dados.get("commitments", []) or []:
        try:
            itens.append((_minutos(c["start"]), _minutos(c["end"]), str(c["title"])))
        except (KeyError, ValueError, TypeError):
            continue
    blocos: list[tuple[int, int, str]] = []
    for b in dados.get("blocks", []) or []:
        if b.get("done"):
            continue
        try:
            blocos.append((_minutos(b["start"]), _minutos(b["end"]), str(b["title"])))
        except (KeyError, ValueError, TypeError):
            continue
    blocos.sort()
    juntos: list[tuple[int, int, str]] = []
    for ini, fim, titulo in blocos:
        if juntos and juntos[-1][2] == titulo and ini - juntos[-1][1] <= JUNTAR_ATE_MIN:
            juntos[-1] = (juntos[-1][0], max(fim, juntos[-1][1]), titulo)
        else:
            juntos.append((ini, fim, titulo))
    itens += juntos
    inicios = {i[0] for i in itens}
    for a in aulas or []:
        if a.dia == dia.weekday():
            ini = a.inicio.hour * 60 + a.inicio.minute
            if ini not in inicios:  # já está no Routinely como compromisso
                itens.append((ini, a.fim.hour * 60 + a.fim.minute, a.nome))
    if a_partir_de is not None:
        itens = [i for i in itens if i[1] > a_partir_de]
    return sorted(itens)


def _hora(minutos: int) -> time:
    return time(0, 0) if minutos >= 24 * 60 else time(minutos // 60, minutos % 60)


def resumo(dados: dict | None, aulas: list[Aula] | None, dia: date, rotulo: str = "Hoje",
           a_partir_de: int | None = None,
           janela: tuple[int, int, str] | None = None) -> str:
    """Frase curta: 'Hoje o senhor tem X das nove às dez horas e Y das catorze às dezesseis.'

    `janela` (agenda.periodo): só o que cruza o período, com o rótulo dele
    ('Hoje à noite o senhor tem ...'); a lista de prazos sai, pois não tem horário."""
    if dados is None:
        return "Não consegui ver sua rotina no Routinely agora, senhor."
    itens = linha_do_tempo(dados, aulas, dia, a_partir_de)
    if janela is not None:
        itens = [i for i in itens if i[0] < janela[1] and i[1] > janela[0]]
        rotulo = f"{rotulo} {janela[2]}"
    falados = [f"{t} {_com_preposicao('de', _hora(i))} {_com_preposicao('a', _hora(f))}"
               for i, f, t in itens[:MAX_ITENS]]
    if len(itens) > MAX_ITENS:
        resto = len(itens) - MAX_ITENS
        falados.append(f"mais {extenso(resto) if resto < 60 else resto} "
                       f"{'compromisso' if resto == 1 else 'compromissos'}")
    titulos = {t for _, _, t in itens}
    tarefas = [str(t.get("title")) for t in dados.get("tasksDue", []) or []
               if not t.get("done") and t.get("title") and str(t.get("title")) not in titulos]
    partes = []
    if falados:
        lista = falados[0] if len(falados) == 1 else ", ".join(falados[:-1]) + " e " + falados[-1]
        partes.append(f"{rotulo} o senhor tem {lista}.")
    else:
        partes.append(f"{rotulo} o senhor não tem nada marcado"
                      f"{' a partir de agora' if a_partir_de is not None and janela is None else ''}.")
    if tarefas and janela is None:
        partes.append(("Prazo hoje: " if rotulo == "Hoje" else "Prazo: ")
                      + (tarefas[0] if len(tarefas) == 1 else ", ".join(tarefas[:-1])
                         + " e " + tarefas[-1]) + ".")
    return " ".join(partes)


def lista_completa(dados: dict | None, aulas: list[Aula] | None, dia: date,
                   rotulo: str = "Hoje") -> str:
    """Todos os itens do dia, para a memória da sessão (o LLM responde "qual é o outro
    compromisso?" com o dado real, em vez de inventar). Não vai para o log."""
    if dados is None:
        return ""
    itens = linha_do_tempo(dados, aulas, dia)
    lista = "; ".join(f"{t} {i // 60:02d}:{i % 60:02d}–{f // 60:02d}:{f % 60:02d}"
                      for i, f, t in itens) or "nada marcado"
    tarefas = [str(t.get("title")) for t in dados.get("tasksDue", []) or []
               if not t.get("done") and t.get("title")]
    prazo = f" Prazos: {', '.join(tarefas)}." if tarefas else ""
    return (f"(Agenda completa de {rotulo.lower()}, e não há mais nada nela: {lista}.{prazo} "
            "Jarvis só lê a agenda; não adiciona nem muda compromissos.)")


# ---------------------------------------------------------------------------
# Primeira sessão do dia
# ---------------------------------------------------------------------------

def arquivo_estado() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "jarvis-claps" / "ultimo_resumo"


def ja_resumiu(dia: date, caminho: Path | None = None) -> bool:
    caminho = caminho or arquivo_estado()
    try:
        return caminho.read_text().strip() == dia.isoformat()
    except OSError:
        return False


def marcar_resumo(dia: date, caminho: Path | None = None) -> None:
    caminho = caminho or arquivo_estado()
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(dia.isoformat() + "\n")  # só a data; nada da rotina


def cliente(cfg: dict, pasta: Path) -> ClienteRoutinely | None:
    r = cfg.get("routinely", {})
    if not r.get("ativo", False):
        return None
    cred = credenciais(pasta)
    if cred is None:
        print("  ⚠ [routinely] ativo, mas faltam ROUTINELY_API/ROUTINELY_TOKEN no .env")
        return None
    try:
        return ClienteRoutinely(*cred, atualizar_min=float(r.get("atualizar_min", 30)))
    except ValueError as e:
        print(f"  ⚠ Routinely ignorado: {e}")
        return None


def amanha(dia: date) -> date:
    return dia + timedelta(days=1)


def agora_minutos(agora: datetime) -> int:
    return agora.hour * 60 + agora.minute
