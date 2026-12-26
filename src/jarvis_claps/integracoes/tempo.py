"""Previsão do tempo local via Open-Meteo (sem chave de API e sem abrir navegador).

Só a latitude, a longitude e o fuso da cidade configurada em [tempo] / [servidor]
saem para a rede — a fala do usuário nunca é enviada. Cache em memória por `cache_min`.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jarvis_claps.caminhos import RAIZ
from jarvis_claps.integracoes.routinely import ler_env
from jarvis_claps.sessao.regras import normalizar

URL_API = "https://api.open-meteo.com/v1/forecast"
URL_AR = "https://air-quality-api.open-meteo.com/v1/air-quality"
URL_GOOGLE_AR = "https://airquality.googleapis.com/v1/currentConditions:lookup"
GOOGLE_MAX_MES_PADRAO = 8000  # margem de segurança abaixo dos 10.000 grátis/mês
ERRO_FALADO = "Não consegui ver a previsão agora, senhor."
ERRO_AR = "Não consegui ver a qualidade do ar agora, senhor."


class ErroTempo(RuntimeError):
    """Falha ao consultar ou interpretar a previsão da Open-Meteo."""


# Códigos WMO da Open-Meteo -> descrição curta em português falado.
WMO: dict[int, str] = {
    0: "céu limpo",
    1: "predominantemente limpo",
    2: "parcialmente nublado",
    3: "céu nublado",
    45: "neblina",
    48: "neblina",
    51: "garoa fraca",
    53: "garoa",
    55: "garoa forte",
    56: "garoa congelante",
    57: "garoa congelante",
    61: "chuva fraca",
    63: "chuva moderada",
    65: "chuva forte",
    66: "chuva congelante",
    67: "chuva congelante",
    71: "neve fraca",
    73: "neve",
    75: "neve forte",
    77: "neve",
    80: "pancadas de chuva",
    81: "pancadas de chuva",
    82: "pancadas fortes de chuva",
    85: "pancadas de neve",
    86: "pancadas de neve",
    95: "trovoada",
    96: "trovoada com granizo",
    99: "trovoada com granizo",
}

_HARDWARE = frozenset({
    "gpu", "cpu", "processador", "placa", "video", "pc", "computador",
    "maquina", "notebook", "ssd", "hd", "disco", "memoria", "ram", "bateria",
})
_OUTROS_DIAS = frozenset({
    "segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo", "semana",
})
_LUGARES_LOCAIS = frozenset({
    "manaus", "aqui", "casa", "fora", "rua", "graus", "celsius", "cidade", "regiao",
    "momento", "noite", "tarde", "manha", "madrugada", "hoje", "amanha", "agora",
})

_PADROES_AR = (
    re.compile(r"\bqualidade\s+do\s+ar\b"),
    re.compile(r"\bcomo\s+(?:e\s+que\s+)?(?:esta|ta|fica|vai\s+ficar)\s+(?:o\s+ar|a\s+fumaca|a\s+poluicao)\b"),
    re.compile(r"\b(?:tem|ha|esta\s+com|ta\s+com)\s+(?:muita\s+)?(?:fumaca|poluicao)\b"),
    re.compile(r"\b(?:nivel|indice)\s+(?:de\s+|da\s+)?(?:fumaca|poluicao|ar)\b"),
    re.compile(r"\b(?:aqi|pm\s*2\s*5)\b"),
)

_PADROES_TEMPO = (
    re.compile(r"\bcomo\s+(?:e\s+que\s+)?(?:esta|ta|fica|vai\s+ficar|vai\s+estar|vai\s+ser)\s+o\s+(?:tempo|clima)\b"),
    re.compile(r"\bqual\s+(?:e\s+)?o\s+(?:tempo|clima)\b"),
    re.compile(r"\bprevisao\s+(?:do\s+tempo|de\s+tempo|do\s+clima|de\s+chuva)\b"),
    re.compile(r"\bqual\s+(?:e\s+)?a\s+previsao\b"),
    re.compile(r"\b(?:vai|sera\s+que\s+vai|pode|tem\s+chance\s+de|ha\s+chance\s+de|tem\s+previsao\s+de)\s+chover\b"),
    re.compile(r"\b(?:tem|ha|qual\s+(?:e\s+)?a)\s+(?:chance|probabilidade)\s+de\s+chuva\b"),
    re.compile(r"\b(?:esta|ta)\s+chovendo\b"),
    re.compile(r"\b(?:qual\s+(?:e\s+)?a|como\s+(?:e\s+que\s+)?(?:esta|ta)\s+a)\s+temperatura\b"),
    re.compile(r"\bquantos\s+graus\s+(?:esta|ta|faz|esta\s+fazendo|ta\s+fazendo|vai\s+fazer|fazendo)\b"),
    re.compile(r"\bqual\s+(?:e\s+)?a\s+(?:maxima|minima)\b"),
    re.compile(r"\b(?:esta|ta)\s+(?:fazendo\s+)?(?:muito\s+)?(?:calor|frio|quente)\b"),
)
_OUTRA_CIDADE = re.compile(r"\b(?:em|no|na)\s+([a-z]+)\b")


def intencao(texto: str, cidade: str = "Manaus") -> str | None:
    """Retorna 'agora', 'hoje', 'amanha', 'ar' ou None se não for pergunta sobre tempo/ar local."""
    norm = normalizar(texto)
    if not norm:
        return None
    palavras = set(norm.split())
    if palavras & _HARDWARE:
        return None
    eh_ar = any(p.search(norm) for p in _PADROES_AR)
    eh_tempo = not eh_ar and any(p.search(norm) for p in _PADROES_TEMPO)
    if not (eh_ar or eh_tempo):
        return None
    # Não responde com a previsão de hoje/amanhã quando perguntarem de outro dia da semana.
    if palavras & _OUTROS_DIAS:
        return None
    locais = _LUGARES_LOCAIS | set(normalizar(cidade).split())
    # Se citar outra cidade explícita ("em São Paulo", "no Rio"), deixa para o LLM/pesquisa.
    for m in _OUTRA_CIDADE.finditer(norm):
        alvo = m.group(1)
        if alvo not in locais:
            return None
    if eh_ar:
        return "ar"
    if "amanha" in palavras:
        return "amanha"
    if palavras & {"hoje", "chover", "chuva", "previsao", "maxima", "minima"}:
        return "hoje"
    return "agora"


_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple[str, float, float, str], tuple[float, dict]] = {}


def limpar_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _numero(valor: object) -> int | None:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    return int(round(valor))


def _item_lista(dados: dict, chave: str, indice: int) -> object:
    lista = dados.get(chave)
    if isinstance(lista, list) and 0 <= indice < len(lista):
        return lista[indice]
    return None


def _descricao_wmo(codigo: object) -> str | None:
    if isinstance(codigo, bool) or not isinstance(codigo, (int, float)):
        return None
    return WMO.get(int(codigo))


def consultar(
    cfg: dict,
    *,
    agora: Callable[[], float] = time.monotonic,
    abrir_url: Callable[..., object] = urllib.request.urlopen,
) -> dict:
    """Consulta a Open-Meteo (com cache em memória) e devolve o JSON da previsão."""
    t = cfg.get("tempo", {})
    lat = float(t.get("latitude", -3.119))
    lon = float(t.get("longitude", -60.022))
    cidade = str(t.get("cidade", "Manaus")).strip() or "Manaus"
    timeout_s = max(0.5, float(t.get("timeout_s", 5)))
    cache_s = max(0.0, float(t.get("cache_min", 15)) * 60.0)
    fuso = str(cfg.get("servidor", {}).get("fuso") or "America/Manaus")

    chave = ("tempo", round(lat, 4), round(lon, 4), fuso)
    instante = agora()
    if cache_s > 0:
        with _CACHE_LOCK:
            item = _CACHE.get(chave)
            if item is not None and instante - item[0] < cache_s:
                return item[1]

    params = urllib.parse.urlencode({
        "latitude": f"{lat:.4f}",
        "longitude": f"{lon:.4f}",
        "current": "temperature_2m,weather_code",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "timezone": fuso,
        "forecast_days": 2,
    })
    req = urllib.request.Request(f"{URL_API}?{params}", headers={"User-Agent": "jarvis-claps"})
    try:
        with abrir_url(req, timeout=timeout_s) as resp:
            bruto = resp.read().decode("utf-8", errors="replace")
        dados = json.loads(bruto)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        raise ErroTempo(str(e)) from None

    if not isinstance(dados, dict) or ("current" not in dados and "daily" not in dados):
        raise ErroTempo("resposta inesperada da Open-Meteo")

    dados = {**dados, "_cidade": cidade}
    if cache_s > 0:
        with _CACHE_LOCK:
            _CACHE[chave] = (instante, dados)
    return dados


def responder(dados: dict, pergunta: str, cidade: str | None = None) -> str:
    """Monta uma frase falada a partir do JSON da Open-Meteo para 'agora', 'hoje' ou 'amanha'."""
    if not isinstance(dados, dict):
        return ERRO_FALADO
    local = (cidade or str(dados.get("_cidade") or "Manaus")).strip() or "Manaus"
    atual = dados.get("current") if isinstance(dados.get("current"), dict) else {}
    diario = dados.get("daily") if isinstance(dados.get("daily"), dict) else {}

    if pergunta == "amanha":
        tmax = _numero(_item_lista(diario, "temperature_2m_max", 1))
        tmin = _numero(_item_lista(diario, "temperature_2m_min", 1))
        chuva = _numero(_item_lista(diario, "precipitation_probability_max", 1))
        desc = _descricao_wmo(_item_lista(diario, "weather_code", 1))
        if tmax is None and tmin is None and chuva is None:
            return ERRO_FALADO
        partes: list[str] = []
        if desc:
            partes.append(desc)
        if tmax is not None and tmin is not None:
            partes.append(f"máxima de {tmax} e mínima de {tmin} graus")
        elif tmax is not None:
            partes.append(f"máxima de {tmax} graus")
        if chuva is not None:
            partes.append(f"{chuva}% de chance de chuva")
        return f"Amanhã em {local}, {', '.join(partes)}."

    temp_agora = _numero(atual.get("temperature_2m"))
    desc_agora = _descricao_wmo(atual.get("weather_code"))
    tmax_hoje = _numero(_item_lista(diario, "temperature_2m_max", 0))
    tmin_hoje = _numero(_item_lista(diario, "temperature_2m_min", 0))
    chuva_hoje = _numero(_item_lista(diario, "precipitation_probability_max", 0))
    desc_hoje = _descricao_wmo(_item_lista(diario, "weather_code", 0)) or desc_agora

    if pergunta == "hoje":
        partes_hoje: list[str] = []
        if desc_hoje:
            partes_hoje.append(desc_hoje)
        if tmax_hoje is not None and tmin_hoje is not None:
            partes_hoje.append(f"máxima de {tmax_hoje} e mínima de {tmin_hoje} graus")
        elif tmax_hoje is not None:
            partes_hoje.append(f"máxima de {tmax_hoje} graus")
        if chuva_hoje is not None:
            partes_hoje.append(f"{chuva_hoje}% de chance de chuva")
        if partes_hoje:
            frase = f"Hoje em {local}, {', '.join(partes_hoje)}"
            if temp_agora is not None:
                frase += f"; agora faz {temp_agora} graus"
            return frase + "."
        if temp_agora is None:
            return ERRO_FALADO

    # "agora" (padrão)
    if temp_agora is None:
        return ERRO_FALADO
    graus = "grau" if abs(temp_agora) == 1 else "graus"
    frase = f"Agora faz {temp_agora} {graus} em {local}"
    if desc_agora:
        frase += f", com {desc_agora}"
    extras: list[str] = []
    if tmax_hoje is not None:
        extras.append(f"máxima de {tmax_hoje}")
    if chuva_hoje is not None:
        extras.append(f"{chuva_hoje}% de chance de chuva")
    if extras:
        frase += f"; hoje {' e '.join(extras)}"
    return frase + "."


def _classificar_aqi(aqi: int) -> str:
    """Escala US AQI em português falado."""
    if aqi <= 50:
        return "boa"
    if aqi <= 100:
        return "moderada"
    if aqi <= 150:
        return "ruim para grupos sensíveis"
    if aqi <= 200:
        return "ruim"
    if aqi <= 300:
        return "muito ruim"
    return "perigosa"


def consultar_ar(
    cfg: dict,
    *,
    agora: Callable[[], float] = time.monotonic,
    abrir_url: Callable[..., object] = urllib.request.urlopen,
) -> dict:
    """Consulta a qualidade do ar na Open-Meteo (com cache em memória)."""
    t = cfg.get("tempo", {})
    lat = float(t.get("latitude", -3.119))
    lon = float(t.get("longitude", -60.022))
    cidade = str(t.get("cidade", "Manaus")).strip() or "Manaus"
    timeout_s = max(0.5, float(t.get("timeout_s", 5)))
    cache_s = max(0.0, float(t.get("cache_min", 15)) * 60.0)
    fuso = str(cfg.get("servidor", {}).get("fuso") or "America/Manaus")

    chave = ("ar", round(lat, 4), round(lon, 4), fuso)
    instante = agora()
    if cache_s > 0:
        with _CACHE_LOCK:
            item = _CACHE.get(chave)
            if item is not None and instante - item[0] < cache_s:
                return item[1]

    params = urllib.parse.urlencode({
        "latitude": f"{lat:.4f}",
        "longitude": f"{lon:.4f}",
        "current": "pm2_5,pm10,us_aqi",
        "timezone": fuso,
    })
    req = urllib.request.Request(f"{URL_AR}?{params}", headers={"User-Agent": "jarvis-claps"})
    try:
        with abrir_url(req, timeout=timeout_s) as resp:
            bruto = resp.read().decode("utf-8", errors="replace")
        dados = json.loads(bruto)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        raise ErroTempo(str(e)) from None

    if not isinstance(dados, dict) or not isinstance(dados.get("current"), dict):
        raise ErroTempo("resposta inesperada da Open-Meteo Air Quality")

    dados = {**dados, "_cidade": cidade}
    if cache_s > 0:
        with _CACHE_LOCK:
            _CACHE[chave] = (instante, dados)
    return dados


def responder_ar(dados: dict, cidade: str | None = None) -> str:
    """Monta frase falada sobre a qualidade do ar (US AQI e PM2,5)."""
    if not isinstance(dados, dict) or not isinstance(dados.get("current"), dict):
        return ERRO_AR
    local = (cidade or str(dados.get("_cidade") or "Manaus")).strip() or "Manaus"
    atual = dados["current"]
    aqi = _numero(atual.get("us_aqi"))
    pm25 = _numero(atual.get("pm2_5"))
    if aqi is None and pm25 is None:
        return ERRO_AR
    if aqi is not None:
        frase = f"A qualidade do ar em {local} está {_classificar_aqi(aqi)}, índice {aqi}"
        if pm25 is not None:
            frase += f", com PM 2,5 em {pm25} microgramas por metro cúbico"
        return frase + "."
    return f"Em {local}, o PM 2,5 está em {pm25} microgramas por metro cúbico."


def chave_google_ar(pasta: Path = RAIZ) -> str:
    """Lê GOOGLE_AIR_QUALITY_KEY do ambiente ou do `.env` (fora do git). Nunca imprime a chave."""
    return (
        os.environ.get("GOOGLE_AIR_QUALITY_KEY")
        or ler_env(pasta / ".env").get("GOOGLE_AIR_QUALITY_KEY", "")
    ).strip()


def _mes_atual(fuso: str, agora_dt: Callable[[], datetime] | None = None) -> str:
    if agora_dt is not None:
        return agora_dt().strftime("%Y-%m")
    try:
        return datetime.now(ZoneInfo(fuso)).strftime("%Y-%m") if fuso else datetime.now().strftime("%Y-%m")
    except (ZoneInfoNotFoundError, ValueError):
        return datetime.now().strftime("%Y-%m")


def _consumir_cota_google(
    arquivo: Path,
    limite: int,
    fuso: str,
    agora_dt: Callable[[], datetime] | None = None,
) -> bool:
    """Decrementa (registra) 1 uso da cota mensal em `cota_ar.json`.

    Relê o arquivo a cada chamada e grava antes do HTTP (contabilização pessimista) para
    nunca ultrapassar `limite` mesmo com reinícios ou timeouts.
    """
    if limite <= 0:
        return False
    mes = _mes_atual(fuso, agora_dt)
    with _CACHE_LOCK:
        usados = 0
        if arquivo.is_file():
            try:
                dados = json.loads(arquivo.read_text(encoding="utf-8"))
                if isinstance(dados, dict) and dados.get("mes") == mes:
                    usados = max(0, int(dados.get("usados", 0)))
            except (OSError, ValueError, TypeError):
                usados = 0
        if usados >= limite:
            return False
        novo = usados + 1
        tmp = arquivo.with_suffix(".json.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"mes": mes, "usados": novo}, f)
            os.replace(tmp, arquivo)
        except OSError:
            # Se não conseguir persistir o contador, recusa chamar a API paga por segurança.
            return False
        return True


def consultar_ar_google(
    cfg: dict,
    chave_api: str,
    *,
    pasta: Path = RAIZ,
    agora: Callable[[], float] = time.monotonic,
    agora_dt: Callable[[], datetime] | None = None,
    abrir_url: Callable[..., object] = urllib.request.urlopen,
) -> dict:
    """Consulta a Google Air Quality API (500 m, horária) com cache e teto mensal rígido."""
    if not chave_api:
        raise ErroTempo("Google Air Quality sem chave")
    t = cfg.get("tempo", {})
    lat = float(t.get("latitude", -3.119))
    lon = float(t.get("longitude", -60.022))
    cidade = str(t.get("cidade", "Manaus")).strip() or "Manaus"
    timeout_s = max(0.5, float(t.get("timeout_s", 5)))
    cache_s = max(0.0, float(t.get("cache_min", 15)) * 60.0)
    limite_mes = int(t.get("google_max_por_mes", GOOGLE_MAX_MES_PADRAO))
    fuso = str(cfg.get("servidor", {}).get("fuso") or "America/Manaus")

    chave = ("google_ar", round(lat, 4), round(lon, 4), fuso)
    instante = agora()
    if cache_s > 0:
        with _CACHE_LOCK:
            item = _CACHE.get(chave)
            if item is not None and instante - item[0] < cache_s:
                return item[1]

    if not _consumir_cota_google(pasta / "cota_ar.json", limite_mes, fuso, agora_dt):
        raise ErroTempo("cota mensal gratuita da Google Air Quality atingida")

    corpo_req = json.dumps({
        "location": {"latitude": round(lat, 4), "longitude": round(lon, 4)},
        "universalAqi": True,
        "extraComputations": ["POLLUTANT_CONCENTRATION", "LOCAL_AQI"],
        "languageCode": "pt-BR",
    }).encode("utf-8")
    req = urllib.request.Request(
        URL_GOOGLE_AR,
        data=corpo_req,
        headers={
            "Content-Type": "application/json",
            "X-Goog-Api-Key": chave_api,
            "User-Agent": "jarvis-claps",
        },
        method="POST",
    )
    try:
        with abrir_url(req, timeout=timeout_s) as resp:
            bruto = resp.read().decode("utf-8", errors="replace")
        dados = json.loads(bruto)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise ErroTempo("falha ao consultar Google Air Quality") from None

    if not isinstance(dados, dict) or not isinstance(dados.get("indexes"), list) or not dados["indexes"]:
        raise ErroTempo("resposta inesperada da Google Air Quality")

    resultado = {**dados, "_cidade": cidade, "_fuso": fuso, "_fonte": "google"}
    if cache_s > 0:
        with _CACHE_LOCK:
            _CACHE[chave] = (instante, resultado)
    return resultado


def _hora_iso_local(ts: object, fuso: str) -> str:
    """'2026-11-26T22:00:00Z' em America/Manaus -> '18h'."""
    if not isinstance(ts, str) or not ts:
        return ""
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is not None and fuso:
            dt = dt.astimezone(ZoneInfo(fuso))
    except (ValueError, ZoneInfoNotFoundError):
        return ""
    return f"{dt.hour}h" if dt.minute == 0 else f"{dt.hour}h{dt.minute:02d}"


def responder_ar_google(dados: dict, cidade: str | None = None, fuso: str | None = None) -> str:
    """Monta frase falada a partir da resposta da Google Air Quality API."""
    if not isinstance(dados, dict):
        return ERRO_AR
    indices = dados.get("indexes")
    if not isinstance(indices, list) or not indices:
        return ERRO_AR
    # Prefere índice local (escala brasileira/EPA: maior = pior); senão usa o Universal AQI (100 = melhor).
    escolhido = next((i for i in indices if isinstance(i, dict) and i.get("code") != "uaqi"), None)
    if escolhido is None:
        escolhido = next((i for i in indices if isinstance(i, dict)), None)
    if escolhido is None:
        return ERRO_AR

    local = (cidade or str(dados.get("_cidade") or "Manaus")).strip() or "Manaus"
    zona = fuso or str(dados.get("_fuso") or "America/Manaus")
    categoria = str(escolhido.get("category") or "").strip()
    aqi = _numero(escolhido.get("aqi"))
    eh_uaqi = escolhido.get("code") == "uaqi"

    pm25: int | None = None
    poluentes = dados.get("pollutants")
    if isinstance(poluentes, list):
        for p in poluentes:
            if isinstance(p, dict) and p.get("code") == "pm25":
                conc = p.get("concentration")
                if isinstance(conc, dict):
                    pm25 = _numero(conc.get("value"))
                break

    if not categoria and aqi is None and pm25 is None:
        return ERRO_AR

    if categoria:
        frase = f"Em {local}: {categoria}"
    else:
        frase = f"Qualidade do ar em {local}"
    if aqi is not None:
        frase += f", índice universal {aqi} de 100" if eh_uaqi else f", índice {aqi}"
    if pm25 is not None:
        frase += f", com PM 2,5 em {pm25} microgramas por metro cúbico"
    hora = _hora_iso_local(dados.get("dateTime"), zona)
    if hora:
        frase += f", atualizado às {hora}"
    return frase + "."


def atender(cfg: dict, pergunta: str, pasta: Path = RAIZ) -> str:
    """Consulta (com cache) e devolve a resposta falada, ou mensagem de erro amigável."""
    cidade = str(cfg.get("tempo", {}).get("cidade", "Manaus"))
    fuso = str(cfg.get("servidor", {}).get("fuso") or "America/Manaus")
    if pergunta == "ar":
        chave_api = chave_google_ar(pasta)
        if chave_api:
            try:
                dados_g = consultar_ar_google(cfg, chave_api, pasta=pasta)
                return responder_ar_google(dados_g, cidade=cidade, fuso=fuso)
            except ErroTempo:
                pass  # cota atingida ou falha -> cai para a Open-Meteo como reserva
        try:
            dados_ar = consultar_ar(cfg)
        except ErroTempo:
            return ERRO_AR
        return responder_ar(dados_ar, cidade=cidade)
    try:
        dados = consultar(cfg)
    except ErroTempo:
        return ERRO_FALADO
    return responder(dados, pergunta, cidade=cidade)
