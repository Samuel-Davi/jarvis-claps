"""Dados do painel do celular (GET /painel.json da tela): hora, tempo, agenda e lembretes.

Só leitura e nunca espera a rede da rotina: a agenda vem do cache do Routinely (a thread
dele atualiza a cada `atualizar_min`) mais as aulas do agenda.toml; o tempo vem da
Open-Meteo com o cache de tempo.py. Uma fonte fora do ar vira `null` no JSON.

Os títulos da rotina e o texto dos lembretes só vão para o JSON com
[painel] mostrar_textos = true; senão o painel mostra só os horários.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from jarvis_claps.integracoes import routinely
from jarvis_claps.integracoes import tempo

_DIAS = ("segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo")
_MESES = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto",
          "setembro", "outubro", "novembro", "dezembro")


def _hm(minutos: int) -> str:
    return f"{minutos // 60:02d}:{minutos % 60:02d}"


def _tempo(cfg: dict) -> dict | None:
    if not cfg.get("tempo", {}).get("ativo", False):
        return None
    try:
        dados = tempo.consultar(cfg)
    except tempo.ErroTempo:
        return None
    atual = dados.get("current") if isinstance(dados.get("current"), dict) else {}
    diario = dados.get("daily") if isinstance(dados.get("daily"), dict) else {}
    out = {
        "agora": tempo._numero(atual.get("temperature_2m")),
        "descricao": tempo._descricao_wmo(atual.get("weather_code")),
        "maxima": tempo._numero(tempo._item_lista(diario, "temperature_2m_max", 0)),
        "minima": tempo._numero(tempo._item_lista(diario, "temperature_2m_min", 0)),
        "chuva": tempo._numero(tempo._item_lista(diario, "precipitation_probability_max", 0)),
    }
    return out if any(v is not None for v in out.values()) else None


def _agenda(cliente, aulas, agora: datetime, textos: bool, max_itens: int) -> list[dict]:
    dados = cliente.em_cache(agora.date()) if cliente is not None else None
    if dados is None and not aulas:
        return []
    itens = routinely.linha_do_tempo(dados or {}, aulas, agora.date(),
                                     a_partir_de=routinely.agora_minutos(agora))
    return [{"inicio": _hm(ini), "fim": _hm(fim), "titulo": titulo if textos else None}
            for ini, fim, titulo in itens[:max_itens]]


def _lembretes(repo, agora: datetime, textos: bool, max_itens: int) -> list[dict] | None:
    if repo is None:
        return None
    limite = (agora + timedelta(days=1)).date()
    saida = []
    for item in repo.listar_pendentes():
        dt = datetime.fromtimestamp(item.quando, tz=agora.tzinfo)
        if dt < agora or dt.date() > limite:
            continue
        saida.append({"hora": dt.strftime("%H:%M"), "amanha": dt.date() != agora.date(),
                      "texto": item.texto if textos else None})
        if len(saida) == max_itens:
            break
    return saida


def dados(cfg: dict, agora: datetime, *, repo_lembretes=None, cliente_routinely=None,
          aulas=None) -> dict:
    """JSON do painel. Cada parte que falhar vira null sem derrubar as outras."""
    p = cfg.get("painel", {})
    textos = bool(p.get("mostrar_textos", False))
    max_itens = max(1, min(10, int(p.get("max_itens", 5))))
    saida: dict = {
        "hora": agora.strftime("%H:%M"),
        "data": f"{_DIAS[agora.weekday()]}, {agora.day} de {_MESES[agora.month - 1]}",
        "textos": textos,
    }
    try:
        saida["tempo"] = _tempo(cfg)
    except Exception as e:  # o painel nunca derruba a tela
        print(f"  ⚠ painel: tempo falhou ({type(e).__name__})")
        saida["tempo"] = None
    try:
        saida["agenda"] = _agenda(cliente_routinely, aulas, agora, textos, max_itens)
    except Exception as e:
        print(f"  ⚠ painel: agenda falhou ({type(e).__name__})")
        saida["agenda"] = None
    try:
        saida["lembretes"] = _lembretes(repo_lembretes, agora, textos, max_itens)
    except Exception as e:
        print(f"  ⚠ painel: lembretes falharam ({type(e).__name__})")
        saida["lembretes"] = None
    return saida
