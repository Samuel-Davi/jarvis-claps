"""Skills e roteador determinístico para manter o contexto enxuto no modelo 4B.

Em vez de enviar todas as ferramentas e instruções em todo turno de LLM, o roteador
classifica a fala por domínio (em < 1 ms, sem LLM e sem RAM extra) e entrega ao modelo
apenas o subconjunto de ferramentas das skills relevantes — ou nenhuma ferramenta em
turnos de conversa pura.

Isso permite crescer o assistente para dezenas de ferramentas (lembretes, RAG, clima,
controle do PC, MCP) sem estourar a janela nem degradar a escolha de tools do 4B.
"""

from __future__ import annotations

from dataclasses import dataclass

from jarvis_claps.acoes import pc
from jarvis_claps.sessao.regras import normalizar


@dataclass(frozen=True)
class Skill:
    nome: str
    descricao: str
    ferramentas: tuple[str, ...]
    termos: frozenset[str]
    frases: tuple[str, ...] = ()
    instrucao: str = ""


@dataclass(frozen=True)
class RotaSkill:
    skills: tuple[str, ...]
    ferramentas: list[dict]
    instrucao: str


SKILLS_PADRAO: tuple[Skill, ...] = (
    Skill(
        nome="apps",
        descricao="Abrir programas e sites configurados em [comandos.*].",
        ferramentas=("abrir_programa",),
        termos=frozenset({
            "abrir", "abre", "abra", "abro", "bota", "coloca", "inicia", "iniciar",
            "executa", "executar", "editor", "codigo", "vscode", "github", "disney",
            "calculadora", "terminal", "navegador", "chrome", "arquivos", "pasta",
            "projeto", "assistente", "programa", "aplicativo", "app",
        }),
        frases=("editor de codigo", "pasta pessoal", "disney plus", "vs code"),
    ),
    Skill(
        nome="pesquisa",
        descricao="Pesquisar na internet ou buscar fatos atuais (notícias, preços, jogos).",
        ferramentas=("pesquisar_na_internet",),
        termos=frozenset({
            "pesquisa", "pesquisar", "pesquise", "google", "internet", "web",
            "busca", "buscar", "procura", "procurar", "cotacao", "dolar", "euro",
            "bitcoin", "preco", "custa", "ganhou", "jogo", "placar", "campeao",
            "artilheiro", "noticia", "noticias", "atual", "atuais", "ontem",
            "clima", "previsao",
        }),
        frases=("joga no google", "quanto custa", "quanto ta", "quem ganhou", "qual a cotacao"),
    ),
    Skill(
        nome="pc",
        descricao="Consultar bateria, RAM, processador, disco ou GPU do computador.",
        ferramentas=("estado_do_pc",),
        termos=frozenset({
            "bateria", "ram", "memoria", "processador", "cpu", "disco", "espaco",
            "hd", "ssd", "gpu", "placa", "esquentando", "temperatura", "pesado",
            "travando", "saude", "computador", "pc", "maquina",
        }),
        frases=("placa de video", "estado do pc", "saude geral", "espaco no disco"),
        instrucao="Para estado geral ou saúde do computador, use estado_do_pc com item='tudo'.",
    ),
    Skill(
        nome="audio",
        descricao="Ajustar ou silenciar o volume do som do computador.",
        ferramentas=("volume",),
        termos=frozenset({
            "volume", "som", "audio", "mudo", "silencia", "silenciar", "silencio",
            "alto", "baixo", "aumenta", "aumentar", "diminui", "diminuir",
            "baixa", "baixar", "abaixa", "abaixar", "muta", "desmuta",
        }),
        frases=("tira do mudo", "tirar do mudo", "muito alto", "muito baixo", "por cento"),
    ),
    Skill(
        nome="sistema",
        descricao="Não perturbe, bloquear a tela e conectar ou desconectar o fone Bluetooth.",
        ferramentas=("nao_perturbe", "bloquear_tela", "fone_bluetooth"),
        termos=frozenset({
            "perturbe", "perturba", "notificacao", "notificacoes", "bloqueia", "bloquear",
            "trava", "tela", "fone", "headset", "bluetooth", "ativa", "desativa", "desativo",
            "conecta", "conectar", "desconecta", "desconectar",
        }),
        frases=("nao perturbe", "nao perturba"),
    ),
    Skill(
        nome="midia",
        descricao="Pausar, continuar, trocar de faixa ou saber o que está tocando (música, vídeo).",
        ferramentas=("midia",),
        termos=frozenset({
            "musica", "video", "player", "pausa", "pausar", "toca", "tocar", "proxima",
            "anterior", "faixa", "spotify", "youtube",
        }),
    ),
    # A ferramenta "energia" só pergunta (o claps guarda a pendência e agenda depois do "sim");
    # só existe com [pc] ativo — sem ela, rotear() não manda nada desta skill ao LLM.
    Skill(
        nome="energia",
        descricao="Desligar ou reiniciar o computador/notebook (só o computador/notebook).",
        ferramentas=("energia",),
        termos=frozenset({"desliga", "desligar", "reinicia", "reiniciar", "notebook", "computador"}),
        instrucao=("Para desligar ou reiniciar o computador, chame energia; o código pede "
                   "confirmação. Só o computador/notebook."),
    ),
    # Só existem com o repositório de lembretes (definicoes(cfg, repo_lembretes=...)); o atalho
    # lembretes.intencao_detalhada continua tendo prioridade, isto é o caminho reserva.
    Skill(
        nome="lembretes",
        descricao="Criar, listar ou cancelar (o último) lembretes falados.",
        ferramentas=("criar_lembrete", "listar_lembretes", "cancelar_lembrete"),
        termos=frozenset({
            "lembrete", "lembretes", "lembra", "lembrar", "lembre", "avisa", "avise",
            "avisar",
        }),  # sem "alarme"/"despertador"/"timer": "desliga o alarme" virava lembrete de 7 dias (eval F4)
        frases=("um lembrete", "me lembra", "me lembre", "me avisa", "me avise"),
        instrucao=("Para lembretes, use criar_lembrete com a data e hora em ISO a partir da data "
                   "da mensagem; para ver, listar_lembretes; para cancelar o último, "
                   "cancelar_lembrete. Lembrete não é compromisso da agenda."),
    ),
    Skill(
        nome="notas",
        descricao="Consultar projetos, documentação e notas locais (RAG SQLite FTS5 / Obsidian).",
        ferramentas=(),
        termos=frozenset({
            "nota", "notas", "anotei", "anotacao", "anotacoes", "obsidian", "vault",
            "documentacao", "documento", "documentos", "readme", "arquitetura",
            "roadmap", "projetos", "repositorio", "contexto", "piper", "whisper",
            "openjarvis", "routinely", "fts5", "mcp",
        }),
        frases=("minhas notas", "meus projetos", "no projeto", "do projeto",
                "o que eu anotei", "na documentacao"),
    ),
)

_EXTRAS: list[Skill] = []


def registrar(skill: Skill) -> None:
    """Registra uma skill adicional (para extensões futuras: RAG, lembretes, MCP, etc.)."""
    for i, existente in enumerate(_EXTRAS):
        if existente.nome == skill.nome:
            _EXTRAS[i] = skill
            return
    _EXTRAS.append(skill)


def limpar_extras() -> None:
    """Remove skills extras registradas em tempo de execução (útil em testes)."""
    _EXTRAS.clear()


def catalogo(cfg: dict) -> list[Skill]:
    """Skills padrão + extras (extras com mesmo nome sobrescrevem padrão); `apps` lê [comandos.*]."""
    nomes_cmd = frozenset(
        normalizar(k) for k, v in cfg.get("comandos", {}).items() if isinstance(v, dict)
    )
    por_nome: dict[str, Skill] = {sk.nome: sk for sk in SKILLS_PADRAO}
    for sk in _EXTRAS:
        por_nome[sk.nome] = sk
    resultado: list[Skill] = []
    for sk in por_nome.values():
        if sk.nome == "apps" and nomes_cmd:
            resultado.append(Skill(
                nome=sk.nome,
                descricao=sk.descricao,
                ferramentas=sk.ferramentas,
                termos=sk.termos | nomes_cmd,
                frases=sk.frases,
                instrucao=sk.instrucao,
            ))
        else:
            resultado.append(sk)
    return resultado


def ativo(cfg: dict) -> bool:
    return bool(cfg.get("skills", {}).get("ativo", True))


_ACOES_MEMORIA_FATOS = frozenset({"apaga", "apague", "apagar", "esquece", "esqueca", "esquecer",
                                  "guarda", "guarde", "guardar", "lembra", "lembre", "lembrar"})


_PALAVRAS_LEMBRETE = frozenset({"lembra", "lembre", "lembrar", "lembrete", "lembretes"})


def _pontuar(skill: Skill, norm: str, palavras: set[str]) -> int:
    pontos = 0
    for frase in skill.frases:
        if frase in norm:
            pontos += 3
    comuns = palavras & skill.termos
    # "apaga da memória" / "lembra na memória" é memória de fatos, não RAM do PC.
    if skill.nome == "pc" and "memoria" in comuns and (palavras & _ACOES_MEMORIA_FATOS):
        comuns = comuns - {"memoria"}
    # Desligar/reiniciar sem alvo do PC ("desliga a luz", "reinicia o timer") não é energia.
    if skill.nome == "energia" and not palavras & set(pc._ALVOS_PC):
        return 0
    # "me lembra de desligar o computador às 22h" é lembrete, não pedido de energia.
    if skill.nome == "energia" and palavras & _PALAVRAS_LEMBRETE:
        return 0
    pontos += len(comuns)
    return pontos


def rotear(cfg: dict, texto: str, todas_ferramentas: list[dict] | None) -> RotaSkill:
    """Seleciona até `max_skills` skills compatíveis com `texto` e filtra `todas_ferramentas`.

    - Se `[skills] ativo = false`, devolve todas as ferramentas sem filtrar.
    - Sem ferramentas, classifica igual e devolve `ferramentas=[]`.
    - Se nenhuma skill pontuar, devolve `skills=("conversa",)` e `ferramentas=[]` (0 tools).
    """
    lista = list(todas_ferramentas or [])
    if not ativo(cfg):
        return RotaSkill(skills=("todas",) if lista else ("conversa",),
                         ferramentas=lista, instrucao="")

    norm = normalizar(texto)
    palavras = set(norm.split())
    max_skills = max(1, int(cfg.get("skills", {}).get("max_skills", 2)))

    pontuadas: list[tuple[int, int, Skill]] = []
    for idx, sk in enumerate(catalogo(cfg)):
        pts = _pontuar(sk, norm, palavras)
        if pts > 0:
            pontuadas.append((pts, -idx, sk))

    if not pontuadas:
        return RotaSkill(skills=("conversa",), ferramentas=[], instrucao="")

    pontuadas.sort(reverse=True)
    # Se a 1ª skill domina por >= 3x, não arrasta uma 2ª skill fraca (ex.: "projeto" em nota).
    if len(pontuadas) > 1 and pontuadas[0][0] >= 3 * pontuadas[1][0]:
        escolhidas = [pontuadas[0][2]]
    else:
        escolhidas = [sk for _, _, sk in pontuadas[:max_skills]]
    nomes_permitidos = {nome for sk in escolhidas for nome in sk.ferramentas}
    filtradas = [
        t for t in lista
        if (t.get("function") or {}).get("name") in nomes_permitidos
    ]
    # A instrução fala das ferramentas da skill: sem elas no envio, não faz sentido.
    instrucoes = [sk.instrucao for sk in escolhidas if sk.instrucao] if filtradas else []
    return RotaSkill(
        skills=tuple(sk.nome for sk in escolhidas),
        ferramentas=filtradas,
        instrucao=" ".join(instrucoes),
    )


def aplicar_instrucao(mensagens: list[dict], instrucao: str) -> list[dict]:
    """Retorna cópia rasa das mensagens com `instrucao` anexada só ao system deste turno."""
    if not instrucao:
        return mensagens
    copia = [dict(m) for m in mensagens]
    if copia and copia[0].get("role") == "system":
        copia[0]["content"] = f"{copia[0]['content']}\n{instrucao}"
    else:
        copia.insert(0, {"role": "system", "content": instrucao})
    return copia
