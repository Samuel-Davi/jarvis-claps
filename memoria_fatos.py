"""Memória persistente de fatos entre sessões, com confirmação por voz.

Inspirada no `LocalFactStore` do OpenJarvis (`memory/store.py`):
- Arquivo JSONL (um objeto JSON por linha, legível e editável à mão);
- Gravação atômica (arquivo temporário na mesma pasta + fsync + chmod 600 + os.replace),
  protegida por `threading.Lock`;
- Limite configurável `max_fatos` (padrão 1000; rejeita valores <= 0 com ValueError).

Não depende do código do OpenJarvis (mantém o jarvis-claps desacoplado) nem de bibliotecas
externas. O texto dos fatos nunca deve ser impresso em logs.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from sessao import normalizar

MAX_TEXTO = 300


@dataclass(frozen=True)
class Fato:
    id: str
    texto: str
    criado_em: str
    categoria: str = "geral"


class RepositorioFatos:
    """Armazenamento local append/rewrite-safe em JSONL para fatos do usuário."""

    def __init__(self, caminho: Path, max_fatos: int = 1000):
        if int(max_fatos) <= 0:
            raise ValueError("max_fatos precisa ser positivo")
        self.caminho = Path(caminho)
        self.max_fatos = int(max_fatos)
        self._lock = threading.Lock()
        self._fatos: list[Fato] = []
        self._carregar()

    def _carregar(self) -> None:
        if not self.caminho.is_file():
            return
        carregados: list[Fato] = []
        with self.caminho.open("r", encoding="utf-8") as f:
            for num, linha in enumerate(f, 1):
                linha = linha.strip()
                if not linha:
                    continue
                try:
                    obj = json.loads(linha)
                    texto = str(obj["texto"]).strip()
                    if not texto:
                        continue
                    carregados.append(Fato(
                        id=str(obj.get("id") or uuid.uuid4().hex[:8]),
                        texto=texto[:MAX_TEXTO],
                        criado_em=str(obj.get("criado_em") or ""),
                        categoria=str(obj.get("categoria") or "geral"),
                    ))
                except (ValueError, KeyError, TypeError):
                    print(f"  ⚠ memoria: linha {num} ignorada (JSON inválido)")
        self._fatos = carregados[-self.max_fatos:]

    def _salvar_travado(self) -> None:
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".memoria_", suffix=".tmp", dir=self.caminho.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                for fato in self._fatos:
                    f.write(json.dumps(asdict(fato), ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.caminho)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def listar(self) -> list[Fato]:
        with self._lock:
            return list(self._fatos)

    def adicionar(self, texto: str, categoria: str = "geral") -> Fato:
        limpo = re.sub(r"\s+", " ", texto).strip()[:MAX_TEXTO]
        if not limpo:
            raise ValueError("fato vazio")
        norm = normalizar(limpo)
        with self._lock:
            for existente in self._fatos:
                if normalizar(existente.texto) == norm:
                    return existente
            fato = Fato(
                id=uuid.uuid4().hex[:8],
                texto=limpo,
                criado_em=datetime.now().isoformat(timespec="seconds"),
                categoria=categoria or "geral",
            )
            self._fatos.append(fato)
            if len(self._fatos) > self.max_fatos:
                del self._fatos[:-self.max_fatos]
            self._salvar_travado()
            return fato

    def buscar(self, consulta: str) -> list[Fato]:
        """Busca por sobreposição de tokens (sem acentos), mais relevantes primeiro."""
        termos = {t for t in normalizar(consulta).split() if len(t) >= 2}
        if not termos:
            return []
        with self._lock:
            pontuados: list[tuple[int, int, Fato]] = []
            for idx, fato in enumerate(self._fatos):
                palavras = set(normalizar(fato.texto).split())
                pontos = len(termos & palavras)
                if pontos > 0:
                    pontuados.append((pontos, idx, fato))
            pontuados.sort(key=lambda item: (item[0], item[1]), reverse=True)
            return [f for _, _, f in pontuados]

    def remover(self, id_ou_consulta: str) -> Fato | None:
        chave = id_ou_consulta.strip()
        if not chave:
            return None
        with self._lock:
            for i, fato in enumerate(self._fatos):
                if fato.id == chave:
                    removido = self._fatos.pop(i)
                    self._salvar_travado()
                    return removido
        candidatos = self.buscar(chave)
        if not candidatos:
            return None
        return self.remover(candidatos[0].id)

    def limpar(self) -> int:
        with self._lock:
            qtd = len(self._fatos)
            if qtd:
                self._fatos.clear()
                self._salvar_travado()
            return qtd

    def bloco_prompt(self, max_itens: int = 30) -> str:
        """Trecho pronto para acrescentar ao system_prompt; vazio se não houver fatos."""
        with self._lock:
            itens = self._fatos[-max_itens:] if max_itens > 0 else []
        if not itens:
            return ""
        linhas = [
            "Fatos persistentes que o senhor pediu para lembrar "
            "(use só quando relevante; nunca invente fatos fora desta lista):"
        ]
        linhas.extend(f"- {f.texto}" for f in itens)
        return "\n".join(linhas)


def carregar(cfg: dict, pasta: Path) -> RepositorioFatos | None:
    """Retorna o RepositorioFatos se [memoria] estiver ativo; senão None."""
    m = cfg.get("memoria", {})
    if not m.get("ativo", False):
        return None
    arquivo = Path(m.get("arquivo", "memoria.jsonl"))
    caminho = arquivo if arquivo.is_absolute() else pasta / arquivo
    return RepositorioFatos(caminho, max_fatos=int(m.get("max_fatos", 1000)))


# ---------------------------------------------------------------------------
# Intenções por voz e confirmação
# ---------------------------------------------------------------------------

_VOCATIVOS = (r"(?:(?:jarvis|ei|ok|ta|beleza|entao|pode|por favor|me|"
              r"perfeito|agora|certo|otimo|bom|valeu|obrigado|obrigada)[\s,]+)*")
_NEGACAO_INICIO = re.compile(r"^(?:(?:jarvis|ei|ok|ta|beleza)[\s,]+)*(?:nao|nunca|nem)\b")

# Exige "que " para não colidir com agenda ("me lembre as aulas de amanhã") nem lembretes futuros.
_RE_GUARDAR = re.compile(
    r"^" + _VOCATIVOS +
    r"(?:lembr[ae]r?(?:\s+na\s+memoria)?|guard[ae]r?(?:\s+na\s+memoria)?|"
    r"salv[ae]r?(?:\s+na\s+memoria)?|anot[ae]r?(?:\s+na\s+memoria)?|"
    r"memoriz[ae]r?)\s+que\s+(.+)$"
)

_RE_ESQUECER = re.compile(
    r"^" + _VOCATIVOS +
    r"(?:(?:esquec[ae]r?)\s+(?:que|sobre|o\s+fato\s+(?:de\s+que|sobre)|o\s+que\s+voce\s+sabe\s+sobre)"
    r"|(?:apag(?:a|ue|ar)|remov[ae]r?|tir[ae]r?)\s+(?:da\s+memoria)\s+(?:que|sobre|o\s+fato\s+sobre)?"
    r"|(?:apag(?:a|ue|ar)|remov[ae]r?|tir[ae]r?)\s+(?:o\s+que\s+voce\s+sabe\s+)?sobre)"
    r"\s*(.+)$"
)

_RE_ESQUECER_MEIO = re.compile(
    r"^" + _VOCATIVOS +
    r"(?:apag(?:a|ue|ar)|remov[ae]r?|tir[ae]r?)\s+(.+?)\s+da\s+memoria$"
)

_FRASES_LISTAR = (
    "o que voce lembra",
    "o que vc lembra",
    "o que tem na memoria",
    "o que voce tem na memoria",
    "algo salvo na memoria",
    "algo na memoria",
    "quais fatos voce lembra",
    "lista sua memoria",
    "listar memoria",
    "mostra sua memoria",
    "o que voce guardou",
)

_SIM = frozenset({
    "sim", "pode", "pode sim", "pode guardar", "pode salvar", "pode anotar",
    "pode apagar", "pode esquecer", "pode remover", "claro", "com certeza",
    "confirmo", "confirmar", "isso", "isso mesmo", "exato", "beleza", "ok",
    "ta", "ta bom", "manda ver", "positivo", "afirmativo", "guarda", "salva", "apaga",
})

_NAO = frozenset({
    "nao", "cancela", "cancelar", "deixa", "deixa pra la", "esquece",
    "negativo", "nao precisa", "nao guarda", "nao salva", "nao apaga",
    "para", "nada", "nem pensar",
})

_EXTRAS_CONF = (" jarvis ", " senhor ", " por favor ", " ai ", " ei ")


def _limpar_conteudo(bruto: str) -> str:
    return re.sub(r"\s+", " ", bruto).strip(" \t.,;:!?")


def intencao(texto: str) -> tuple[str, str] | None:
    """Detecta pedido de memória: ('guardar', fato), ('esquecer', termo), ('listar', '') ou None."""
    norm = normalizar(texto)
    if not norm or _NEGACAO_INICIO.match(norm):
        return None
    if any(f in norm for f in _FRASES_LISTAR):
        return ("listar", "")
    # Preserva capitalização/acentos do conteúdo original usando a posição do "que "/gatilho.
    m = _RE_GUARDAR.match(norm)
    if m:
        conteudo = _extrair_pos_marcador(texto, "que", m.group(1))
        if len(normalizar(conteudo)) >= 3:
            return ("guardar", conteudo)
        return None
    m = _RE_ESQUECER.match(norm) or _RE_ESQUECER_MEIO.match(norm)
    if m:
        conteudo = _limpar_conteudo(m.group(1))
        if len(conteudo) >= 2:
            return ("esquecer", conteudo)
        return None
    return None


def _extrair_pos_marcador(original: str, marcador: str, fallback: str) -> str:
    m = re.search(rf"\b{marcador}\s+(.+)$", original, re.IGNORECASE)
    return _limpar_conteudo(m.group(1) if m else fallback)


_VERBOS_CONF = frozenset({"guardar", "guarda", "guarde", "salvar", "salva", "salve",
                          "anotar", "anota", "anote", "apagar", "apaga", "apague",
                          "esquecer", "esquece", "esqueca", "remover", "remove", "remova"})


def resposta_confirmacao(texto: str) -> bool | None:
    """True = confirmou, False = cancelou, None = outro assunto (cancela e segue o fluxo)."""
    if texto.rstrip().endswith("?"):
        return None
    t = " " + normalizar(texto) + " "
    for extra in _EXTRAS_CONF:
        t = t.replace(extra, " ")
    limpo = re.sub(r"\s+", " ", t).strip()
    if not limpo:
        return None
    palavras = limpo.split()
    if limpo in _SIM or (palavras[0] == "sim" and len(palavras) <= 6 and "mas" not in palavras):
        return True
    if palavras[0] == "pode" and len(palavras) <= 6 and bool(set(palavras[1:]) & _VERBOS_CONF):
        return True
    if limpo in _NAO or (palavras[0] in ("nao", "cancela", "cancelar")
                         and len(palavras) <= 5 and "mas" not in palavras):
        return False
    return None


def resumir_fatos(fatos: list[Fato], max_fala: int = 5) -> str:
    """Formata os fatos salvos em frase curta para fala."""
    if not fatos:
        return "Ainda não guardei nenhum fato na memória, senhor."
    recentes = fatos[-max_fala:]
    lista = "; ".join(f.texto for f in recentes)
    if len(fatos) > max_fala:
        return (f"Tenho {len(fatos)} fatos na memória, senhor. "
                f"Os últimos são: {lista}.")
    return f"Eu lembro disto, senhor: {lista}."
