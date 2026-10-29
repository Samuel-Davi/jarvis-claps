"""Microfone falso para os testes: mesma interface do claps.Microfone, sem pw-record.

Gera um padrão que se repete: `silencio_s` de silêncio, `fala_s` de "fala" (seno de
amplitude 0,1: RMS ~0,07, acima de silencio_rms, e pico abaixo do limiar das palmas)
e de novo silêncio. Com `fala_s=0`, só silêncio. `ritmo` > 0 dorme ritmo * duração de
cada bloco (simula o tempo real, mais rápido); 0 = sem espera.
"""

from __future__ import annotations

import time

import numpy as np


class MicrofoneFalso:
    abertos = 0  # quantas vezes algum microfone falso foi aberto (teste da reabertura)

    def __init__(self, cfg: dict, silencio_s: float = 1.0, fala_s: float = 0.6,
                 ritmo: float = 0.0):
        a = cfg["audio"]
        self.taxa = int(a["taxa_hz"])
        self.amostras_bloco = int(self.taxa * a["bloco_ms"] / 1000)
        self.bloco_s = self.amostras_bloco / self.taxa
        self.silencio_s, self.fala_s, self.ritmo = silencio_s, fala_s, ritmo
        self.amostras_lidas = 0
        self.aberto = False

    @property
    def tempo(self) -> float:
        return self.amostras_lidas / self.taxa

    def abrir(self) -> None:
        self.aberto = True
        self.amostras_lidas = 0
        MicrofoneFalso.abertos += 1

    def fechar(self) -> None:
        self.aberto = False

    def ler_bloco(self) -> np.ndarray:
        if not self.aberto:
            raise RuntimeError("microfone falso fechado")
        if self.ritmo:
            time.sleep(self.ritmo * self.bloco_s)
        t = self.tempo
        self.amostras_lidas += self.amostras_bloco
        ciclo = 2 * self.silencio_s + self.fala_s
        fase = t % ciclo if ciclo else 0.0
        if self.fala_s and self.silencio_s <= fase < self.silencio_s + self.fala_s:
            n = np.arange(self.amostras_bloco) + (self.amostras_lidas - self.amostras_bloco)
            return (0.1 * np.sin(2 * np.pi * 300 * n / self.taxa)).astype(np.float32)
        return np.zeros(self.amostras_bloco, dtype=np.float32)

    def descartar(self, segundos: float) -> None:
        fim = self.tempo + segundos
        while self.tempo < fim:
            self.ler_bloco()

    def __enter__(self):
        self.abrir()
        return self

    def __exit__(self, *exc):
        self.fechar()
