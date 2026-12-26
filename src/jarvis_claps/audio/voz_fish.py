"""Voz do Fish Audio (nuvem, paga), com a voz local (Piper) como reserva.

POST https://api.fish.audio/v1/tts com format "pcm" devolve PCM 16-bit mono cru, em
pedaços (chunked): toca enquanto chega. A chave vem de FISH_API_KEY (ambiente ou o
`.env` desta pasta, fora do git) e nunca é impressa.

Quando o Fish não responde, a fala sai pela voz local:
- 402 (crédito acabou): pausa por `reverificar_h` horas e tenta de novo (o plano renova);
- 400/401/403/404 (chave ou voz errada): desliga até reiniciar o serviço;
- rede, timeout, 429 e 5xx: pausa por `pausa_falha_s` para não atrasar cada fala.
"""

from __future__ import annotations

import http.client
import json
import os
import stat
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np

from jarvis_claps.integracoes.routinely import ler_env

API = "https://api.fish.audio"
BLOCO_S = 0.1  # lê ~100 ms de áudio por vez


class SemFish(Exception):
    """Esta fala não sai pelo Fish; quem chama usa a voz local."""


class FishTTS:
    def __init__(self, cfg: dict, chave: str, verboso: bool = False,
                 abrir: Callable = urllib.request.urlopen,
                 relogio: Callable[[], float] = time.monotonic):
        self.cfg, self._chave, self.verboso = cfg, chave, verboso
        self._abrir, self._relogio = abrir, relogio
        self.taxa = int(cfg.get("sample_rate", 44100))
        self.timeout = float(cfg.get("timeout_s", 5))
        self._pausado_ate = 0.0
        self.desligado = False

    def disponivel(self) -> bool:
        return not self.desligado and self._relogio() >= self._pausado_ate

    def _pausar(self, segundos: float, motivo: str) -> None:
        self._pausado_ate = self._relogio() + segundos
        print(f"  ⚠ Fish Audio: {motivo}; voz local por {segundos / 60:.0f} min")

    def _desligar(self, motivo: str) -> None:
        self.desligado = True
        print(f"  ⚠ Fish Audio: {motivo}; voz local até reiniciar")

    def _pedido(self, caminho: str, corpo: dict | None = None) -> urllib.request.Request:
        cab = {"Authorization": f"Bearer {self._chave}"}
        if corpo is None:
            return urllib.request.Request(API + caminho, headers=cab)
        cab |= {"Content-Type": "application/json", "model": self.cfg.get("modelo", "s2.1-pro")}
        return urllib.request.Request(API + caminho, data=json.dumps(corpo).encode(),
                                      headers=cab, method="POST")

    def abrir(self, texto: str):
        """Abre o stream da fala; levanta SemFish (e ajusta a pausa) se não der."""
        corpo = {"text": texto, "format": "pcm", "sample_rate": self.taxa,
                 "latency": self.cfg.get("latencia", "balanced"), "normalize": True,
                 "language": "pt-BR"}
        if self.cfg.get("reference_id"):
            corpo["reference_id"] = self.cfg["reference_id"]
        velocidade = float(self.cfg.get("velocidade", 1.0))
        if velocidade != 1.0:
            corpo["prosody"] = {"speed": velocidade}
        try:
            return self._abrir(self._pedido("/v1/tts", corpo), timeout=self.timeout)
        except urllib.error.HTTPError as e:
            if e.code == 402:
                self._pausar(float(self.cfg.get("reverificar_h", 6)) * 3600, "sem crédito (402)")
            elif e.code in (400, 401, 403, 404):
                self._desligar(f"HTTP {e.code} (confira FISH_API_KEY e reference_id)")
            else:
                self._pausar(float(self.cfg.get("pausa_falha_s", 300)), f"HTTP {e.code}")
            raise SemFish from None
        except (OSError, http.client.HTTPException) as e:  # URLError e timeout são OSError
            self._pausar(float(self.cfg.get("pausa_falha_s", 300)),
                         f"sem resposta ({e.__class__.__name__})")
            raise SemFish from None

    def blocos(self, resp) -> Iterator[tuple[np.ndarray, bytes]]:
        """(float32 -1..1, bytes s16le) a cada ~100 ms; fecha a resposta no fim."""
        n = max(1, int(self.taxa * BLOCO_S)) * 2
        resto = b""
        try:
            while True:
                try:
                    dados = resp.read(n)
                except (OSError, http.client.HTTPException) as e:
                    print(f"  ⚠ Fish Audio: fala cortada ({e.__class__.__name__})")
                    return
                if not dados:
                    return
                dados = resto + dados
                corte = len(dados) // 2 * 2
                dados, resto = dados[:corte], dados[corte:]
                if dados:
                    pcm = np.frombuffer(dados, dtype="<i2")
                    yield pcm.astype(np.float32) / 32768.0, dados
        finally:
            resp.close()

    def credito(self) -> str:
        """Saldo de crédito da API (não gasta crédito)."""
        with self._abrir(self._pedido("/wallet/self/api-credit"), timeout=self.timeout) as r:
            return str(json.load(r).get("credit", "?"))


def chave(pasta: Path) -> str:
    arquivo = pasta / ".env"
    valor = os.environ.get("FISH_API_KEY") or ler_env(arquivo).get("FISH_API_KEY", "")
    if valor and arquivo.is_file() and arquivo.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        print("  ⚠ o .env pode ser lido por outros usuários; rode: chmod 600 .env")
    return valor


def cliente(cfg_voz: dict, pasta: Path, verboso: bool = False) -> FishTTS | None:
    """FishTTS se [voz.fish] ativo e houver chave; senão None (fica só a voz local)."""
    f = cfg_voz.get("fish", {})
    if not f.get("ativo", False):
        return None
    k = chave(pasta)
    if not k:
        print("  ⚠ [voz.fish] ativo, mas falta FISH_API_KEY no .env; usando a voz local")
        return None
    return FishTTS(f, k, verboso)
