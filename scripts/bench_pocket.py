"""Mede o Kyutai Pocket TTS (CPU) com frases do Jarvis e grava os WAVs para ouvir.

Roda só no venv separado, sem microfone e sem importar o claps:
    .venv-pocket/bin/python -I scripts/bench_pocket.py --voz rafael --threads 8
    .venv-pocket/bin/python -I scripts/bench_pocket.py --voz voices/referencia_jarvis.wav --tocar

`--voz` aceita o nome de uma voz pronta do pacote (ex.: rafael) ou um .wav para clonar.
Os WAVs vão para debug_audio/pocket/ (fora do git).
"""

import argparse
import resource
import subprocess
import time
import wave
from pathlib import Path

PASTA = Path(__file__).resolve().parents[1]  # raiz do repositório

FRASES = [
    "Pois não, senhor.",
    "São quinze e quarenta e dois. Você tem uma reunião às dezesseis horas.",
    "Claude Code quer rodar um comando. Aprova?",
    "A previsão para amanhã é de vinte e três graus, com chance de chuva à tarde.",
    "Senhor, terminei a revisão do código. Encontrei três problemas de segurança e uma função "
    "lenta na leitura do calendário. A correção já está pronta, mas preciso da sua aprovação "
    "antes de aplicar. Também lembro que a reunião de amanhã começa às nove e meia.",
]


def pcm16(x) -> bytes:
    import numpy as np
    return (np.clip(x, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--voz", default="rafael", help="voz pronta do pacote ou caminho de um .wav")
    ap.add_argument("--idioma", default="portuguese", help="portuguese ou portuguese_24l")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--tocar", action="store_true", help="toca cada frase no pw-play")
    ap.add_argument("--saida", type=Path, default=PASTA / "debug_audio" / "pocket")
    args = ap.parse_args()

    import torch
    from pocket_tts import TTSModel

    torch.set_num_threads(args.threads)
    args.saida.mkdir(parents=True, exist_ok=True)
    cpu0 = time.process_time()

    t0 = time.monotonic()
    modelo = TTSModel.load_model(language=args.idioma)
    carga = time.monotonic() - t0
    taxa = modelo.sample_rate

    t0 = time.monotonic()
    estado = modelo.get_state_for_audio_prompt(args.voz)
    t_voz = time.monotonic() - t0
    print(f"idioma {args.idioma}, {args.threads} threads, {taxa} Hz")
    print(f"carga do modelo {carga:.2f}s, estado da voz {t_voz:.2f}s\n")

    rotulo = Path(args.voz).stem
    rtfs = []
    print(f"{'#':>2} {'1º áudio':>9} {'síntese':>8} {'áudio':>7} {'RTF':>5}")
    for i, frase in enumerate(FRASES, 1):
        player = None
        if args.tocar:
            player = subprocess.Popen(
                ["pw-play", "--rate", str(taxa), "--channels", "1", "--format", "s16", "--raw", "-"],
                stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        partes = []
        primeiro = None
        t0 = time.monotonic()
        for bloco in modelo.generate_audio_stream(estado, frase):
            if primeiro is None:
                primeiro = time.monotonic() - t0
            dados = pcm16(bloco.numpy())
            partes.append(dados)
            if player is not None:
                player.stdin.write(dados)
        sintese = time.monotonic() - t0
        if player is not None:
            player.stdin.close()
            player.wait()
        audio = b"".join(partes)
        dur = len(audio) / 2 / taxa
        rtfs.append(sintese / dur)
        nome = args.saida / f"{rotulo}_{args.idioma}_t{args.threads}_{i}.wav"
        with wave.open(str(nome), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(taxa)
            w.writeframes(audio)
        print(f"{i:>2} {primeiro:>8.2f}s {sintese:>7.2f}s {dur:>6.2f}s {sintese / dur:>5.2f}")

    pico_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"\nRTF médio {sum(rtfs) / len(rtfs):.2f}; pico de RAM {pico_mb:.0f} MB; "
          f"CPU total {time.process_time() - cpu0:.1f}s")
    print(f"WAVs em {args.saida.relative_to(PASTA)}")


if __name__ == "__main__":
    main()
