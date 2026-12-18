"""
O relatório por tema em JSON, na parte que o código calcula
(docs/SPEC_RELATORIO_POR_TEMA.md, §3 e §5.1; Fase 1).

Entra a agregação da Análise Geral (prosodia_relatorio.agregar), os grupos de
subtemas de cada tag (prosodia_subtemas) e o que o cabeçalho pede; sai o
documento do esquema de relatorio_esquema, que relatorio_html desenha:

- um capítulo por tag aberta (e por categoria de subtemas fixos, na taxonomia
  mista), do mais citado ao menos, com "Outros" por último;
- os subcapítulos, um por grupo de subtemas, com a contagem por respondente
  (a união dos respondentes dos subtemas do grupo) e as polaridades unidas;
- as falas candidatas de cada capítulo, por id, com a máscara aplicada;
- as reclamações, em ordem determinística (faixa, respondentes, intensidade
  da voz, capítulo), com a etiqueta de voz só quando ela diz algo.

Os campos que a IA escreve (o que foi dito, crítica, hipótese, recomendação,
resumo, leituras) saem vazios: a Fase 2 os preenche. Até lá, cada
subcapítulo já leva até duas falas escolhidas aqui, para o documento ser
legível e conferível sem a IA. `markdown_do_relatorio` escreve o documento em
markdown, para a base de conhecimento e o .md.
"""

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from utils import prosodia_mascara as mascara
from utils import prosodia_relatorio as rel
from utils import prosodia_signals as sinais
from utils import relatorio_esquema as esquema
from utils.prosodia_subtemas import OUTROS_ASSUNTOS, Consolidacao
from utils.prosodia_temas import OUTROS, Taxonomia, chave_rotulo, juntar_polaridades

TITULO_OUTROS = "Avaliação geral e outros assuntos"
# A seção das críticas: era "Reclamações e feedbacks negativos" até dez/2026.
TITULO_OPORTUNIDADES = "Oportunidades de melhoria"
SELO_OUTROS = "Fora da taxonomia validada com a cliente"
OUTROS_ASSUNTOS_DE_OUTROS = "Outros assuntos"

# Falas candidatas (§5.3): até 12 por capítulo, de respondentes diferentes,
# com pelo menos 6 palavras e alguma informação além da cortesia.
MAX_CANDIDATAS = 12
MIN_PALAVRAS = 6
MIN_PALAVRAS_DE_CONTEUDO = 2
MAX_FALAS_POR_SUBCAPITULO = 2
MAX_FALAS_POR_RECLAMACAO = 2
# Menção isolada: até duas falas, de respondentes diferentes, a crítica
# primeiro. Com uma só, "2 elogios" mostrava um elogio e o outro sumia.
MAX_FALAS_ISOLADA = 2
# Falas dos subtemas que ficaram sem subcapítulo ("Outros assuntos"), uma por
# subtema, as críticas primeiro: a contagem dizia "1 elogio · 1 crítica" e só
# uma das duas aparecia (na Bela Vista II, primeiro o elogio, depois a crítica).
MAX_FALAS_DEMAIS = 3
_MAX_DEMAIS = 8

_ORDEM_DA_FAIXA = {rel.PADRAO: 0, rel.SINAL: 1, rel.MENCAO_ISOLADA: 2}
# A intensidade da voz na ordem das reclamações: irritação antes de resignação,
# antes dos demais (§3.6).
_IRRITACAO = "Irritação perceptível na voz"
_RESIGNACAO = "Crítica dita com resignação, sem irritação na voz"
_ORDEM_DA_INTENSIDADE = {_IRRITACAO: 0, _RESIGNACAO: 1}

_DIRECOES = {rel.ACIMA: "acima", rel.NO_HABITUAL: "habitual", rel.ABAIXO: "abaixo"}
_NIVEIS = {"alta": "alta", "média": "media", "baixa": "baixa"}

# Palavras que não contam como informação numa fala: cortesia, aprovação
# genérica e as de ligação. Fala só com elas é "gostei muito, tudo ótimo".
_SEM_INFORMACAO = frozenset("""
a o e é de da do das dos em na no nas nos um uma uns umas que se pra para com por pelo pela isso
essa esse esta este aqui ali lá eu ele ela nós gente a gente você vocês meu minha seu sua tá
está estou estava sou era foi ser ter tem tinha muito muita muitos muitas bem mais menos
só também sempre todo toda todos todas tudo nada né então assim aí ai bom boa bons boas
dia tarde noite obrigado obrigada olá ola oi gostei gosto gostando adoro adorei amo amei
excelente ótimo ótima otimo otima top legal parabéns parabens show perfeito perfeita
maravilhoso maravilhosa maravilha sensacional incrível incrivel demais nota dez mil sim
não nao pessoal academia smart fit smartfit unidade coisa coisas tipo assim acho achei
""".split())

_PALAVRA = re.compile(r"[^\W\d_]+", re.UNICODE)


def _inicial_maiuscula(texto: str) -> str:
    texto = " ".join(str(texto or "").split())
    return texto[:1].upper() + texto[1:]


def _palavras(texto: str) -> List[str]:
    return [p.casefold() for p in _PALAVRA.findall(texto or "")]


def palavras_de_conteudo(texto: str) -> int:
    return sum(1 for p in _palavras(texto) if len(p) >= 3 and p not in _SEM_INFORMACAO)


def fala_informativa(texto: str) -> bool:
    """A fala serve de candidata: 6 palavras ou mais, e não só cortesia ou aprovação genérica."""
    return len(_palavras(texto)) >= MIN_PALAVRAS and palavras_de_conteudo(texto) >= MIN_PALAVRAS_DE_CONTEUDO


# ---------------------------------------------------------------------------
# Contexto do documento
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Cabecalho:
    """O que o documento precisa e a agregação não sabe."""

    projeto: str
    recorte: str
    gerado_em: str
    periodo: Tuple[str, ...] = ()
    modelo: str = ""
    contexto: str = ""
    taxonomia_status: Optional[str] = None
    taxonomia_da_ia: bool = False
    arquivo_do_anexo: str = ""
    # O que a máscara nunca troca (prosodia_mascara.preservar_do_projeto).
    preservar: Tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Peças internas
# ---------------------------------------------------------------------------

@dataclass
class _Ocorrencia:
    """Um trecho classificado num capítulo, com o grupo em que caiu."""

    respondente: str
    trecho: rel.Trecho
    leitura: rel.LeituraTrecho
    grupo: str
    detalhe: str
    critica: bool
    unidade: str

    @property
    def chave(self) -> Tuple[int, int]:
        return (self.trecho.audio_id, self.trecho.linha)

    @property
    def qualidade(self) -> Tuple[int, float]:
        nota = abs(self.trecho.nota_texto) if self.trecho.nota_texto is not None else 0.0
        return (min(palavras_de_conteudo(self.trecho.fala), 20), nota)


@dataclass
class _Grupo:
    """Um grupo de subtemas no recorte: quem tratou dele e como."""

    nome: str
    polaridade_por_respondente: Dict[str, str] = field(default_factory=dict)
    detalhes: Counter = field(default_factory=Counter)
    grafia: Dict[str, str] = field(default_factory=dict)
    quem_por_detalhe: Dict[str, Set[str]] = field(default_factory=dict)

    @property
    def respondentes(self) -> int:
        return len(self.polaridade_por_respondente)

    @property
    def polaridades(self) -> Dict[str, int]:
        return dict(Counter(self.polaridade_por_respondente.values()))


@dataclass
class _Fonte:
    """De onde sai um capítulo: uma tag, uma categoria de subtemas fixos, ou Outros."""

    tipo: str
    tema: str
    rotulos: Tuple[str, ...]
    linha: Optional[rel.LinhaTema] = None
    ordem: int = 0


class _Trechos:
    """Os trechos citados no documento, por id, cada um mascarado uma vez."""

    def __init__(self, preservar: Sequence[str]):
        self.preservar = list(preservar)
        self.por_chave: Dict[Tuple[int, int], str] = {}
        self.documento: Dict[str, dict] = {}
        # Falas já mostradas num capítulo: o seguinte prefere outras.
        self.citadas: Set[Tuple[int, int]] = set()

    def id_de(self, ocorrencia: _Ocorrencia, capitulo: str, subcapitulo: Optional[str]) -> str:
        if ocorrencia.chave in self.por_chave:
            return self.por_chave[ocorrencia.chave]
        identificador = "t{}".format(len(self.documento) + 1)
        texto = rel._fala(ocorrencia.trecho.fala)
        mascarado = mascara.mascarar_fala(texto, self.preservar, nomes=ocorrencia.critica)
        nota = ocorrencia.trecho.nota_texto
        self.documento[identificador] = {
            "alias": ocorrencia.trecho.alias,
            "tempo": rel._tempo(ocorrencia.trecho.inicio_s),
            "texto": mascarado,
            "nota": round(nota, 2) if nota is not None else None,
            "polaridade": ocorrencia.trecho.polaridade,
            "mascarado": mascarado != texto,
            "critica": ocorrencia.critica,
            "unidade": ocorrencia.unidade or None,
            "capitulo": capitulo,
            "subcapitulo": subcapitulo,
            "voz": quadrante_do_trecho(ocorrencia.trecho, ocorrencia.leitura),
        }
        self.por_chave[ocorrencia.chave] = identificador
        return identificador


# ---------------------------------------------------------------------------
# Capítulos
# ---------------------------------------------------------------------------

def _fontes(agregacao: rel.Agregacao, taxonomia: Taxonomia) -> List[_Fonte]:
    """As fontes de capítulo com menção, do mais citado ao menos, com Outros no fim."""
    linhas = {tema.subtema: tema for tema in agregacao.temas}
    fontes: List[_Fonte] = []
    for ordem, (categoria, subtemas) in enumerate(taxonomia.categorias().items()):
        abertas = [s for s in subtemas if s.aberta and not s.alerta]
        fixos = [s for s in subtemas if not s.aberta and not s.alerta]
        for subtema in abertas:
            if subtema.rotulo in linhas:
                fontes.append(_Fonte("tag", subtema.rotulo, (subtema.rotulo,), linhas[subtema.rotulo], ordem))
        citados = tuple(s.rotulo for s in fixos if s.rotulo in linhas)
        if citados:
            fontes.append(_Fonte("categoria", categoria, citados, None, ordem))
    respondentes = {id(f): _respondentes_da_fonte(agregacao, f) for f in fontes}
    fontes.sort(key=lambda f: (-len(respondentes[id(f)]), f.ordem, chave_rotulo(f.tema)))
    if agregacao.outros is not None:
        fontes.append(_Fonte("outros", TITULO_OUTROS, (OUTROS,), agregacao.outros, len(fontes)))
    return fontes


def _respondentes_da_fonte(agregacao: rel.Agregacao, fonte: _Fonte) -> Set[str]:
    return {m.respondente for m in agregacao.mencoes if m.rotulo in fonte.rotulos}


def _polaridades_por_respondente(mencoes: Iterable[rel.MencaoDoAudio]) -> Dict[str, str]:
    por: Dict[str, str] = {}
    for mencao in mencoes:
        anterior = por.get(mencao.respondente)
        por[mencao.respondente] = juntar_polaridades(anterior, mencao.polaridade) if anterior else mencao.polaridade
    return por


def _agrupador(fonte: _Fonte, consolidacao: Consolidacao, agregacao: rel.Agregacao):
    """A função (rótulo, subtema) -> grupo de um capítulo.

    Na tag, o grupo da consolidação; na categoria, o subtema fixo; em Outros,
    o candidato a tag nova (3 ou mais respondentes no projeto), com a grafia
    do projeto, e o resto na sobra.
    """
    if fonte.tipo == "categoria":
        return lambda rotulo, detalhe: rotulo.split(">", 1)[-1].strip()
    if fonte.tipo == "outros":
        candidatos = {chave_rotulo(nome): nome for nome, _ in agregacao.candidatos}
        return lambda rotulo, detalhe: candidatos.get(chave_rotulo(detalhe), OUTROS_ASSUNTOS)
    tag = fonte.rotulos[0]
    return lambda rotulo, detalhe: consolidacao.nome_do_grupo(tag, detalhe)


def _voz(voz: rel.LeituraVoz, polaridade_predominante: str) -> dict:
    frase = rel.sinal_emocional(voz, polaridade_predominante)
    return {
        "avaliavel": voz.avaliavel,
        "respondentes_com_voz": voz.respondentes,
        "direcao": _DIRECOES.get(voz.direcao, "") if voz.avaliavel else "",
        "nivel": _NIVEIS.get(voz.nivel, "") if voz.avaliavel else "",
        "qualificador": voz.qualificador if voz.avaliavel else "",
        "frase": "" if frase in (rel.SEM_DESTAQUE, rel.SEM_VOZ) else frase,
    }


def _critica(trecho: rel.Trecho) -> bool:
    """A fala é crítica: menção negativa, ou trecho de nota até -0,2 numa menção mista (§3.6)."""
    if trecho.polaridade == "negativa":
        return True
    return trecho.polaridade == "mista" and trecho.nota_texto is not None and trecho.nota_texto <= -rel.LIMIAR_TEXTO


def _escolher(
    ocorrencias: Sequence[_Ocorrencia],
    quantas: int,
    excluir: Set[str] = frozenset(),
    evitar: Set[Tuple[int, int]] = frozenset(),
) -> List[_Ocorrencia]:
    """As melhores falas, uma por respondente; as de `evitar` (já citadas noutro capítulo) por último."""
    escolhidas: List[_Ocorrencia] = []
    vistos = set(excluir)
    for ocorrencia in sorted(
        ocorrencias,
        key=lambda o: (o.chave in evitar, -o.qualidade[0], -o.qualidade[1], o.trecho.alias, o.trecho.linha),
    ):
        if ocorrencia.respondente in vistos:
            continue
        vistos.add(ocorrencia.respondente)
        escolhidas.append(ocorrencia)
        if len(escolhidas) >= quantas:
            break
    return escolhidas


def _candidatas(ocorrencias: Sequence[_Ocorrencia], ordem_dos_grupos: Sequence[str]) -> List[_Ocorrencia]:
    """Até 12 falas do capítulo, de respondentes diferentes, revezando entre os grupos.

    O revezamento dá a cada subcapítulo pelo menos uma candidata antes de o
    primeiro ganhar a segunda. Se o capítulo tem crítica, pelo menos uma
    candidata é crítica.
    """
    validas = [o for o in ocorrencias if fala_informativa(o.trecho.fala)]
    por_grupo = {nome: [o for o in validas if o.grupo == nome] for nome in ordem_dos_grupos}
    for lista in por_grupo.values():
        lista.sort(key=lambda o: (-o.qualidade[0], -o.qualidade[1], o.trecho.alias, o.trecho.linha))
    escolhidas: List[_Ocorrencia] = []
    vistos: Set[str] = set()
    while len(escolhidas) < MAX_CANDIDATAS:
        avancou = False
        for nome in ordem_dos_grupos:
            lista = por_grupo[nome]
            while lista and lista[0].respondente in vistos:
                lista.pop(0)
            if lista and len(escolhidas) < MAX_CANDIDATAS:
                escolhida = lista.pop(0)
                escolhidas.append(escolhida)
                vistos.add(escolhida.respondente)
                avancou = True
        if not avancou:
            break
    criticas = [o for o in validas if o.critica]
    if criticas and not any(o.critica for o in escolhidas):
        melhor = _escolher(criticas, 1)[0]
        if len(escolhidas) >= MAX_CANDIDATAS:
            escolhidas.pop()
        escolhidas = [o for o in escolhidas if o.respondente != melhor.respondente] + [melhor]
    return escolhidas


def _demais(grupo: Optional[_Grupo], rotulo: str) -> Optional[str]:
    """A linha dos subtemas que não viraram subcapítulo, com os respondentes de cada um."""
    if grupo is None or not grupo.detalhes:
        return None
    itens = sorted(
        ((grupo.grafia[chave], len(grupo.quem_por_detalhe[chave])) for chave in grupo.detalhes),
        key=lambda item: (-item[1], chave_rotulo(item[0])),
    )
    partes = ["{} {}".format(nome, n) for nome, n in itens[:_MAX_DEMAIS]]
    if len(itens) > _MAX_DEMAIS:
        partes.append("e mais {}".format(len(itens) - _MAX_DEMAIS))
    return "{}: {}".format(rotulo, " · ".join(partes))


def _falas_da_sobra(ocorrencias: Sequence[_Ocorrencia], citadas: Set[Tuple[int, int]]) -> List[_Ocorrencia]:
    """Uma fala por subtema da linha "Outros assuntos", até 3: os subtemas com crítica primeiro,
    depois os de mais respondentes; dentro do subtema, a crítica antes do elogio."""
    por_subtema: Dict[str, List[_Ocorrencia]] = {}
    for ocorrencia in ocorrencias:
        por_subtema.setdefault(chave_rotulo(ocorrencia.detalhe), []).append(ocorrencia)
    ordem = sorted(
        por_subtema.items(),
        key=lambda item: (
            not any(o.critica for o in item[1]),
            -len({o.respondente for o in item[1]}),
            item[0],
        ),
    )
    escolhidas: List[_Ocorrencia] = []
    for _, lista in ordem:
        criticas = [o for o in lista if o.critica]
        melhor = _escolher(criticas or lista, 1, evitar=citadas)
        if melhor and melhor[0].chave not in {o.chave for o in escolhidas}:
            escolhidas.append(melhor[0])
        if len(escolhidas) >= MAX_FALAS_DEMAIS:
            break
    return escolhidas


@dataclass
class _Capitulo:
    """O capítulo pronto e o que as reclamações precisam dele."""

    documento: dict
    fonte: _Fonte
    grupos: Dict[str, _Grupo]
    ordem_dos_grupos: List[str]
    ocorrencias: List[_Ocorrencia]
    mencoes: List[rel.MencaoDoAudio]
    subcapitulo_do_grupo: Dict[str, Tuple[str, str]]
    grupo_de: object  # (rótulo, subtema) -> nome do grupo


def _capitulo(
    numero: int,
    fonte: _Fonte,
    agregacao: rel.Agregacao,
    consolidacao: Consolidacao,
    trechos: _Trechos,
) -> _Capitulo:
    total = agregacao.n_respondentes
    cid = "c{}".format(numero)
    grupo_de = _agrupador(fonte, consolidacao, agregacao)
    mencoes = [m for m in agregacao.mencoes if m.rotulo in fonte.rotulos]
    por_respondente = _polaridades_por_respondente(mencoes)
    n = len(por_respondente)
    polaridades = dict(Counter(por_respondente.values()))
    predominante = rel.predominante(polaridades)

    # Grupos (subcapítulos e a sobra).
    grupos: Dict[str, _Grupo] = {}
    for mencao in mencoes:
        nome = grupo_de(mencao.rotulo, mencao.detalhe)
        grupo = grupos.setdefault(nome, _Grupo(nome))
        anterior = grupo.polaridade_por_respondente.get(mencao.respondente)
        grupo.polaridade_por_respondente[mencao.respondente] = (
            juntar_polaridades(anterior, mencao.polaridade) if anterior else mencao.polaridade
        )
        chave = chave_rotulo(mencao.detalhe) if fonte.tipo != "categoria" else chave_rotulo(nome)
        if chave:
            grupo.grafia.setdefault(chave, mencao.detalhe or nome)
            grupo.quem_por_detalhe.setdefault(chave, set()).add(mencao.respondente)
            grupo.detalhes[chave] = len(grupo.quem_por_detalhe[chave])
    sobra = OUTROS_ASSUNTOS
    nomeados = sorted(
        (g for nome, g in grupos.items() if nome != sobra),
        key=lambda g: (-g.respondentes, chave_rotulo(g.nome)),
    )
    ordem_dos_grupos = [g.nome for g in nomeados] + ([sobra] if sobra in grupos else [])

    # Faixa e voz do capítulo.
    if fonte.tipo == "tag":
        linha = fonte.linha
        faixa = linha.faixa
        voz = linha.voz
    else:
        faixa = rel.faixa(n, total) or "" if fonte.tipo == "categoria" else ""
        voz = rel.ler_voz(
            ((resp, leitura) for rotulo in fonte.rotulos for resp, _, leitura in agregacao.ocorrencias.get(rotulo, [])),
            predominante,
        )
    isolada = faixa == rel.MENCAO_ISOLADA

    # Ocorrências (trechos), sem as falas de alerta.
    unidade_do_audio = {a.audio_id: a.unidade for a in agregacao.recorte}
    ocorrencias: List[_Ocorrencia] = []
    vistas: Set[Tuple[int, int]] = set()
    for rotulo in fonte.rotulos:
        for respondente, trecho, leitura in agregacao.ocorrencias.get(rotulo, []):
            chave = (trecho.audio_id, trecho.linha)
            if chave in agregacao.falas_de_alerta or chave in vistas:
                continue
            vistas.add(chave)
            ocorrencias.append(_Ocorrencia(
                respondente, trecho, leitura,
                grupo_de(rotulo, trecho.detalhe),
                trecho.detalhe if fonte.tipo != "categoria" else rotulo.split(">", 1)[-1].strip(),
                _critica(trecho),
                unidade_do_audio.get(trecho.audio_id, ""),
            ))

    candidatas = _candidatas(ocorrencias, ordem_dos_grupos)

    documento = {
        "id": cid,
        "numero": numero,
        "tema": fonte.tema if fonte.tipo != "outros" else TITULO_OUTROS,
        "tipo": fonte.tipo,
        "faixa": faixa,
        "respondentes": n,
        "total": total,
        "polaridades": polaridades,
        "voz": _voz(voz, predominante),
        "fatias": fatias_do_tema(ocorrencias, por_respondente),
        "delta": None,
        "selo": SELO_OUTROS if fonte.tipo == "outros" else None,
        "texto": None,
        "falas": [],
        "subcapitulos": [],
        "demais": None,
        "demais_falas": [],
        "candidatas": [],
    }
    delta = agregacao.delta
    if fonte.tipo == "tag" and delta is not None and delta.exibir and fonte.linha.anteriores is not None:
        documento["delta"] = {
            "anteriores": fonte.linha.anteriores,
            "novos": fonte.linha.novos or 0,
            "total_anteriores": delta.anteriores,
            "total_novos": delta.novos,
            "tendencia": delta.sustenta_tendencia,
        }

    subcapitulo_do_grupo: Dict[str, Tuple[str, str]] = {}
    if isolada:
        documento["texto"] = ""
        base = candidatas or ocorrencias
        criticas = _escolher([o for o in base if o.critica], 1, evitar=trechos.citadas)
        escolhida = (criticas + _escolher(
            base, MAX_FALAS_ISOLADA, excluir={o.respondente for o in criticas}, evitar=trechos.citadas,
        ))[:MAX_FALAS_ISOLADA]
        if not escolhida:
            escolhida = _escolher(ocorrencias, 1, evitar=trechos.citadas)
        documento["falas"] = [trechos.id_de(o, cid, None) for o in escolhida]
        trechos.citadas.update(o.chave for o in escolhida)
    else:
        if fonte.tipo == "outros":
            documento["texto"] = ""
        for indice, grupo in enumerate(nomeados, 1):
            sid = "{}.s{}".format(cid, indice)
            numero_sub = "{}.{}".format(numero, indice)
            subcapitulo_do_grupo[grupo.nome] = (sid, numero_sub)
            # Até a IA escolher (Fase 2): a melhor crítica, se houver, e a melhor das
            # demais, de preferência falas que nenhum capítulo anterior mostrou. Sem
            # candidata no grupo (falas curtas), vale a melhor fala dele.
            do_grupo = [o for o in candidatas if o.grupo == grupo.nome] or _escolher(
                [o for o in ocorrencias if o.grupo == grupo.nome], 1, evitar=trechos.citadas
            )
            criticas = [o for o in do_grupo if o.critica]
            primeira = _escolher(criticas, 1, evitar=trechos.citadas)
            falas = (primeira + _escolher(
                [o for o in do_grupo if not o.critica], MAX_FALAS_POR_SUBCAPITULO,
                excluir={o.respondente for o in primeira}, evitar=trechos.citadas,
            ))[:MAX_FALAS_POR_SUBCAPITULO]
            trechos.citadas.update(o.chave for o in falas)
            criticas_do_grupo = [o for o in ocorrencias if o.grupo == grupo.nome and o.critica]
            tem_critica = bool(criticas_do_grupo)
            # A crítica traz pelo menos uma fala (§15, item 5.3), mesmo curta.
            falas_criticas = _escolher(criticas, MAX_FALAS_POR_SUBCAPITULO) or _escolher(criticas_do_grupo, 1)
            documento["subcapitulos"].append({
                "id": sid,
                "numero": numero_sub,
                "nome": _inicial_maiuscula(grupo.nome),
                "respondentes": grupo.respondentes,
                "polaridades": grupo.polaridades,
                "subtemas": [grupo.grafia[c] for c, _ in sorted(grupo.detalhes.items(), key=lambda i: (-i[1], i[0]))],
                "o_que_foi_dito": "",
                "critica": {
                    "resumo": "",
                    "falas": [trechos.id_de(o, cid, sid) for o in falas_criticas],
                } if tem_critica else None,
                "falas": [trechos.id_de(o, cid, sid) for o in falas],
            })
        documento["demais"] = _demais(
            grupos.get(sobra), OUTROS_ASSUNTOS_DE_OUTROS if fonte.tipo == "outros" else OUTROS_ASSUNTOS
        )
        # Cada subtema que não virou subcapítulo leva uma fala junto da linha.
        falas_da_sobra = _falas_da_sobra([o for o in ocorrencias if o.grupo == sobra], trechos.citadas)
        documento["demais_falas"] = [trechos.id_de(o, cid, None) for o in falas_da_sobra]
        trechos.citadas.update(o.chave for o in falas_da_sobra)
    documento["candidatas"] = [
        trechos.id_de(o, cid, subcapitulo_do_grupo.get(o.grupo, (None,))[0]) for o in candidatas
    ]
    return _Capitulo(documento, fonte, grupos, ordem_dos_grupos, ocorrencias, mencoes, subcapitulo_do_grupo, grupo_de)


# ---------------------------------------------------------------------------
# Fatias do Termômetro por tema: Saúde, Neutro e Oportunidade de melhoria
# ---------------------------------------------------------------------------
#
# A mesma régua do Termômetro (índice combinado: metade texto, metade voz, com
# corte em ±0,2), lida só nas falas de cada respondente naquele tema. Fica ao
# lado da polaridade do texto (elogio, misto, crítica), que diz o que foi dito.

SAUDE = "saude"
NEUTRO = "neutro"
OPORTUNIDADE = "oportunidade"
FATIAS = (SAUDE, NEUTRO, OPORTUNIDADE)
_SINAL_DA_POLARIDADE = {"positiva": 1.0, "negativa": -1.0}
PESO_TEXTO = sinais.PESO_TEXTO_INDICE
PESO_VOZ = sinais.PESO_VOZ_INDICE


def _valor_da_fala(trecho: rel.Trecho, leitura: rel.LeituraTrecho) -> Optional[float]:
    """O índice de uma fala: metade texto e metade voz, ou só o texto quando a fala não tem voz."""
    texto = _texto_do_trecho(trecho)
    if texto is None:
        return None
    if _com_voz(leitura):
        return PESO_TEXTO * texto + PESO_VOZ * leitura.voz
    return texto


def fatia(valor: float) -> str:
    if valor >= rel.LIMIAR_TEXTO:
        return SAUDE
    if valor <= -rel.LIMIAR_TEXTO:
        return OPORTUNIDADE
    return NEUTRO


def fatias_do_tema(ocorrencias: Sequence["_Ocorrencia"], polaridade_por_respondente: Dict[str, str]) -> dict:
    """Quantos respondentes do tema caem em Saúde, Neutro e Oportunidade de melhoria.

    O valor de cada respondente é a média das falas dele no tema (índice
    combinado na fala com voz, só o texto na fala sem voz). O respondente sem
    fala no tema (a fala dele é de alerta, ou a classificação não apontou a
    linha) entra pela polaridade da menção. `so_texto` conta quem não tem voz
    em nenhuma fala do tema.
    """
    valores: Dict[str, List[float]] = {}
    com_voz: Set[str] = set()
    for ocorrencia in ocorrencias:
        valor = _valor_da_fala(ocorrencia.trecho, ocorrencia.leitura)
        if valor is None:
            continue
        valores.setdefault(ocorrencia.respondente, []).append(valor)
        if _com_voz(ocorrencia.leitura):
            com_voz.add(ocorrencia.respondente)
    contagem = Counter()
    for respondente, polaridade in polaridade_por_respondente.items():
        lista = valores.get(respondente)
        valor = sum(lista) / len(lista) if lista else _SINAL_DA_POLARIDADE.get(polaridade, 0.0)
        contagem[fatia(valor)] += 1
    resultado = {nome: contagem.get(nome, 0) for nome in FATIAS}
    resultado["so_texto"] = sum(1 for r in polaridade_por_respondente if r not in com_voz)
    return resultado


# ---------------------------------------------------------------------------
# Assuntos por áudio
# ---------------------------------------------------------------------------

def assuntos_por_audio(capitulos: Sequence["_Capitulo"], contados: Iterable[int]) -> dict:
    """Quantos capítulos (assuntos) cada áudio contado trouxe: um áudio pode ter várias tags.

    Um assunto é um capítulo do relatório (uma tag, uma categoria de subtemas
    fixos, ou "Avaliação geral e outros assuntos"). A tag de alerta não é
    capítulo e fica fora.
    """
    por_audio: Dict[int, Set[str]] = {int(a): set() for a in contados}
    for capitulo in capitulos:
        for mencao in capitulo.mencoes:
            if mencao.audio_id in por_audio:
                por_audio[mencao.audio_id].add(capitulo.documento["id"])
    quantos = [len(ids) for ids in por_audio.values()]
    distribuicao = Counter(min(n, 3) for n in quantos)
    citados = set().union(*por_audio.values()) if por_audio else set()
    return {
        "audios": len(quantos),
        "assuntos": len(citados),
        "media_por_audio": round(sum(quantos) / len(quantos), 1) if quantos else 0.0,
        "maximo": max(quantos) if quantos else 0,
        "um": distribuicao.get(1, 0),
        "dois": distribuicao.get(2, 0),
        "tres_ou_mais": distribuicao.get(3, 0),
        "nenhum": distribuicao.get(0, 0),
    }


_POLARIDADE_EM_PALAVRA = {"positiva": "elogio", "negativa": "crítica", "mista": "mista", "neutra": "neutra"}
TITULO_AUDIOS_E_TAGS = "Áudios, tags e frases (conferência da classificação)"


def audios_e_tags_markdown(agregacao: rel.Agregacao) -> str:
    """Cada áudio contado com as tags que recebeu e a frase que levou a cada uma, para o Anexo técnico.

    É a lista que a cliente usa para conferir a classificação automática
    (reunião de dez/2026): uma linha por frase classificada, e a mesma frase
    aparece em cada tag em que caiu. As frases vão como foram ditas, sem a
    máscara do corpo; a fala de alerta crítico fica fora e o relatório a
    traz só no bloco de alertas. Menção sem frase apontada sai com "—".
    """
    unidade_do_audio = {a.audio_id: a.unidade for a in agregacao.recorte}
    contados = set(agregacao.contados)
    frases: Dict[Tuple[int, str, str], List[rel.Trecho]] = {}
    for rotulo, lista in agregacao.ocorrencias.items():
        for _, trecho, _ in lista:
            frases.setdefault((trecho.audio_id, rotulo, chave_rotulo(trecho.detalhe)), []).append(trecho)
    mencoes_por_audio: Dict[int, List[rel.MencaoDoAudio]] = {}
    for mencao in agregacao.mencoes:
        if mencao.audio_id in contados:
            mencoes_por_audio.setdefault(mencao.audio_id, []).append(mencao)
    com_unidade = agregacao.por_unidade
    linhas: List[List[str]] = []
    for audio_id in sorted(contados, key=lambda i: agregacao.aliases.get(i, "")):
        alias = agregacao.aliases.get(audio_id, str(audio_id))
        unidade = unidade_do_audio.get(audio_id) or "—"
        mencoes = mencoes_por_audio.get(audio_id, [])
        if not mencoes:
            linhas.append([alias, unidade, "—", "—", "Nenhuma tag: o áudio não tratou de tema da taxonomia."])
            continue
        usadas: Set[Tuple[int, str, str]] = set()
        itens: List[Tuple[str, str, str, List[rel.Trecho]]] = []
        for mencao in mencoes:
            chave = (audio_id, mencao.rotulo, chave_rotulo(mencao.detalhe))
            if chave in usadas:
                continue
            usadas.add(chave)
            itens.append((mencao.rotulo, mencao.detalhe, mencao.polaridade, frases.get(chave, [])))
        # Frase de uma tag do áudio cujo subtema não bate com o da menção: entra assim mesmo.
        for chave, trechos in frases.items():
            if chave[0] == audio_id and chave not in usadas:
                usadas.add(chave)
                itens.append((chave[1], trechos[0].detalhe, trechos[0].polaridade, trechos))
        for rotulo, detalhe, polaridade, trechos in itens:
            tag = rotulo if rotulo != OUTROS else "Outros (fora da taxonomia)"
            if detalhe:
                tag += " › " + _inicial_maiuscula(detalhe)
            trechos = sorted(trechos, key=lambda t: t.linha)
            if not trechos:
                linhas.append([alias, unidade, tag, _POLARIDADE_EM_PALAVRA.get(polaridade, "—"), "—"])
            for trecho in trechos:
                if (trecho.audio_id, trecho.linha) in agregacao.falas_de_alerta:
                    texto = "Fala de alerta crítico: fica fora desta lista e aparece só no bloco de alertas."
                else:
                    texto = "“{}”".format(rel._celula(trecho.fala)) + (
                        " ({})".format(rel._tempo(trecho.inicio_s)) if trecho.inicio_s is not None else ""
                    )
                linhas.append([alias, unidade, tag, _POLARIDADE_EM_PALAVRA.get(trecho.polaridade, "—"), texto])
    if not linhas:
        return "Nenhum áudio contado no recorte."
    cabecalho = ["Áudio", "Unidade", "Tag › subtema", "Polaridade", "Frase"]
    if not com_unidade:
        cabecalho.pop(1)
        linhas = [linha[:1] + linha[2:] for linha in linhas]
    return (
        "Uma linha por frase classificada: a mesma frase aparece em cada tag em que caiu, e um áudio pode ter "
        "várias tags. As frases estão como foram ditas, sem máscara, para a conferência da classificação.\n\n"
        + rel._tabela(cabecalho, linhas)
    )


# ---------------------------------------------------------------------------
# Reclamações
# ---------------------------------------------------------------------------

@dataclass
class _Reclamacao:
    titulo: str
    capitulo: _Capitulo
    origem: str
    ordem_no_capitulo: int
    criticos: Set[str]
    ocorrencias_criticas: List[_Ocorrencia]
    unidades: Counter
    # O grupo de origem quando a reclamação é um subcapítulo; vazio na sobra e no capítulo isolado.
    grupo: str = ""


def _unidades_ordenadas(contagem: Counter) -> List[str]:
    return [u for u, _ in sorted(contagem.items(), key=lambda i: (-i[1], chave_rotulo(i[0]))) if u]


def _reclamacoes_do_capitulo(capitulo: _Capitulo, mistas_sem_trecho: List[int]) -> List[_Reclamacao]:
    """As unidades de reclamação de um capítulo: cada subcapítulo, cada subtema da sobra, ou o capítulo isolado."""
    doc = capitulo.documento
    numero = str(doc["numero"])
    isolada = doc["faixa"] == rel.MENCAO_ISOLADA

    def chave_da_unidade(grupo: str, detalhe: str) -> Tuple[str, str, int]:
        if isolada:
            return ("capitulo", numero, 0)
        if grupo in capitulo.subcapitulo_do_grupo:
            _, origem = capitulo.subcapitulo_do_grupo[grupo]
            return ("grupo:" + grupo, origem, capitulo.ordem_dos_grupos.index(grupo))
        return ("sobra:" + chave_rotulo(detalhe), numero, len(capitulo.ordem_dos_grupos) + 1)

    negativos: Dict[Tuple[str, str, int], Set[str]] = {}
    mistos: Dict[Tuple[str, str, int], Set[str]] = {}
    titulos: Dict[Tuple[str, str, int], Counter] = {}
    unidades: Dict[Tuple[str, str, int], Dict[str, Set[str]]] = {}
    for mencao in capitulo.mencoes:
        grupo = capitulo.grupo_de(mencao.rotulo, mencao.detalhe)
        chave = chave_da_unidade(grupo, mencao.detalhe)
        if mencao.polaridade == "negativa":
            negativos.setdefault(chave, set()).add(mencao.respondente)
        elif mencao.polaridade == "mista":
            mistos.setdefault(chave, set()).add(mencao.respondente)
        if mencao.polaridade in ("negativa", "mista"):
            titulos.setdefault(chave, Counter())[mencao.detalhe or ""] += 1
            unidades.setdefault(chave, {}).setdefault(mencao.respondente, set()).add(mencao.unidade)

    criticas_por_chave: Dict[Tuple[str, str, int], List[_Ocorrencia]] = {}
    for ocorrencia in capitulo.ocorrencias:
        if ocorrencia.critica:
            criticas_por_chave.setdefault(chave_da_unidade(ocorrencia.grupo, ocorrencia.detalhe), []).append(ocorrencia)

    reclamacoes = []
    for chave in sorted(set(negativos) | set(mistos), key=lambda c: (c[2], c[0])):
        criticas = criticas_por_chave.get(chave, [])
        com_trecho_critico = {o.respondente for o in criticas}
        criticos = set(negativos.get(chave, set()))
        mistos_aqui = mistos.get(chave, set()) - criticos
        criticos |= mistos_aqui & com_trecho_critico
        mistas_sem_trecho.append(len(mistos_aqui - com_trecho_critico))
        if not criticos:
            continue
        tipo, origem, ordem = chave
        if tipo == "capitulo":
            mais_citado = titulos[chave].most_common(1)[0][0] if titulos.get(chave) else ""
            titulo = mais_citado if mais_citado and len(titulos[chave]) == 1 else doc["tema"]
        elif tipo.startswith("grupo:"):
            titulo = tipo[len("grupo:"):]
        else:
            titulo = next((o.detalhe for o in criticas if o.detalhe), "") or (
                titulos[chave].most_common(1)[0][0] if titulos.get(chave) else ""
            ) or doc["tema"]
        contagem_unidades: Counter = Counter()
        for respondente in criticos:
            for unidade in unidades.get(chave, {}).get(respondente, set()):
                contagem_unidades[unidade] += 1
        reclamacoes.append(_Reclamacao(
            _inicial_maiuscula(titulo), capitulo, origem, ordem, criticos,
            [o for o in criticas if o.respondente in criticos], contagem_unidades,
            tipo[len("grupo:"):] if tipo.startswith("grupo:") else "",
        ))
    return reclamacoes


def _montar_reclamacoes(
    capitulos: Sequence[_Capitulo], agregacao: rel.Agregacao, trechos: _Trechos
) -> dict:
    total = agregacao.n_respondentes
    mistas_sem_trecho: List[int] = []
    todas = [r for c in capitulos for r in _reclamacoes_do_capitulo(c, mistas_sem_trecho)]

    def etiqueta(reclamacao: _Reclamacao) -> Optional[str]:
        voz = rel.ler_voz(((o.respondente, o.leitura) for o in reclamacao.ocorrencias_criticas), rel.NEGATIVO)
        if not voz.avaliavel:
            return None
        sinal = rel.sinal_emocional(voz, rel.NEGATIVO)
        return None if sinal in (rel.SEM_DESTAQUE, rel.SEM_VOZ) else sinal

    etiquetas = {id(r): etiqueta(r) for r in todas}

    def ordem(reclamacao: _Reclamacao):
        faixa = rel.faixa(len(reclamacao.criticos), total)
        return (
            _ORDEM_DA_FAIXA.get(faixa, 3),
            -len(reclamacao.criticos),
            _ORDEM_DA_INTENSIDADE.get(etiquetas[id(reclamacao)], 2),
            reclamacao.capitulo.documento["numero"],
            reclamacao.ordem_no_capitulo,
            chave_rotulo(reclamacao.titulo),
        )

    itens: List[dict] = []
    isoladas: List[dict] = []
    com_unidade = agregacao.por_unidade
    for reclamacao in sorted(todas, key=ordem):
        cid = reclamacao.capitulo.documento["id"]
        sid = reclamacao.capitulo.subcapitulo_do_grupo.get(reclamacao.grupo, (None,))[0]
        informativas = [o for o in reclamacao.ocorrencias_criticas if fala_informativa(o.trecho.fala)]
        escolhidas = _escolher(informativas or reclamacao.ocorrencias_criticas, MAX_FALAS_POR_RECLAMACAO)
        falas = [trechos.id_de(o, cid, sid) for o in escolhidas]
        unidades = _unidades_ordenadas(reclamacao.unidades)
        faixa = rel.faixa(len(reclamacao.criticos), total)
        if faixa == rel.MENCAO_ISOLADA:
            if not falas:
                continue
            isoladas.append({
                "tema": reclamacao.capitulo.documento["tema"],
                "assunto": reclamacao.titulo,
                # "; " entre unidades: o rótulo de uma unidade já pode ter " · ".
                "unidade": "; ".join(unidades) if com_unidade and unidades else None,
                "fala": falas[0],
                "origem": reclamacao.origem,
            })
            continue
        itens.append({
            "posicao": len(itens) + 1,
            "titulo": reclamacao.titulo,
            "tema": reclamacao.capitulo.documento["tema"],
            "origem": reclamacao.origem,
            "respondentes": len(reclamacao.criticos),
            "total": total,
            "faixa": faixa,
            "critica": "",
            "falas": falas,
            "etiqueta_voz": etiquetas[id(reclamacao)],
            "unidades": unidades if com_unidade else [],
        })
    return {
        "abertura": "",
        "itens": itens,
        "isoladas": isoladas,
        "mistas_sem_trecho_critico": sum(mistas_sem_trecho),
    }


# ---------------------------------------------------------------------------
# Demais partes
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Matriz de Destaques: o que a voz acrescenta ao texto, por tema
# ---------------------------------------------------------------------------
#
# Cada linha é um áudio num tema: os trechos dele naquele capítulo, com a nota
# do texto e a voz (valência e ativação diante das réguas do projeto, as
# mesmas da voz por tema). O texto diz se é elogio ou crítica; a voz, como foi
# dito. São quatro grupos, um por quadrante:
#
#                 voz mais positiva / mais carregada    voz mais negativa / sem energia
#   elogio        Elogios ditos com entusiasmo          Elogios ditos sem entusiasmo
#   crítica       Críticas ditas com força              Críticas ditas com resignação
#
# Na versão anterior a Matriz era por áudio, com o índice combinado (metade
# texto, metade voz) em terços do projeto: um elogio de texto +1,00 com voz
# neutra entrava entre "os mais positivos", a crítica com a voz mais negativa
# da unidade não entrava em grupo nenhum e a linha listava quatro temas sem
# dizer qual levou a emoção (validação com a Smart Fit, dez/2026).

ENCANTAMENTO = "encantamento"
FORCA = "forca"
RESIGNACAO = "resignacao"
SEM_ENTUSIASMO = "sem_entusiasmo"
CHAVES_DA_MATRIZ = (ENCANTAMENTO, FORCA, RESIGNACAO, SEM_ENTUSIASMO)

GRUPOS_DA_MATRIZ = {
    ENCANTAMENTO: (
        "Elogios ditos com entusiasmo",
        "Elogios em que o tom de voz foi mais positivo que o habitual do projeto: o que encanta, dito com emoção.",
    ),
    FORCA: (
        "Críticas ditas com força",
        "Críticas ditas com a voz mais carregada que o habitual do projeto, com tom mais negativo ou mais "
        "energia: risco de detração ativa.",
    ),
    RESIGNACAO: (
        "Críticas ditas com resignação",
        "Críticas ditas com menos energia na voz que o habitual do projeto: risco de abandono silencioso.",
    ),
    SEM_ENTUSIASMO: (
        "Elogios ditos sem entusiasmo",
        "Elogios no texto com o tom de voz mais negativo que o habitual do projeto: elogio protocolar, "
        "a investigar como insatisfação não dita.",
    ),
}

# Como a fala foi dita, na etiqueta ao lado de cada fala dos capítulos.
ETIQUETAS_DE_VOZ = {
    ENCANTAMENTO: "dito com entusiasmo",
    FORCA: "dito com força",
    RESIGNACAO: "dito com resignação",
    SEM_ENTUSIASMO: "dito sem entusiasmo",
}

# Trecho com menos voz que isto (segundos de VAD com valência) não entra:
# a leitura de meio segundo de fala é ruído.
MIN_SEGUNDOS_DE_VOZ = 1.0
MAX_LINHAS_DA_MATRIZ = 15
_MAX_FRASE_DA_MATRIZ = 180


def quadrante(
    texto: Optional[float], voz: Optional[float], ativacao: Optional[float], limiar: float = rel.LIMIAR_VALENCIA
) -> Optional[str]:
    """O grupo da Matriz de uma leitura (texto, voz, ativação), ou None quando a voz não acrescenta nada.

    Os limiares são os da voz por tema: texto a partir de ±0,2, valência a
    partir de ±0,15 (já ÷ 2; ±0,30 com o divisor 1 das tags abertas, que
    `limiar` traz) e ativação a partir de ±0,3. Na crítica, pouca
    energia pesa mais que o tom: crítica sem energia é resignação, mesmo com
    o tom negativo.
    """
    if texto is None or voz is None:
        return None
    if texto >= rel.LIMIAR_TEXTO:
        if voz >= limiar:
            return ENCANTAMENTO
        if voz <= -limiar:
            return SEM_ENTUSIASMO
        return None
    if texto <= -rel.LIMIAR_TEXTO:
        if ativacao is not None and ativacao <= -rel.LIMIAR_ATIVACAO:
            return RESIGNACAO
        if voz <= -limiar or (ativacao is not None and ativacao >= rel.LIMIAR_ATIVACAO):
            return FORCA
    return None


def _texto_do_trecho(trecho: rel.Trecho) -> Optional[float]:
    """A nota do texto; sem ela (áudio antigo), o sinal da polaridade da menção."""
    if trecho.nota_texto is not None:
        return trecho.nota_texto
    return {"positiva": 1.0, "negativa": -1.0}.get(trecho.polaridade)


def _com_voz(leitura: rel.LeituraTrecho) -> bool:
    return leitura.voz is not None and leitura.peso >= MIN_SEGUNDOS_DE_VOZ


def quadrante_do_trecho(trecho: rel.Trecho, leitura: rel.LeituraTrecho) -> Optional[str]:
    """O grupo da Matriz de uma fala sozinha: é a etiqueta de voz dela no capítulo."""
    if not _com_voz(leitura):
        return None
    return quadrante(_texto_do_trecho(trecho), leitura.voz, leitura.ativacao, leitura.limiar)


def _intensidade(chave: str, voz: float, ativacao: Optional[float], limiar: float = rel.LIMIAR_VALENCIA) -> float:
    """O quanto a linha passa do limiar do seu grupo, para ordenar do mais forte ao mais fraco."""
    if chave == ENCANTAMENTO:
        return voz / limiar
    if chave == SEM_ENTUSIASMO:
        return -voz / limiar
    if chave == RESIGNACAO:
        return -(ativacao or 0.0) / rel.LIMIAR_ATIVACAO
    return max(-voz / limiar, (ativacao or 0.0) / rel.LIMIAR_ATIVACAO)


def _tema_da_linha(capitulo: "_Capitulo", ocorrencia: _Ocorrencia) -> str:
    if capitulo.fonte.tipo == "outros":
        detalhe = _inicial_maiuscula(ocorrencia.detalhe) if ocorrencia.detalhe else ""
        return "{} (fora da taxonomia)".format(detalhe) if detalhe else TITULO_OUTROS
    return capitulo.documento["tema"]


def _linhas_da_matriz(capitulos: Sequence["_Capitulo"], trechos: _Trechos) -> Dict[str, List[dict]]:
    """As linhas de cada grupo: a fala de um respondente num tema, lida sozinha.

    O grupo de cada fala é o mesmo da etiqueta dela nos capítulos
    (quadrante_do_trecho): a Matriz e o capítulo contam a mesma história. Na
    primeira geração com a Smart Fit, a Matriz fazia a média dos trechos do
    áudio no tema, e o Áudio 052 saía como "resignação" em Lotação enquanto a
    fala dele no capítulo levava "dito com força", e o Resumo dizia que não
    houve crítica dita com força.

    Por áudio, tema e grupo entra a fala mais forte. A mesma fala classificada
    em dois temas vira uma linha só, com os dois temas. O mesmo respondente
    pode aparecer em dois grupos quando disse uma parte com força e outra com
    resignação: são falas diferentes.
    """
    # (grupo, áudio, chave da fala) -> (intensidade, ocorrência, capítulos e temas)
    linhas: Dict[Tuple[str, int, Tuple[int, int]], dict] = {}
    melhor_por_tema: Dict[Tuple[str, int, str], Tuple[float, _Ocorrencia]] = {}
    capitulo_por_id = {c.documento["id"]: c for c in capitulos}
    ordem = {c.documento["id"]: i for i, c in enumerate(capitulos)}
    for capitulo in capitulos:
        for ocorrencia in capitulo.ocorrencias:
            chave = quadrante_do_trecho(ocorrencia.trecho, ocorrencia.leitura)
            if chave is None:
                continue
            forca = _intensidade(chave, ocorrencia.leitura.voz, ocorrencia.leitura.ativacao, ocorrencia.leitura.limiar)
            tema = (chave, ocorrencia.trecho.audio_id, capitulo.documento["id"] + "|" + _tema_da_linha(capitulo, ocorrencia))
            atual = melhor_por_tema.get(tema)
            if atual is None or (forca, -ocorrencia.trecho.linha) > (atual[0], -atual[1].trecho.linha):
                melhor_por_tema[tema] = (forca, ocorrencia)
    for (chave, audio_id, tema), (forca, ocorrencia) in melhor_por_tema.items():
        cid, rotulo = tema.split("|", 1)
        linha = linhas.setdefault((chave, audio_id, ocorrencia.chave), {
            "forca": forca, "ocorrencia": ocorrencia, "capitulo": cid, "temas": [],
        })
        if rotulo not in linha["temas"]:
            linha["temas"].append(rotulo)
        # O link vai para o primeiro capítulo, na ordem do relatório.
        if ordem[cid] < ordem[linha["capitulo"]]:
            linha["capitulo"] = cid
    grupos: Dict[str, List[Tuple[float, dict]]] = {chave: [] for chave in CHAVES_DA_MATRIZ}
    for (chave, _, _), linha in linhas.items():
        ocorrencia = linha["ocorrencia"]
        capitulo = capitulo_por_id[linha["capitulo"]]
        sid = capitulo.subcapitulo_do_grupo.get(ocorrencia.grupo, (None,))[0]
        identificador = trechos.id_de(ocorrencia, capitulo.documento["id"], sid)
        frase = trechos.documento[identificador]["texto"]
        if len(frase) > _MAX_FRASE_DA_MATRIZ:
            frase = frase[:_MAX_FRASE_DA_MATRIZ].rsplit(" ", 1)[0] + "…"
        leitura = ocorrencia.leitura
        grupos[chave].append((linha["forca"], {
            "_respondente": ocorrencia.respondente,
            "alias": ocorrencia.trecho.alias,
            "unidade": ocorrencia.unidade or None,
            "temas": "; ".join(linha["temas"]),
            "capitulo": capitulo.documento["id"],
            "frase": frase,
            "fala": identificador,
            "texto": round(_texto_do_trecho(ocorrencia.trecho), 2),
            "voz": round(leitura.voz, 2),
            "ativacao": round(leitura.ativacao, 2) if leitura.ativacao is not None else None,
            "_ordem": ordem[capitulo.documento["id"]],
        }))
    resultado: Dict[str, List[dict]] = {}
    for chave, lista in grupos.items():
        lista.sort(key=lambda item: (-item[0], item[1]["alias"], item[1]["_ordem"]))
        resultado[chave] = [{k: v for k, v in linha.items() if k != "_ordem"} for _, linha in lista]
    return resultado


def _sem_internos(linha: dict) -> dict:
    return {k: v for k, v in linha.items() if not k.startswith("_")}


def _matriz(agregacao: rel.Agregacao, capitulos: Sequence["_Capitulo"], trechos: _Trechos) -> dict:
    """A Matriz de Destaques do corpo: quatro grupos, por áudio e tema.

    Só com a régua de voz do projeto (10 ou mais áudios com voz e texto, a
    mesma condição de antes). Sem dado de ativação no projeto, o grupo da
    resignação some, e a força fica só no tom.
    """
    if not agregacao.matriz.avaliavel or agregacao.reguas.valencia is None:
        return {"avaliavel": False, "grupos": []}
    linhas = _linhas_da_matriz(capitulos, trechos)
    com_unidade = agregacao.por_unidade
    grupos = []
    for chave in CHAVES_DA_MATRIZ:
        if chave == RESIGNACAO and agregacao.reguas.ativacao is None:
            continue
        titulo, descricao = GRUPOS_DA_MATRIZ[chave]
        todas = linhas[chave]
        # O quadro conta respondentes: a mesma pessoa com falas em dois temas é uma
        # pessoa só (na Bela Vista II, "3 elogios" eram 2 respondentes).
        respondentes = len({linha["_respondente"] for linha in todas})
        mostradas = [_sem_internos(linha) for linha in todas[:MAX_LINHAS_DA_MATRIZ]]
        for linha in mostradas:
            if not com_unidade:
                linha["unidade"] = None
        grupos.append({
            "chave": chave,
            "titulo": titulo,
            "descricao": descricao,
            "linhas": mostradas,
            "total": len(todas),
            "respondentes": respondentes,
            "fora_da_tabela": len(todas) - len(mostradas),
            "voz_no_grupo": None,
            "perfil": "",
        })
    return {"avaliavel": True, "por_tema": True, "grupos": grupos}


def matriz_numeros_markdown(documento: dict, regua: Optional[sinais.ReferenciaVoz] = None) -> str:
    """A Matriz com os números de cada linha, para o Anexo técnico."""
    matriz = documento.get("matriz") or {}
    if not matriz.get("avaliavel"):
        return "Matriz não avaliável: o projeto não tem a régua de voz (menos de {} áudios com voz e texto).".format(
            rel.MIN_AUDIOS_MATRIZ
        )
    partes = [
        "Cada linha é a fala de um respondente num tema, lida sozinha, como a etiqueta dela no capítulo; a "
        "mesma fala em dois temas é uma linha só. Texto: "
        "elogio a partir de +0,2, crítica até -0,2. Voz: o z da valência em relação ao projeto, ÷ {} e limitado "
        "a ±1; mais positiva a partir de +{limiar}, mais negativa até -{limiar}. Ativação: o z da ativação; mais "
        "energia a partir de +0,3, menos até -0,3. Trechos com menos de {:.0f} s de voz ficam fora.".format(
            "{:g}".format(regua.z_extremo if regua else sinais.Z_EXTREMO_VOZ).replace(".", ","),
            MIN_SEGUNDOS_DE_VOZ,
            limiar="{:.2f}".format(rel.limiar_valencia(regua)).replace(".", ","),
        )
    ]
    for grupo in matriz.get("grupos", []):
        partes.append("**{}** — {} ({} em {} no recorte)".format(
            grupo["titulo"], grupo["descricao"],
            rel._plural(grupo.get("respondentes", 0), "respondente", "respondentes"),
            rel._plural(grupo.get("total", len(grupo["linhas"])), "fala", "falas"),
        ))
        if grupo["linhas"]:
            partes.append(rel._tabela(
                ["Áudio", "Unidade", "Tema", "Texto", "Voz", "Ativação"],
                (
                    [l["alias"], l.get("unidade") or "—", l["temas"], rel._decimal(l["texto"]),
                     rel._decimal(l["voz"]), rel._decimal(l["ativacao"]) if l.get("ativacao") is not None else "—"]
                    for l in grupo["linhas"]
                ),
            ))
    return "\n\n".join(partes)


def limitacao_da_matriz(documento: dict) -> str:
    matriz = documento.get("matriz") or {}
    if not matriz.get("avaliavel"):
        return "Matriz não avaliável: menos de {} áudios com voz e texto no projeto.".format(rel.MIN_AUDIOS_MATRIZ)
    return (
        "Matriz: por fala, com as réguas de voz do projeto inteiro; a tabela mostra até {} linhas por "
        "grupo. É leitura de casos para ouvir, e não estatística: cada linha é um respondente.".format(
            MAX_LINHAS_DA_MATRIZ
        )
    )


def notas_metodologicas(agregacao: rel.Agregacao) -> List[str]:
    respondente = (
        "Respondente é a unidade de contagem: áudios do mesmo número de WhatsApp contam como uma pessoa, que "
        "trata do tema se qualquer áudio dela tratar. Por isso as contagens dos temas não se somam."
        if agregacao.tipo_projeto == rel.PESQUISA_OPINIAO
        else "Respondente é a unidade de contagem: cada áudio é um respondente. Um respondente pode tratar de "
        "vários temas, por isso as contagens dos temas não se somam."
    )
    return [
        respondente,
        "Faixas: 1 a 2 respondentes, menção isolada; 3 a 4, sinal; 5 ou mais e pelo menos 10% do total, "
        "padrão. A comparação com a análise anterior só aparece com 5 ou mais respondentes novos e, com "
        "menos de 20, vale como variação observada, e não como tendência.",
        "Os subcapítulos reúnem os subtemas que a IA identificou dentro de cada tema; o respondente conta uma "
        "vez no subcapítulo, mesmo que tenha citado mais de um subtema dele.",
        "Termômetro de Experiência: junta o que foi dito e o tom de voz, com o mesmo peso. Cada respondente "
        "entra com a média das suas falas; a partir de +0,2 conta como Saúde, até -0,2 como Oportunidade de "
        "melhoria, e entre os dois como Neutro. Quem não tem leitura de voz entra pelo texto. A mesma régua "
        "vale nos temas, lida só nas falas do tema. Não se compara com o Termômetro das análises anteriores a "
        "dez/2026, que media só o texto.",
        "Nas falas críticas, nomes de pessoas e dados pessoais e financeiros foram trocados por marcas como "
        "[funcionário] e [valor].",
        "As tabelas de voz, o índice combinado, as divergências entre voz e texto e as médias por áudio "
        "estão no Anexo técnico do projeto.",
    ]


def _alertas(agregacao: rel.Agregacao, preservar: Sequence[str]) -> List[dict]:
    return [
        {
            "alias": alerta.alias,
            "tema": alerta.tema,
            "unidade": alerta.unidade or None,
            "chegada": alerta.chegada or None,
            "tempo": rel._tempo(alerta.inicio_s) if alerta.inicio_s is not None else None,
            "evidencia": mascara.mascarar_fala(alerta.evidencia, preservar) or "—",
        }
        for alerta in agregacao.alertas
    ]


# ---------------------------------------------------------------------------
# O documento
# ---------------------------------------------------------------------------

def montar_relatorio(
    agregacao: rel.Agregacao,
    taxonomia: Taxonomia,
    consolidacao: Consolidacao,
    cabecalho: Cabecalho,
) -> dict:
    """O relatório por tema em JSON, com os campos da IA vazios.

    Só para taxonomia com tag aberta: a sem tags segue no relatório v2
    (§2, item 25), e aqui levanta ValueError.
    """
    if not taxonomia.tem_tags_abertas:
        raise ValueError("O relatório por capítulos exige taxonomia com tag aberta; a sem tags segue na v2.")
    trechos = _Trechos(cabecalho.preservar)
    capitulos = [
        _capitulo(numero, fonte, agregacao, consolidacao, trechos)
        for numero, fonte in enumerate(_fontes(agregacao, taxonomia), 1)
    ]
    reclamacoes = _montar_reclamacoes(capitulos, agregacao, trechos)
    matriz = _matriz(agregacao, capitulos, trechos)
    termometro = agregacao.termometro
    alertas = taxonomia.alertas
    documento = {
        "versao": esquema.VERSAO,
        "cabecalho": {
            "projeto": cabecalho.projeto,
            "recorte": cabecalho.recorte,
            "periodo": list(cabecalho.periodo),
            "respondentes": agregacao.n_respondentes,
            "audios": len(agregacao.recorte),
            "unidades": len(agregacao.unidades),
            "exploratoria": agregacao.exploratoria,
            "gerado_em": cabecalho.gerado_em,
            "modelo": cabecalho.modelo,
            "contexto": cabecalho.contexto,
        },
        "alertas": _alertas(agregacao, cabecalho.preservar),
        "resumo": "",
        "termometro": {
            "nota": termometro.nota,
            "media": round(termometro.media, 2) if termometro.media is not None else None,
            "positivos": termometro.positivos,
            "neutros": termometro.neutros,
            "negativos": termometro.negativos,
            "avaliaveis": termometro.respondentes,
            "base": termometro.base,
            "so_texto": termometro.so_texto,
            "leitura": "",
        },
        "como_ler": [
            {"observamos": observamos, "significa": significa}
            for observamos, significa in rel.como_ler_itens(
                agregacao, cabecalho.taxonomia_status, cabecalho.taxonomia_da_ia, por_capitulos=True
            )[:3]
        ],
        "visao_geral": [
            {
                "capitulo": c.documento["id"],
                "tema": c.documento["tema"],
                "respondentes": c.documento["respondentes"],
                "total": c.documento["total"],
                "polaridades": c.documento["polaridades"],
            }
            for c in capitulos
        ],
        "sem_mencao": [rotulo for rotulo in agregacao.sem_mencao if rotulo not in alertas],
        "assuntos": assuntos_por_audio(capitulos, agregacao.contados),
        "capitulos": [c.documento for c in capitulos],
        "trechos": trechos.documento,
        "transversais": [],
        "matriz": matriz,
        "reclamacoes": reclamacoes,
        "notas": notas_metodologicas(agregacao),
        "anexo": {"arquivo": cabecalho.arquivo_do_anexo},
        "problemas": list(consolidacao.problemas),
    }
    return documento


def erros(documento: dict) -> List[str]:
    """Tudo o que o documento tem de fora do contrato: esquema e referências."""
    return esquema.erros_do_esquema(documento) + esquema.erros_de_referencia(documento)


# ---------------------------------------------------------------------------
# Markdown (base de conhecimento e .md)
# ---------------------------------------------------------------------------

def _polaridades_texto(polaridades: Dict[str, int]) -> str:
    return rel.texto_polaridades(polaridades) or "—"


def _fala_md(trechos: Dict[str, dict], identificador: str) -> str:
    trecho = trechos.get(identificador)
    if not trecho:
        return ""
    referencia = trecho["alias"] + (", " + trecho["tempo"] if trecho.get("tempo") else "")
    return "> “{}” ({})".format(trecho["texto"], referencia)


def _falas_md(trechos: Dict[str, dict], ids: Iterable[str]) -> List[str]:
    return [linha for linha in (_fala_md(trechos, i) for i in ids or []) if linha]


def markdown_do_relatorio(documento: dict) -> str:
    """O relatório em markdown, na ordem da §3.1, com os números e as falas do JSON.

    Campo de texto da IA vazio não entra: o markdown da Fase 1 é o esqueleto
    que o código calcula.
    """
    cab = documento["cabecalho"]
    trechos = documento.get("trechos", {})
    partes: List[str] = ["# {}".format(cab["projeto"])]
    linha = [cab["recorte"], "{} respondentes".format(cab["respondentes"])]
    if cab.get("periodo"):
        linha.insert(1, " a ".join(cab["periodo"]))
    linha.append("gerado em {}".format(cab["gerado_em"]))
    partes.append(" · ".join(linha))
    if cab.get("exploratoria"):
        partes.append(
            "**Leitura exploratória:** {} respondentes, abaixo de {}. Os números descrevem esta amostra e não "
            "se estendem ao público.".format(cab["respondentes"], rel.MIN_RESPONDENTES)
        )

    if documento.get("alertas"):
        partes.append("## Alertas críticos")
        partes.append(rel._tabela(
            ["Áudio", "Tema", "Unidade", "Chegada", "Trecho", "O que foi relatado"],
            ([a["alias"], a["tema"], a.get("unidade") or "—", a.get("chegada") or "—", a.get("tempo") or "—",
              a["evidencia"]] for a in documento["alertas"]),
        ))

    partes.append("## Resumo Executivo")
    if documento.get("resumo"):
        partes.append(documento["resumo"])
    termometro = documento["termometro"]
    if termometro.get("nota") is not None and termometro.get("base") == rel.BASE_TEXTO_E_VOZ:
        avaliaveis = termometro.get("avaliaveis", 0)
        partes.append("**Termômetro de Experiência** (texto e voz): {} (de -5 a +5) · {}.".format(
            "{:+d}".format(termometro["nota"]) if termometro["nota"] else "0",
            texto_das_fatias(
                {SAUDE: termometro.get("positivos", 0), NEUTRO: termometro.get("neutros", 0),
                 OPORTUNIDADE: termometro.get("negativos", 0)}, avaliaveis,
            ),
        ))
    elif termometro.get("nota") is not None:
        partes.append("**Termômetro de Experiência:** {} (de -5 a +5) · {} positivos, {} neutros e {} negativos.".format(
            "{:+d}".format(termometro["nota"]) if termometro["nota"] else "0",
            termometro.get("positivos", 0), termometro.get("neutros", 0), termometro.get("negativos", 0),
        ))
    if termometro.get("leitura"):
        partes.append(termometro["leitura"])
    if documento.get("como_ler"):
        partes.append("**Como ler esta análise**")
        partes.append("\n".join(
            "- **O que observamos:** {} **O que isso significa:** {}".format(i["observamos"], i["significa"])
            for i in documento["como_ler"]
        ))

    partes.append("## Visão geral dos temas")
    if documento.get("assuntos"):
        partes.append(texto_dos_assuntos(documento["assuntos"], cab["respondentes"]))
    partes.append(rel._tabela(
        ["Capítulo", "Tema", "Respondentes", "Polaridades"],
        (
            [str(c["numero"]), c["tema"], "{}/{}".format(c["respondentes"], c["total"]),
             _polaridades_texto(c["polaridades"])]
            for c in documento["capitulos"]
        ),
    ))
    if documento.get("sem_mencao"):
        partes.append(
            "Sem menção nesta amostra: {}. Numa coleta aberta, a ausência de menções não indica que o tema "
            "seja irrelevante.".format(", ".join(documento["sem_mencao"]))
        )
    partes.extend(_matriz_md(documento))

    for cap in documento["capitulos"]:
        partes.append("## {}. {}".format(cap["numero"], cap["tema"]))
        ficha = ["{}/{} ({}%)".format(cap["respondentes"], cap["total"], rel._percentual(cap["respondentes"], cap["total"]))]
        if cap.get("faixa"):
            ficha.append(cap["faixa"])
        ficha.append(_polaridades_texto(cap["polaridades"]))
        if cap.get("selo"):
            ficha.append(cap["selo"])
        partes.append(" · ".join(ficha))
        if cap.get("fatias"):
            partes.append("Texto e voz: " + texto_das_fatias(cap["fatias"], cap["respondentes"]) + ".")
        if cap["voz"].get("frase"):
            partes.append("Voz: " + cap["voz"]["frase"] + ".")
        elif not cap["voz"].get("avaliavel"):
            partes.append("Voz: não avaliável ({} com voz).".format(cap["voz"].get("respondentes_com_voz", 0)))
        if cap.get("delta"):
            d = cap["delta"]
            partes.append("Anteriores → novos: {}/{} → {}/{}{}.".format(
                d["anteriores"], d["total_anteriores"], d["novos"], d["total_novos"],
                "" if d["tendencia"] else " (variação observada, não tendência)",
            ))
        if cap.get("texto"):
            partes.append(cap["texto"])
        partes.extend(_falas_md(trechos, cap.get("falas")))
        for sub in cap.get("subcapitulos", []):
            partes.append("### {} {}".format(sub["numero"], sub["nome"]))
            partes.append("{} · {}".format(
                rel._plural(sub["respondentes"], "respondente", "respondentes"), _polaridades_texto(sub["polaridades"])
            ))
            if sub.get("o_que_foi_dito"):
                partes.append(sub["o_que_foi_dito"])
            partes.extend(_falas_md(trechos, sub.get("falas")))
            critica = sub.get("critica") or {}
            if critica.get("resumo"):
                partes.append("**Crítica:** " + critica["resumo"])
            extras = [i for i in critica.get("falas", []) if i not in (sub.get("falas") or [])]
            partes.extend(_falas_md(trechos, extras))
        if cap.get("demais"):
            partes.append(cap["demais"])
        partes.extend(_falas_md(trechos, cap.get("demais_falas")))
        if cap.get("hipotese"):
            h = cap["hipotese"]
            partes.append("**Hipótese:** {} *Como validar:* {}".format(h["texto"], h["como_validar"]))
        if cap.get("recomendacao"):
            r = cap["recomendacao"]
            partes.append("**Recomendação** [{} · {} · {}]: {} *Como medir:* {} *Responde a:* {}".format(
                r["tipo"], r["driver"], r["area"], r["texto"], r["como_medir"],
                ", ".join(_numero_do_sub(documento, s) for s in r["responde_a"]),
            ))
        if cap.get("acompanhar"):
            a = cap["acompanhar"]
            partes.append("**O que acompanhar:** {} *Como investigar:* {}".format(a["texto"], a["como_investigar"]))

    if documento.get("transversais"):
        partes.append("## Leituras transversais")
        partes.append("\n".join(
            "- {} *Como validar:* {}".format(t["texto"], t["como_validar"]) for t in documento["transversais"]
        ))

    reclamacoes = documento.get("reclamacoes") or {}
    if reclamacoes.get("itens") or reclamacoes.get("isoladas"):
        partes.append("## " + TITULO_OPORTUNIDADES)
        if reclamacoes.get("abertura"):
            partes.append(reclamacoes["abertura"])
        for item in reclamacoes.get("itens", []):
            cabeca = "### {}. {}".format(item["posicao"], item["titulo"])
            partes.append(cabeca)
            ficha = [item["tema"], "{}/{} respondentes com crítica".format(item["respondentes"], item["total"]),
                     item["faixa"], "origem: " + item["origem"]]
            if item.get("etiqueta_voz"):
                ficha.append(item["etiqueta_voz"])
            if item.get("unidades"):
                ficha.append("unidades: " + ", ".join(item["unidades"]))
            partes.append(" · ".join(ficha))
            if item.get("critica"):
                partes.append(item["critica"])
            partes.extend(_falas_md(trechos, item.get("falas")))
        if reclamacoes.get("isoladas"):
            partes.append("**Menções isoladas**")
            partes.append(rel._tabela(
                ["Tema", "Assunto", "Unidade", "Fala", "Origem"],
                (
                    [i["tema"], i["assunto"], i.get("unidade") or "—",
                     "“{}” ({})".format(trechos[i["fala"]]["texto"], trechos[i["fala"]]["alias"]) if i["fala"] in trechos else "—",
                     i["origem"]]
                    for i in reclamacoes["isoladas"]
                ),
            ))

    if documento.get("notas"):
        partes.append("## Notas metodológicas")
        partes.append("\n".join("- " + nota for nota in documento["notas"]))
    return "\n\n".join(p for p in partes if p) + "\n"


def texto_dos_assuntos(assuntos: dict, respondentes: int) -> str:
    """A linha de abertura da visão geral: áudios, assuntos e quantos assuntos por áudio."""
    audios = assuntos.get("audios", 0)
    if not audios:
        return ""
    texto = "{} ({}) trouxeram {} nesta análise; cada áudio tratou, em média, de {} (até {}).".format(
        rel._plural(respondentes, "respondente", "respondentes"),
        rel._plural(audios, "áudio contado", "áudios contados"),
        rel._plural(assuntos.get("assuntos", 0), "assunto", "assuntos"),
        rel._plural_decimal(assuntos.get("media_por_audio", 0.0), "assunto", "assuntos"),
        assuntos.get("maximo", 0),
    )
    partes = []
    for chave, rotulo in (("um", "1 assunto"), ("dois", "2 assuntos"), ("tres_ou_mais", "3 ou mais")):
        if assuntos.get(chave):
            partes.append("{}: {}".format(rotulo, rel._plural(assuntos[chave], "áudio", "áudios")))
    if assuntos.get("nenhum"):
        partes.append("sem assunto da taxonomia: {}".format(rel._plural(assuntos["nenhum"], "áudio", "áudios")))
    if partes:
        texto += " " + " · ".join(partes) + "."
    return texto


ROTULOS_DAS_FATIAS = {SAUDE: "Saúde", NEUTRO: "Neutro", OPORTUNIDADE: "Oportunidade de melhoria"}


def texto_das_fatias(fatias: Dict[str, int], total: int) -> str:
    """"Saúde 7 de 10 (70%) · Neutro 2 de 10 (20%) · Oportunidade de melhoria 1 de 10 (10%)"."""
    return " · ".join(
        "{} {} de {} ({}%)".format(ROTULOS_DAS_FATIAS[nome], fatias.get(nome, 0), total,
                                   rel._percentual(fatias.get(nome, 0), total))
        for nome in FATIAS
    )


def _matriz_md(documento: dict) -> List[str]:
    """A Matriz de Destaques em markdown, logo depois da visão geral."""
    matriz = documento.get("matriz") or {}
    if not matriz.get("avaliavel"):
        return []
    por_tema = bool(matriz.get("por_tema"))
    partes = ["## Matriz de Destaques"]
    if por_tema:
        partes.append(
            "O que a voz acrescenta ao que foi dito: o texto diz se é elogio ou crítica; o tom e a energia da "
            "voz, comparados com o habitual do projeto, dizem como foi dito. Cada linha é a fala de um respondente "
            "num tema."
        )
    for grupo in matriz.get("grupos", []):
        partes.append("**{}** — {}".format(grupo["titulo"], grupo["descricao"]))
        if grupo["linhas"]:
            if por_tema:
                partes.append(rel._tabela(
                    ["Áudio", "Unidade", "Tema", "O que disse"],
                    ([l["alias"], l.get("unidade") or "—", l["temas"], "“{}”".format(l["frase"])] for l in grupo["linhas"]),
                ))
            else:
                partes.append(rel._tabela(
                    ["Áudio", "Unidade", "Temas", "Em uma frase"],
                    ([l["alias"], l.get("unidade") or "—", l["temas"], l["frase"]] for l in grupo["linhas"]),
                ))
        else:
            partes.append("Nenhum respondente do recorte neste grupo.")
        if grupo.get("fora_da_tabela"):
            partes.append("Mais {} no grupo, fora da tabela.".format(
                rel._plural(grupo["fora_da_tabela"], "linha", "linhas") if por_tema
                else rel._plural(grupo["fora_da_tabela"], "áudio", "áudios")
            ))
        for chave, rotulo in (("voz_no_grupo", ""), ("perfil", "*Perfil:* "), ("acao", "*Ação:* ")):
            if grupo.get(chave):
                partes.append(rotulo + grupo[chave])
    return partes


def _numero_do_sub(documento: dict, sid: str) -> str:
    for cap in documento["capitulos"]:
        for sub in cap.get("subcapitulos", []):
            if sub["id"] == sid:
                return sub["numero"]
    return sid
