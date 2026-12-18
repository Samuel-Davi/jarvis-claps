"""Detecção de palmas (DetectorPalmas, Interruptor) e o modo --calibrar."""

from __future__ import annotations

import sys
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:  # módulos irmãos, mesmo com python -I
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import math

import numpy as np

from configuracao import salvar_valores  # noqa: E402
from microfone import Microfone, MedianaMovel, medir, suavizar  # noqa: E402


# ---------------------------------------------------------------------------
# Detecção de palmas
# ---------------------------------------------------------------------------

def limiar_palmas(cfg: dict, mic=None) -> float:
    """[palmas] limiar_sem_fone quando `mic` (um Microfone já aberto) caiu no microfone
    interno ([audio] microfone_sem_fone); senão [palmas] limiar. O interno fica junto do
    teclado e da mesa: com o limiar do fone, teclas e sílabas fortes viram "duas palmas"."""
    p = cfg["palmas"]
    sem_fone = getattr(mic, "sem_fone", "")
    if sem_fone and getattr(mic, "alvo", "") == sem_fone and "limiar_sem_fone" in p:
        return float(p["limiar_sem_fone"])
    return float(p["limiar"])


class DetectorPalmas:
    """Duas palmas = dois picos curtos acima do limiar, separados por [min, max] s.

    Ao detectar, `picos` guarda o maior valor de cada uma das duas palmas (para o log)."""

    def __init__(self, cfg: dict):
        p = cfg["palmas"]
        self.limiar = float(p["limiar"])
        self.dur_max = p["duracao_max_ms"] / 1000
        self.int_min = float(p["intervalo_min_s"])
        self.int_max = float(p["intervalo_max_s"])
        self.picos: tuple[float, float] | None = None
        self.reiniciar()

    def reiniciar(self) -> None:
        self.inicio_pico: float | None = None
        self.pico_longo = False
        self.ultima_palma: float | None = None
        self._pico_max = 0.0  # maior pico da palma em curso
        self._pico_ultima = 0.0  # maior pico da palma anterior

    def processar(self, pico: float, t: float) -> bool:
        """Recebe o pico do bloco que começa em `t`. Retorna True ao detectar duas palmas."""
        if pico >= self.limiar:
            self._pico_max = max(self._pico_max, pico)
            if self.inicio_pico is None:
                self.inicio_pico = t
            elif t - self.inicio_pico > self.dur_max:
                self.pico_longo = True  # som sustentado (fala, música): não é palma
            return False

        if self.inicio_pico is None:
            return False
        inicio, longo, valor = self.inicio_pico, self.pico_longo, self._pico_max
        self.inicio_pico, self.pico_longo, self._pico_max = None, False, 0.0
        if longo:
            self.ultima_palma = None
            return False

        if self.ultima_palma is not None:
            intervalo = inicio - self.ultima_palma
            if intervalo < self.int_min:
                return False  # eco/rebote da mesma palma
            if intervalo <= self.int_max:
                self.ultima_palma = None
                self.picos = (self._pico_ultima, valor)
                return True
        self.ultima_palma = inicio
        self._pico_ultima = valor
        return False


class Interruptor:
    """Decide, bloco a bloco, se o senhor interrompeu o Jarvis (falando ou pensando).

    "palmas": duas palmas ([interrupcao] palmas). "voz": RMS suavizado >= limiar_voz por
    voz_min_s seguidos, só quando `voz` (com o fone: o microfone não ouve o alto-falante).
    O primeiro `ignorar_s` é ignorado (começo da fala do Jarvis). Guarda o maior RMS
    suavizado visto (`rms_max`), para calibrar o limiar pelo -v.
    """

    def __init__(self, cfg: dict, voz: bool, taxa: int, amostras_bloco: int,
                 limiar_palmas: float | None = None):
        it = cfg.get("interrupcao", {})
        self.palmas = DetectorPalmas(cfg) if it.get("palmas", True) else None
        if self.palmas is not None and limiar_palmas is not None:
            self.palmas.limiar = limiar_palmas
        self.voz = voz
        self.limiar = float(it.get("limiar_voz", 0.045))
        bloco_s = amostras_bloco / taxa
        self.min_blocos = max(1, math.ceil(float(it.get("voz_min_s", 0.3)) / bloco_s))
        self.ignorar_s = float(it.get("ignorar_s", 0.3))
        self.mm = MedianaMovel(int(cfg["gravacao"]["suavizacao_blocos"]))
        self.t0: float | None = None
        self.seguidos = 0
        self.rms_max = 0.0

    def processar(self, bloco: np.ndarray, t: float) -> str | None:
        if self.t0 is None:
            self.t0 = t
        pico, rms = medir(bloco)
        suave = self.mm.adicionar(rms)
        if t - self.t0 < self.ignorar_s:
            return None
        self.rms_max = max(self.rms_max, suave)
        if self.palmas is not None and self.palmas.processar(pico, t):
            return "palmas"
        if self.voz:
            self.seguidos = self.seguidos + 1 if suave >= self.limiar else 0
            if self.seguidos >= self.min_blocos:
                return "voz"
        return None


def _maiores_picos(picos: list[tuple[float, float]], n: int, separacao: float) -> list[float]:
    """Os `n` maiores picos separados por pelo menos `separacao` segundos."""
    escolhidos: list[tuple[float, float]] = []
    for t, p in sorted(picos, key=lambda x: -x[1]):
        if all(abs(t - te) >= separacao for te, _ in escolhidos):
            escolhidos.append((t, p))
            if len(escolhidos) == n:
                break
    return [p for _, p in escolhidos]


def modo_calibrar(cfg: dict, caminho: Path, salvar: bool) -> None:
    def coletar(segundos: float) -> list[tuple[float, float, float]]:
        # Um Microfone novo por fase: enquanto o input() espera, nenhum pw-record
        # fica enchendo o pipe com áudio velho.
        dados = []
        with Microfone(cfg) as mic:
            mic.descartar(float(cfg["gravacao"]["descartar_abertura_s"]))
            print("   gravando…", flush=True)
            fim = mic.tempo + segundos
            while mic.tempo < fim:
                t = mic.tempo
                pico, rms = medir(mic.ler_bloco())
                dados.append((t, pico, rms))
        print("   ok")
        return dados

    n_suav = int(cfg["gravacao"]["suavizacao_blocos"])
    print(f"Cada fase descarta {cfg['gravacao']['descartar_abertura_s']} s ao abrir o microfone;"
          " comece só quando aparecer 'gravando…'.")
    input("1/3 Fique em silêncio (ambiente normal) e tecle Enter; medindo 3 s...")
    ambiente = coletar(3.0)
    input("2/3 Tecle Enter e, ao ver 'gravando…', bata 3 palmas espaçadas (5 s)...")
    palmas = coletar(5.0)
    input("3/3 Tecle Enter e, ao ver 'gravando…', fale uma frase normal (4 s)...")
    fala = coletar(4.0)

    # Pico: usa o máximo do ambiente (qualquer ruído acima dele dispararia palmas).
    # RMS: usa a série suavizada, a mesma que gravar_fala usa para decidir.
    amb_pico = max(p for _, p, _ in ambiente)
    amb_suave = suavizar([r for _, _, r in ambiente], n_suav)
    fala_suave = suavizar([r for _, _, r in fala], n_suav)
    amb_p90, amb_max = float(np.percentile(amb_suave, 90)), max(amb_suave)
    fala_p50, fala_p90 = (float(v) for v in np.percentile(fala_suave, [50, 90]))
    top = _maiores_picos([(t, p) for t, p, _ in palmas], 3, 0.15)
    palma_min = min(top) if top else 0.0

    print(f"\n  Ambiente: pico máx {amb_pico:.3f}; RMS suavizado p90 {amb_p90:.4f}, máx {amb_max:.4f}")
    print(f"  Palmas:   picos {', '.join(f'{p:.3f}' for p in top)} (menor {palma_min:.3f})")
    print(f"  Fala:     RMS suavizado p50 {fala_p50:.4f}, p90 {fala_p90:.4f}")

    if amb_p90 >= fala_p50:
        print("\n  ⚠ O ruído (p90) não fica abaixo da fala (p50): não dá para separar silêncio"
              " de fala. Aproxime-se do microfone, aumente o ganho ou reduza o ruído."
              " Nenhum valor sugerido.")
        return
    if palma_min <= amb_pico * 1.2:
        print("\n  ⚠ As palmas quase não se destacam do ruído. Aproxime-se do microfone,"
              " aumente o ganho ou reduza o ruído e calibre de novo. Nada foi salvo.")
        return
    limiar = min(0.95, max(0.05, amb_pico + 0.5 * (palma_min - amb_pico)))
    silencio = (amb_p90 + fala_p90) / 2
    print(f"\n  Sugestão: limiar = {limiar:.3f}   silencio_rms = {silencio:.3f}")
    if amb_max >= silencio:
        print(f"  ⚠ Picos do ambiente ({amb_max:.3f}) passam do silencio_rms sugerido:"
              " ruídos podem prolongar a gravação ou iniciar fala falsa.")
    if salvar:
        salvar_valores(caminho, {"limiar": limiar, "silencio_rms": silencio})
        print(f"  Salvo em {caminho}")
    else:
        print("  (use --salvar para gravar esses valores no config)")
