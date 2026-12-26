#!/usr/bin/env python3
"""comparar_stt — compara configurações do faster-whisper nos WAV de debug_audio/.

Usa o faster-whisper direto (não passa pelo servidor do OpenJarvis), sempre com
language="pt". Grave os áudios antes com `claps.py --salvar-audio`. Uso, no
venv separado .venv-stt:

    .venv-stt/bin/python scripts/comparar_stt.py --modelo base small --device cpu
    .venv-stt/bin/python scripts/comparar_stt.py --modelo base small --device cpu cuda
    .venv-stt/bin/python scripts/comparar_stt.py --modelo small --device cuda --permitir-download

Por padrão não baixa modelos: usa só o que já está no cache do Hugging Face
(~/.cache/huggingface/hub). Use --permitir-download para baixar o que faltar.

CUDA: o ctranslate2 carrega libcublas.so.12 e o cuDNN 9 em tempo de execução, e
o README do faster-whisper pede LD_LIBRARY_PATH definido antes de iniciar o
Python. Se os pacotes nvidia-cublas-cu12 / nvidia-cudnn-cu12 estiverem neste
venv, o script se reinicia uma vez com LD_LIBRARY_PATH apontando para eles.
"""

from __future__ import annotations

import argparse
import gc
import os
import sys
import time
import wave
from pathlib import Path

PASTA = Path(__file__).resolve().parents[1]  # raiz do repositório
IDIOMA = "pt"
_MARCA_REEXEC = "COMPARAR_STT_LD_PATH_OK"


def _pastas_libs_nvidia() -> list[str]:
    """Pastas lib/ dos pacotes pip nvidia-cublas-cu12 e nvidia-cudnn-cu12, se instalados."""
    pastas = []
    for nome in ("nvidia.cublas.lib", "nvidia.cudnn.lib"):
        try:
            mod = __import__(nome, fromlist=["_"])
        except ImportError:
            return []
        # São namespace packages: __file__ pode ser None; __path__ sempre existe.
        pastas.append(str(Path(list(mod.__path__)[0])))
    return pastas


def preparar_cuda() -> bool:
    """Garante LD_LIBRARY_PATH antes do ctranslate2 carregar o CUDA. Retorna se há libs."""
    pastas = _pastas_libs_nvidia()
    if not pastas:
        return False
    atual = os.environ.get("LD_LIBRARY_PATH", "")
    if all(p in atual.split(":") for p in pastas):
        return True
    if os.environ.get(_MARCA_REEXEC):
        return True  # já reiniciou uma vez; não entra em laço
    env = dict(os.environ, LD_LIBRARY_PATH=":".join(pastas + ([atual] if atual else [])))
    env[_MARCA_REEXEC] = "1"
    print("  (reiniciando com LD_LIBRARY_PATH apontando para as libs CUDA do venv)", flush=True)
    os.execve(sys.executable, [sys.executable, *sys.argv], env)
    return True  # não chega aqui


def duracao_wav(caminho: Path) -> float:
    with wave.open(str(caminho), "rb") as w:
        return w.getnframes() / w.getframerate()


def main() -> None:
    ap = argparse.ArgumentParser(description="Compara modelos/dispositivos do faster-whisper.")
    ap.add_argument("--pasta", type=Path, default=PASTA / "debug_audio")
    ap.add_argument("--modelo", nargs="+", default=["base"], help="ex.: base small")
    ap.add_argument("--device", nargs="+", default=["cpu"], choices=["cpu", "cuda"])
    ap.add_argument("--compute-type", default="auto",
                    help="auto = int8 na CPU e float16 na CUDA; ou ex.: int8_float16")
    ap.add_argument("--beam-size", type=int, default=5)
    ap.add_argument("--vad", action="store_true", help="liga vad_filter (padrão do faster-whisper: desligado)")
    ap.add_argument("--initial-prompt", default=None, help="texto de contexto/vocabulário para o Whisper")
    ap.add_argument("--permitir-download", action="store_true",
                    help="deixa o faster-whisper baixar modelos que não estão no cache")
    args = ap.parse_args()

    arquivos = sorted(args.pasta.glob("*.wav"))
    if not arquivos:
        sys.exit(f"Nenhum .wav em {args.pasta}. Grave com: claps.py --salvar-audio")

    tem_cuda = preparar_cuda() if "cuda" in args.device else False
    if "cuda" in args.device and not tem_cuda:
        print("⚠ nvidia-cublas-cu12/nvidia-cudnn-cu12 não estão neste venv; CUDA deve falhar"
              " (pip install -r requirements-stt-cuda.txt).")

    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        sys.exit(f"faster-whisper não está instalado neste venv ({e}). "
                 "Use o .venv-stt: uv pip install --python .venv-stt/bin/python -r requirements-stt.txt")

    duracoes = {a.name: duracao_wav(a) for a in arquivos}
    print(f"{len(arquivos)} arquivo(s) em {args.pasta}, {sum(duracoes.values()):.1f}s de áudio; "
          f"language={IDIOMA!r} beam_size={args.beam_size} vad_filter={args.vad} "
          f"initial_prompt={args.initial_prompt!r}")

    resultados: dict[str, dict[str, tuple[float, str]]] = {a.name: {} for a in arquivos}
    resumo: list[str] = []
    for modelo in args.modelo:
        for device in args.device:
            compute = args.compute_type
            if compute == "auto":
                compute = "float16" if device == "cuda" else "int8"
            nome_cfg = f"{modelo}/{device}/{compute}"
            print(f"\n== {nome_cfg}: carregando...", flush=True)
            try:
                t0 = time.monotonic()
                m = WhisperModel(modelo, device=device, compute_type=compute,
                                 local_files_only=not args.permitir_download)
                carga = time.monotonic() - t0
                opcoes = dict(language=IDIOMA, beam_size=args.beam_size, vad_filter=args.vad,
                              initial_prompt=args.initial_prompt)
                # Aquecimento (não medido): a 1ª chamada inclui inicialização do backend.
                list(m.transcribe(str(arquivos[0]), **opcoes)[0])
                total = 0.0
                for a in arquivos:
                    t1 = time.monotonic()
                    segmentos, _ = m.transcribe(str(a), **opcoes)
                    texto = "".join(s.text for s in segmentos).strip()  # o generator roda aqui
                    dt = time.monotonic() - t1
                    total += dt
                    resultados[a.name][nome_cfg] = (dt, texto)
                audio = sum(duracoes.values())
                resumo.append(f"  {nome_cfg:<24} carga {carga:5.1f}s  transcrição {total:6.1f}s "
                              f"para {audio:.1f}s de áudio (RTF {total / audio:.2f})")
                print(f"   ok (carga {carga:.1f}s, transcrição {total:.1f}s)")
            except Exception as e:  # modelo fora do cache, erro de CUDA etc.
                msg = str(e).splitlines()[0][:200]
                print(f"   FALHOU: {type(e).__name__}: {msg}")
                if "local_files_only" in str(e) or "snapshot" in str(e).lower():
                    print("   (modelo não está no cache; rode de novo com --permitir-download)")
                resumo.append(f"  {nome_cfg:<24} FALHOU: {msg}")
            finally:
                m = None
                gc.collect()  # libera RAM/VRAM antes da próxima configuração

    for a in arquivos:
        print(f"\n### {a.name} ({duracoes[a.name]:.1f}s)")
        for nome_cfg, (dt, texto) in resultados[a.name].items():
            print(f"  {nome_cfg:<24} {dt:5.2f}s  RTF {dt / duracoes[a.name]:.2f} | {texto}")
    print("\nResumo:")
    print("\n".join(resumo))


if __name__ == "__main__":
    main()
