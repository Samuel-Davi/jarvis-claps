"""Síntese de voz: limpeza do texto, Piper (Voz), reserva no Fish (VozComReserva)."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Callable
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:  # módulos irmãos, mesmo com python -I
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402

import voz_fish  # noqa: E402
from configuracao import PASTA  # noqa: E402


# ---------------------------------------------------------------------------
# Voz (Piper TTS, local)
# ---------------------------------------------------------------------------

_RE_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_RE_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_RE_URL = re.compile(r"https?://\S+")
_RE_INICIO_LINHA = re.compile(r"^\s*(#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)", re.MULTILINE)
# Asterisco/sublinhado só como marcação (colados a palavra de um lado só): "3*4" e snake_case ficam.
_RE_MARCAS = re.compile(r"\*\*|__|~~|`+|(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w)")
_RE_SEPARADOR_TABELA = re.compile(r"[\s|:\-]+")
_INVISIVEIS = {"\ufe0e", "\ufe0f", "\u200d"}  # seletores de variação e ZWJ (emojis)


def limpar_para_fala(texto: str) -> str:
    """Remove pensamento, markdown, URLs, emojis e símbolos, deixando texto falável."""
    texto = _RE_THINK.sub(" ", texto)
    texto = _RE_LINK.sub(r"\1", texto)
    texto = _RE_URL.sub(" ", texto)
    texto = _RE_INICIO_LINHA.sub("", texto)
    texto = _RE_MARCAS.sub("", texto)
    texto = "".join(
        ch for ch in texto
        if ch not in _INVISIVEIS and unicodedata.category(ch) not in ("So", "Sk", "Cs", "Co")
    )
    linhas = []
    for linha in texto.splitlines():
        linha = linha.strip()
        if not linha or _RE_SEPARADOR_TABELA.fullmatch(linha):
            continue
        linha = linha.strip("|").replace("|", ",").strip()
        # Linha sem pontuação final vira frase, para o Piper pausar entre elas.
        linhas.append(linha if linha[-1] in ".!?…:;," else linha + ".")
    return re.sub(r"\s+([,.;:!?])", r"\1", re.sub(r"\s+", " ", " ".join(linhas))).strip()


def _encerrar(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


QUADRO_NIVEL_S = 0.05   # um nível de voz a cada 50 ms (~20 por segundo)
LATENCIA_PLAY_S = 0.12  # atraso aproximado entre escrever no pw-play e sair no alto-falante


def niveis_por_quadro(audio: np.ndarray, taxa: int, quadro_s: float = QUADRO_NIVEL_S) -> list[float]:
    """RMS de cada quadro de `quadro_s` no ritmo em que o áudio vai tocar, normalizado 0..1."""
    n = max(1, int(taxa * quadro_s))
    k = len(audio) // n
    if k == 0:
        return []
    q = np.asarray(audio[: k * n], dtype=np.float32).reshape(k, n)
    return np.minimum(1.0, np.sqrt((q * q).mean(axis=1)) / 0.25).round(3).tolist()


class _AgendaNiveis:
    """Publica o nível de cada quadro da fala no instante em que ele deve estar tocando.

    O pw-play recebe frases inteiras (o pipe guarda ~1,5 s), então o nível não pode
    sair na hora da escrita: cada quadro ganha um horário na linha do tempo da fala.
    """

    def __init__(self, ao_nivel: Callable[[float], None]):
        self._ao_nivel = ao_nivel
        self._fila: deque[tuple[float, float]] = deque()
        self._cond = threading.Condition()
        self._fim = False
        self._thread = threading.Thread(target=self._rodar, name="niveis-voz", daemon=True)
        self._thread.start()

    def agendar_bloco(self, audio: np.ndarray, taxa: int, fim_previsto: float) -> float:
        """Agenda os quadros do bloco depois do que já está na fila; retorna o novo fim."""
        inicio = max(time.monotonic() + LATENCIA_PLAY_S, fim_previsto)
        niveis = niveis_por_quadro(audio, taxa)
        with self._cond:
            self._fila.extend((inicio + i * QUADRO_NIVEL_S, v) for i, v in enumerate(niveis))
            self._cond.notify()
        return inicio + len(niveis) * QUADRO_NIVEL_S

    def encerrar(self) -> None:
        """Chamado quando a reprodução já acabou (ou foi interrompida): o que sobrou na
        fila está atrasado e é descartado; o zero final sai sempre por último."""
        with self._cond:
            self._fila.clear()
            self._fim = True
            self._cond.notify()
        self._thread.join(timeout=2)
        self._ao_nivel(0.0)

    def _rodar(self) -> None:
        while True:
            with self._cond:
                while not self._fila and not self._fim:
                    self._cond.wait()
                if not self._fila:
                    return
                instante, valor = self._fila[0]
                espera = instante - time.monotonic()
                if espera > 0:
                    self._cond.wait(espera)
                    continue
                self._fila.popleft()
            try:
                self._ao_nivel(valor)
            except Exception:  # a tela nunca pode derrubar a fala
                pass


TOM_MIN, TOM_MAX = 0.8, 1.0


class Voz:
    """Piper TTS local. Toca por pipe no pw-play, frase por frase; nada vai para o disco.

    `tom` < 1 deixa a voz mais grave: o pw-play toca a uma taxa menor que a do
    modelo (taxa * tom) e a síntese é acelerada na mesma proporção
    (length_scale * tom), para a duração final ficar parecida.
    """

    def __init__(self, cfg: dict, verboso: bool = False, tom: float | None = None,
                 velocidade: float | None = None, voz: str | None = None):
        v = cfg["voz"]
        nome = voz or v["modelo"]  # --voz sobrepõe [voz] modelo
        self.verboso = verboso
        tom = float(v.get("tom", 1.0) if tom is None else tom)
        velocidade = float(v.get("velocidade", 1.0) if velocidade is None else velocidade)
        if not TOM_MIN <= tom <= TOM_MAX:
            ajustado = min(TOM_MAX, max(TOM_MIN, tom))
            print(f"  ⚠ tom {tom} fora de [{TOM_MIN}, {TOM_MAX}]; usando {ajustado}")
            tom = ajustado
        if velocidade <= 0:
            raise RuntimeError(f"velocidade precisa ser > 0 (recebi {velocidade})")
        self.tom = tom
        if Path(nome).name != nome:
            raise RuntimeError(f"nome de voz inválido: {nome!r} (use só o nome, sem pasta)")
        pasta = PASTA / v.get("pasta", "voices")
        modelo = pasta / f"{nome}.onnx"
        if not modelo.is_file() or not modelo.with_suffix(".onnx.json").is_file():
            baixadas = sorted(p.stem for p in pasta.glob("*.onnx")
                              if p.with_suffix(".onnx.json").is_file()) if pasta.is_dir() else []
            raise RuntimeError(f"voz não encontrada: {modelo} (e o .onnx.json). "
                               f"Baixadas em {pasta}: {', '.join(baixadas) or 'nenhuma'}")
        try:
            from piper import PiperVoice, SynthesisConfig
        except ImportError as e:
            raise RuntimeError(f"piper-tts não está instalado no venv ({e})") from None
        if shutil.which("pw-play") is None:
            raise RuntimeError("pw-play não encontrado (precisa do PipeWire)")
        t0 = time.monotonic()
        self.voz = PiperVoice.load(str(modelo))
        self.taxa_modelo = int(self.voz.config.sample_rate)  # 22050 para pt_BR-faber-medium
        self.taxa = round(self.taxa_modelo * tom)  # taxa entregue ao pw-play
        self.syn = SynthesisConfig(length_scale=velocidade * tom,
                                   volume=float(v.get("volume", 1.0)))
        if verboso:
            print(f"  voz {nome} carregada em {time.monotonic() - t0:.2f}s "
                  f"({self.taxa_modelo} Hz); tom {tom:.2f} -> pw-play {self.taxa} Hz, "
                  f"velocidade {velocidade:.2f} -> length_scale {velocidade * tom:.3f}")

    def falar(self, texto: str, ao_nivel: Callable[[float], None] | None = None,
              parar: threading.Event | None = None) -> bool:
        """Fala e só retorna quando o áudio termina. Ctrl+C para a fala e propaga.

        Com `ao_nivel`, publica o nível (0..1) da voz a cada 50 ms, no ritmo da reprodução.
        Com `parar`, encerra o pw-play assim que o evento for setado (interrupção) e
        devolve True; senão False.
        """
        self.ultima_medida = None  # zera antes de qualquer retorno: o turno não reusa a anterior
        texto = limpar_para_fala(texto)
        if not texto:
            return False
        blocos = ((b.audio_float_array, b.audio_int16_bytes)
                  for b in self.voz.synthesize(texto, syn_config=self.syn))
        return self._tocar(blocos, self.taxa, ao_nivel, parar)

    def _tocar(self, blocos, taxa: int, ao_nivel: Callable[[float], None] | None = None,
               parar: threading.Event | None = None) -> bool:
        """Toca blocos (float32 -1..1, bytes s16le) a `taxa` Hz; mede e devolve se foi
        interrompida. Serve ao Piper e ao Fish Audio (VozComReserva)."""
        self.ultima_medida = None
        # Sessão própria: quem encerra o pw-play no Ctrl+C é o Python (em _encerrar).
        player = subprocess.Popen(
            ["pw-play", "--rate", str(taxa), "--channels", "1",
             "--format", "s16", "--raw", "-"],
            stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        assert player.stdin is not None
        t0 = time.monotonic()
        primeiro: float | None = None
        sintese = 0.0  # só o tempo gasto gerando áudio, sem a espera do pipe
        amostras = 0
        agenda = _AgendaNiveis(ao_nivel) if ao_nivel is not None else None
        fim_previsto = 0.0
        t_som: float | None = None  # quando o 1º áudio deve sair no alto-falante
        fim = threading.Event()
        if parar is not None:
            # Encerra o pw-play de outra thread: a escrita no pipe pode estar bloqueada
            # (cabe ~1,5 s de áudio), e a interrupção não deve esperar por ela.
            def _vigiar_parada() -> None:
                while not fim.is_set():
                    if parar.wait(0.05):
                        _encerrar(player)
                        return
            threading.Thread(target=_vigiar_parada, name="parar-voz", daemon=True).start()
        interrompida = lambda: parar is not None and parar.is_set()  # noqa: E731
        frases = iter(blocos)
        try:
            while not interrompida():
                t1 = time.monotonic()
                try:
                    bloco = next(frases)
                except StopIteration:
                    break
                sintese += time.monotonic() - t1
                if primeiro is None:
                    primeiro = time.monotonic() - t0
                    t_som = time.monotonic() + LATENCIA_PLAY_S
                if agenda is not None:
                    fim_previsto = agenda.agendar_bloco(bloco[0], taxa, fim_previsto)
                dados = bloco[1]
                amostras += len(dados) // 2
                try:
                    player.stdin.write(dados)
                    player.stdin.flush()
                except (BrokenPipeError, ValueError):
                    if interrompida():
                        break  # pw-play encerrado pela interrupção
                    raise
            try:
                player.stdin.close()
            except (BrokenPipeError, ValueError):
                if not interrompida():
                    raise
            player.wait()
            if agenda is not None:
                agenda.encerrar()
        except BaseException:
            _encerrar(player)
            if agenda is not None:
                agenda.encerrar()
            raise
        finally:
            fim.set()
            fechar = getattr(frases, "close", None)
            if fechar is not None:
                fechar()  # gerador do Fish: fecha a conexão se a fala parou no meio
        self.ultima_medida = {"primeiro_audio_s": primeiro, "sintese_s": sintese,
                              "audio_s": amostras / taxa, "t_som": t_som,
                              "interrompida": interrompida()}
        if self.verboso:
            dur = amostras / taxa
            if dur:
                print(f"  voz: 1º áudio em {primeiro:.2f}s, síntese {sintese:.2f}s, "
                      f"áudio {dur:.2f}s (RTF {sintese / dur:.2f})")
        return self.ultima_medida["interrompida"]


class VozComReserva:
    """Fish Audio enquanto houver crédito e conexão; a voz local (Piper) no resto.

    A troca é por fala: se o Fish não abrir o stream (402, rede, chave), esta fala
    já sai pelo Piper, sem repetir nada.
    """

    def __init__(self, fish: voz_fish.FishTTS, local: Voz, verboso: bool = False):
        self.fish, self.local, self.verboso = fish, local, verboso
        self.ultima_medida = None

    def falar(self, texto: str, ao_nivel: Callable[[float], None] | None = None,
              parar: threading.Event | None = None) -> bool:
        limpo = limpar_para_fala(texto)
        if limpo and self.fish.disponivel():
            try:
                resp = self.fish.abrir(limpo)
            except voz_fish.SemFish:
                pass
            else:
                interrompida = self.local._tocar(self.fish.blocos(resp), self.fish.taxa,
                                                 ao_nivel, parar)
                self.ultima_medida = self.local.ultima_medida
                if interrompida or self.ultima_medida["audio_s"] > 0:
                    return interrompida
                print("  ⚠ Fish Audio: resposta sem áudio; usando a voz local")
        interrompida = self.local.falar(texto, ao_nivel, parar)
        self.ultima_medida = self.local.ultima_medida
        return interrompida


def com_fish(cfg: dict, local: Voz, verboso: bool) -> "Voz | VozComReserva":
    fish = voz_fish.cliente(cfg.get("voz", {}), PASTA, verboso)
    if fish is None:
        return local
    print("  voz: Fish Audio (reserva: Piper)")
    return VozComReserva(fish, local, verboso)


def carregar_voz(cfg: dict, verboso: bool, tom: float | None = None,
                 velocidade: float | None = None,
                 voz: str | None = None) -> "Voz | VozComReserva | None":
    if not cfg.get("voz", {}).get("ativo", False):
        return None
    try:
        local = Voz(cfg, verboso, tom=tom, velocidade=velocidade, voz=voz)
    except Exception as e:
        print(f"⚠ Voz indisponível: {e}. Seguindo só com texto.")
        return None
    return com_fish(cfg, local, verboso)
