"""Lógica do modo sessão do jarvis-claps (sem áudio, testável sem microfone).

- normalizar(): texto para comparação (minúsculas, sem acentos e pontuação).
- FiltroTranscricao: recusa transcrições vazias, curtas, repetitivas ou
  alucinações conhecidas do Whisper.
- Comandos locais: frases fixas -> argv definido no config (sem shell; nada
  da fala ou do modelo entra no comando).
- Memoria: histórico limitado enviado ao /v1/chat/completions.
- saudacao() / eh_encerramento().
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def normalizar(texto: str) -> str:
    """'Abrir o VS Code!' -> 'abrir o vs code'."""
    s = unicodedata.normalize("NFKD", texto.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_VOCATIVOS = ("por favor", "jarvis", "senhor", "ei", "ok")


def sem_vocativos(norm: str) -> str:
    """Tira vocativos do começo e do fim: 'jarvis abrir vscode por favor' -> 'abrir vscode'."""
    mudou = True
    while mudou and norm:
        mudou = False
        for v in _VOCATIVOS:
            if norm == v:
                return ""
            if norm.startswith(v + " "):
                norm, mudou = norm[len(v) + 1:], True
            if norm.endswith(" " + v):
                norm, mudou = norm[: -len(v) - 1], True
    return norm


# ---------------------------------------------------------------------------
# Filtro de transcrições
# ---------------------------------------------------------------------------

# Frases que o Whisper costuma "ouvir" em silêncio/ruído (vêm de legendas de vídeo).
ALUCINACOES_PADRAO = (
    "legendas pela comunidade amara org",
    "obrigado por assistir",
    "obrigada por assistir",
    "inscreva se no canal",
    "se inscreva no canal",
    "legendado por",
    "transcricao e legendas",
)


class FiltroTranscricao:
    def __init__(self, cfg: dict):
        f = cfg.get("filtro", {})
        self.min_caracteres = int(f.get("min_caracteres", 3))
        self.max_repeticoes = int(f.get("max_repeticoes", 4))
        self.min_conf_idioma = float(f.get("min_confianca_idioma", 0.5))
        self.alucinacoes = [normalizar(a) for a in f.get("alucinacoes", ALUCINACOES_PADRAO)]
        self.idioma_forcado = bool(cfg.get("stt", {}).get("idioma", cfg["servidor"].get("idioma", "")))

    def avaliar(self, resultado: dict) -> str | None:
        """Motivo da recusa, ou None se a transcrição for aceita."""
        texto = (resultado.get("text") or "").strip()
        norm = normalizar(texto)
        if not norm:
            return "vazio ou só pontuação/símbolos"
        if len(norm.replace(" ", "")) < self.min_caracteres:
            return f"curto demais ({texto!r})"
        for a in self.alucinacoes:
            if norm == a or (len(a) >= 12 and a in norm):
                return f"alucinação conhecida ({a!r})"
        palavras = norm.split()
        seguidas = maior = 1
        for anterior, atual in zip(palavras, palavras[1:]):
            seguidas = seguidas + 1 if atual == anterior else 1
            maior = max(maior, seguidas)
        if maior >= self.max_repeticoes:
            return f"palavra repetida {maior}x seguidas"
        # O `confidence` da rota é a probabilidade do idioma detectado
        # (faster_whisper.py: info.language_probability); com idioma forçado vale 1,0.
        if not self.idioma_forcado:
            conf = resultado.get("confidence")
            if conf is not None and conf < self.min_conf_idioma:
                return f"idioma detectado com confiança baixa ({conf:.2f})"
            if resultado.get("language") not in (None, "pt"):
                return f"idioma detectado: {resultado.get('language')}"
        return None


# ---------------------------------------------------------------------------
# Comandos locais (lista fixa)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Comando:
    nome: str
    argv: tuple[str, ...]
    resposta: str


def carregar_comandos(cfg: dict) -> dict[str, Comando]:
    """[comandos.<nome>] frases = [...], cmd = [...], resposta = "..." -> {frase normalizada: Comando}."""
    por_frase: dict[str, Comando] = {}
    for nome, c in cfg.get("comandos", {}).items():
        if not isinstance(c, dict):
            raise ValueError(f"[comandos.{nome}] precisa ser uma tabela com frases e cmd")
        frases, argv = c.get("frases"), c.get("cmd")
        if not isinstance(frases, list) or not frases or not all(isinstance(f, str) for f in frases):
            raise ValueError(f"[comandos.{nome}] frases precisa ser uma lista de textos")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
            raise ValueError(f"[comandos.{nome}] cmd precisa ser uma lista de textos não vazios")
        cmd = Comando(nome, tuple(argv), str(c.get("resposta", "Pronto, senhor.")))
        for frase in frases:
            chave = sem_vocativos(normalizar(frase))
            if chave in por_frase and por_frase[chave] != cmd:
                raise ValueError(f"frase {frase!r} usada em dois comandos")
            por_frase[chave] = cmd
    return por_frase


def achar_comando(comandos: dict[str, Comando], texto: str) -> Comando | None:
    """Só casa a frase inteira (sem vocativos): 'não abrir vscode' não dispara."""
    return comandos.get(sem_vocativos(normalizar(texto)))


def executar_comando(cmd: Comando) -> None:
    """Executa o argv fixo do config, sem shell. Herda DISPLAY/WAYLAND_DISPLAY do terminal."""
    exe = shutil.which(cmd.argv[0])
    if exe is None:
        raise RuntimeError(f"programa não encontrado no PATH: {cmd.argv[0]}")
    argv = [exe, *cmd.argv[1:]]
    # Como serviço systemd: escopo próprio, para "systemctl --user stop jarvis-claps"
    # não fechar junto o programa aberto por voz.
    if os.environ.get("INVOCATION_ID") and shutil.which("systemd-run"):
        argv = ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--", *argv]
    # Sessão própria: o programa sobrevive ao Ctrl+C e ao fim do jarvis-claps.
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


# ---------------------------------------------------------------------------
# Memória da sessão, saudação e encerramento
# ---------------------------------------------------------------------------

class Memoria:
    """System prompt + as últimas `max_trocas` perguntas/respostas da sessão."""

    def __init__(self, system_prompt: str, max_trocas: int = 10):
        self.system = system_prompt.strip()
        self.max_trocas = max(0, int(max_trocas))
        self.trocas: list[tuple[str, str]] = []

    def mensagens(self, texto_usuario: str, envio: str | None = None) -> list[dict]:
        """`envio` substitui o texto da última mensagem só neste envio (ex.: com a data);
        o histórico guarda o texto puro, via registrar()."""
        msgs = [{"role": "system", "content": self.system}] if self.system else []
        for pergunta, resposta in self.trocas[-self.max_trocas:] if self.max_trocas else []:
            msgs.append({"role": "user", "content": pergunta})
            msgs.append({"role": "assistant", "content": resposta})
        msgs.append({"role": "user", "content": texto_usuario if envio is None else envio})
        return msgs

    def registrar(self, pergunta: str, resposta: str) -> None:
        self.trocas.append((pergunta, resposta))
        if self.max_trocas:
            del self.trocas[: -self.max_trocas]
        else:
            self.trocas.clear()


def saudacao(cfg: dict, agora: datetime | None = None) -> str:
    """Frase fixa por horário (não chama o LLM): manhã 5–12 h, tarde 12–18 h, noite 18–5 h."""
    s = cfg.get("sessao", {})
    hora = (agora or agora_no_fuso(cfg.get("servidor", {}).get("fuso", ""))).hour
    if 5 <= hora < 12:
        return s.get("saudacao_manha", "Bom dia, senhor. Em que posso ajudar?")
    if 12 <= hora < 18:
        return s.get("saudacao_tarde", "Boa tarde, senhor. Em que posso ajudar?")
    return s.get("saudacao_noite", "Boa noite, senhor. Em que posso ajudar?")


def eh_encerramento(cfg: dict, texto: str) -> bool:
    """Frase inteira (sem vocativos) igual a uma de [sessao] frases_encerrar."""
    frases = cfg.get("sessao", {}).get("frases_encerrar", ["encerrar", "tchau", "até logo"])
    return sem_vocativos(normalizar(texto)) in {sem_vocativos(normalizar(f)) for f in frases}


# ---------------------------------------------------------------------------
# Data e hora no início da mensagem do usuário
# ---------------------------------------------------------------------------

_DIAS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira",
         "sábado", "domingo")
_MESES = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto",
          "setembro", "outubro", "novembro", "dezembro")


def agora_no_fuso(fuso: str) -> datetime:
    """Data e hora atuais no fuso (ex.: "America/Manaus"); vazio = hora local do sistema."""
    if not fuso:
        return datetime.now()
    try:
        return datetime.now(ZoneInfo(fuso))
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"fuso inválido: {fuso!r} ({e})") from None


def prefixo_data(fuso: str, agora: datetime | None = None) -> str:
    """'[Agora é domingo, 25 de outubro de 2026, 23:58, horário de Manaus]'. Vazio sem fuso."""
    if not fuso:
        return ""
    a = agora or agora_no_fuso(fuso)
    cidade = fuso.rsplit("/", 1)[-1].replace("_", " ")
    return (f"[Agora é {_DIAS[a.weekday()]}, {a.day} de {_MESES[a.month - 1]} de {a.year}, "
            f"{a:%H:%M}, horário de {cidade}]")


def com_data(cfg: dict, texto: str, agora: datetime | None = None) -> str:
    """Texto do usuário com a data no início, só para o envio deste turno."""
    prefixo = prefixo_data(cfg["servidor"].get("fuso", ""), agora)
    return f"{prefixo}\n{texto}" if prefixo else texto
