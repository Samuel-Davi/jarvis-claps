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

from jarvis_claps.sessao.regras import STOPWORDS, normalizar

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
        """Busca por sobreposição de tokens (sem acentos), mais relevantes primeiro.

        Ignora stopwords e só devolve fatos que tenham mais da metade dos termos: o
        resultado serve para apagar, então na dúvida não casa.
        """
        termos = {t for t in normalizar(consulta).split()
                  if len(t) >= 2 and t not in STOPWORDS}
        if not termos:
            return []
        with self._lock:
            pontuados: list[tuple[int, int, Fato]] = []
            for idx, fato in enumerate(self._fatos):
                palavras = set(normalizar(fato.texto).split())
                pontos = len(termos & palavras)
                if 2 * pontos > len(termos):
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

    def fato_reutilizado(self, resposta: str) -> Fato | None:
        """O fato guardado que a resposta repete, ou None (para mascarar o log).

        Basta um termo do fato (4+ letras, sem stopwords, sem acentos) aparecer na resposta:
        uma resposta curta como "Em Manaus, senhor." também revela o fato. Errar para o lado
        de mascarar só esconde uma linha de log.
        """
        def radical(w: str) -> str:  # "moro"/"mora", "gato"/"gatos": plural e pessoa do verbo
            if len(w) >= 4 and w.endswith("s"):
                w = w[:-1]
            return w[:-1] if len(w) >= 4 else w

        palavras = {radical(w) for w in normalizar(resposta).split()}
        if not palavras:
            return None
        with self._lock:
            fatos = list(self._fatos)
        for fato in fatos:
            termos = {radical(t) for t in normalizar(fato.texto).split()
                      if len(t) >= 4 and t not in STOPWORDS}
            if termos & palavras:
                return fato
        return None

    def reutiliza(self, resposta: str) -> bool:
        return self.fato_reutilizado(resposta) is not None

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
    "o que tem na sua memoria",
    "o que voce tem na memoria",
    "o que voce tem na sua memoria",
    "o que esta na memoria",
    "o que esta na sua memoria",
    "o que ha na memoria",
    "o que ha na sua memoria",
    "algo salvo na memoria",
    "algo salvo na sua memoria",
    "algo na memoria",
    "algo na sua memoria",
    "quais fatos voce lembra",
    "lista sua memoria",
    "listar memoria",
    "mostra sua memoria",
    "o que voce guardou",
)

_SIM = frozenset({
    "sim", "pode", "pode sim", "claro", "com certeza",
    "confirmo", "confirmar", "isso", "isso mesmo", "exato", "beleza", "ok",
    "ta", "ta bom", "manda ver", "positivo", "afirmativo",
})

_NAO = frozenset({
    "nao", "cancela", "cancelar", "deixa", "deixa pra la", "esquece",
    "negativo", "nao precisa", "nao guarda", "nao salva", "nao apaga",
    "para", "nada", "nem pensar",
})

_NEGACOES_CONF = frozenset({"nao", "nunca", "nem", "cancela", "cancelar"})

_EXTRAS_CONF = (" jarvis ", " senhor ", " por favor ", " ai ", " ei ")


_TERMOS_HARDWARE = frozenset({"ram", "gpu", "vram", "disco", "pc", "computador",
                              "placa", "usada", "livre", "livres"})


def _limpar_conteudo(bruto: str) -> str:
    return re.sub(r"\s+", " ", bruto).strip(" \t.,;:!?")


def intencao(texto: str) -> tuple[str, str] | None:
    """Detecta pedido de memória: ('guardar', fato), ('esquecer', termo), ('listar', '') ou None."""
    norm = normalizar(texto)
    if not norm or _NEGACAO_INICIO.match(norm):
        return None
    palavras = set(norm.split())
    if not (palavras & _TERMOS_HARDWARE) and any(f in norm for f in _FRASES_LISTAR):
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


def ocupa_fala_inteira(texto: str) -> bool:
    """Guardar/esquecer leva a fala toda: o " e ..." faz parte do fato, não é outro pedido.
    ("listar" não: "o que você lembra e que horas são" continua sendo dois pedidos.)"""
    pedido = intencao(texto)
    return pedido is not None and pedido[0] != "listar"


def _extrair_pos_marcador(original: str, marcador: str, fallback: str) -> str:
    m = re.search(rf"\b{marcador}\s+(.+)$", original, re.IGNORECASE)
    return _limpar_conteudo(m.group(1) if m else fallback)


_VERBOS_CONF = frozenset({"guardar", "guarda", "guarde", "salvar", "salva", "salve",
                          "anotar", "anota", "anote", "apagar", "apaga", "apague",
                          "esquecer", "esquece", "esqueca", "remover", "remove", "remova"})


def resposta_confirmacao(texto: str, *, verbos: frozenset[str] = _VERBOS_CONF) -> bool | None:
    """True = confirmou, False = cancelou, None = outro assunto (cancela e segue o fluxo).

    `verbos` restringe os verbos específicos aceitos além do vocabulário neutro (sim/não/pode),
    evitando que verbos de outro domínio (ex.: fechar app) confirmem uma memória ou vice-versa.
    """
    pergunta = texto.rstrip().endswith("?")  # o STT põe "?" à toa em "Sim?"; ver abaixo
    t = " " + normalizar(texto) + " "
    for extra in _EXTRAS_CONF:
        t = t.replace(extra, " ")
    limpo = re.sub(r"\s+", " ", t).strip()
    if not limpo:
        return None
    palavras = limpo.split()
    # Com "?", só valem "Sim?", "Pode?" e uma palavra de _NAO ("Não?"); "Tá?", "Ok?",
    # "Ah, sim?" e "É sério?" continuam sendo outro assunto.
    if pergunta and not (len(palavras) == 1 and (limpo in ("sim", "pode") or limpo in _NAO)):
        return None
    # "sim não guarda" (o STT costuma tirar as vírgulas): com negação, nunca confirma.
    if palavras[0] in ("sim", "pode") and _NEGACOES_CONF & set(palavras):
        return False
    if limpo in _SIM or limpo in verbos:
        return True
    if (palavras[0] == "sim" and len(palavras) <= 6 and "mas" not in palavras
            and (" ".join(palavras[1:]) in _SIM or bool(set(palavras[1:]) & verbos))):
        return True
    if (palavras[0] == "pode" and len(palavras) <= 6 and "mas" not in palavras
            and bool(set(palavras[1:]) & verbos)):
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


class Confirmacao:
    """Pedido de guardar/apagar à espera do "sim" do senhor (um por vez, só na sessão)."""

    def __init__(self) -> None:
        self.pendente: tuple[str, str] | None = None

    def pedir(self, acao: str, dado: str) -> None:
        self.pendente = (acao, dado)

    def cancelar(self) -> bool:
        """Descarta a pendência; True se havia uma."""
        tinha = self.pendente is not None
        self.pendente = None
        return tinha

    def resolver(self, texto: str, fatos: RepositorioFatos) -> tuple[str, str, bool] | None:
        """Com pendência, interpreta `texto` -> (categoria do log, fala, mudou a memória?).
        None se não havia pendência ou o senhor mudou de assunto (ela é descartada)."""
        if self.pendente is None:
            return None
        acao, dado = self.pendente
        self.pendente = None
        decisao = resposta_confirmacao(texto)
        if decisao is True:
            if acao == "guardar":
                fatos.adicionar(dado)
                return f"memoria {acao} confirmada", "Guardado na memória, senhor.", True
            fatos.remover(dado)
            return f"memoria {acao} confirmada", "Apagado da memória, senhor.", True
        if decisao is False:
            fala = ("Tudo bem, não guardei, senhor." if acao == "guardar"
                    else "Tudo bem, mantive na memória, senhor.")
            return f"memoria {acao} cancelada", fala, False
        return None


def despachar(acao: str, conteudo: str, fatos: RepositorioFatos, confirmacao: Confirmacao,
              confirmar: bool) -> tuple[str, str, bool]:
    """Pedido de memória já reconhecido -> (categoria do log, fala, mudou a memória?)."""
    if acao == "listar":
        return "memoria listar", resumir_fatos(fatos.listar()), False
    if acao == "guardar":
        if confirmar:
            confirmacao.pedir("guardar", conteudo)
            return ("memoria pendente",
                    f"Guardo isto na memória, senhor: {conteudo}? Pode confirmar?", False)
        fatos.adicionar(conteudo)
        return "memoria guardar", "Guardado na memória, senhor.", True
    achados = fatos.buscar(conteudo)  # "esquecer"
    if not achados:
        return "memoria esquecer", "Não encontrei nada sobre isso na memória, senhor.", False
    alvo = achados[0]
    if confirmar:
        confirmacao.pedir("esquecer", alvo.id)
        return "memoria pendente", f"Apago isto da memória, senhor: {alvo.texto}?", False
    fatos.remover(alvo.id)
    return "memoria esquecer", "Apagado da memória, senhor.", True
