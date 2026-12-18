"""
O relatório por tema em HTML (docs/SPEC_RELATORIO_POR_TEMA.md, §8).

Recebe o documento JSON (utils/relatorio_esquema.py) e devolve HTML. O mesmo
corpo serve à página do app (`corpo_html`) e ao PDF (`documento_html`, que
põe a capa e o índice na frente e leva o CSS de impressão).

Nada aqui chama IA nem lê banco, e nenhuma fala é escrita aqui: o texto, o
alias, o tempo e a máscara de cada fala já vêm prontos em `trechos`.
"""

import math
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup, escape

from utils import relatorio_graficos as graficos
from utils import relatorio_markdown as markdown

RAIZ = Path(__file__).resolve().parent.parent
PASTA_TEMPLATES = RAIZ / "templates" / "relatorio"
PASTA_STATIC = RAIZ / "static"

# Era "Reclamações e feedbacks negativos" até dez/2026: o nome casa com a fatia do Termômetro.
TITULO_RECLAMACOES = "Oportunidades de melhoria"
_LARGURA_MAXIMA_DA_BARRA = 150.0
_LARGURA_MINIMA_DA_BARRA = 14.0
_CABECALHO_MAXIMO = 70


# ---------------------------------------------------------------------------
# Filtros
# ---------------------------------------------------------------------------

def _pct(parte: int, total: int) -> int:
    return int(math.floor(100 * parte / total + 0.5)) if total else 0


def _nota(valor: Optional[float]) -> str:
    """+0,70 e −0,80, com vírgula decimal e o sinal de menos de verdade."""
    if valor is None:
        return ""
    texto = "{:.2f}".format(abs(valor)).replace(".", ",")
    if round(valor, 2) == 0:
        return texto
    return ("+" if valor > 0 else "−") + texto


# Como a fala foi dita (prosodia_capitulos.ETIQUETAS_DE_VOZ): aqui de novo para o desenho não depender da montagem.
_ETIQUETAS_DE_VOZ = {
    "encantamento": "dito com entusiasmo",
    "forca": "dito com força",
    "resignacao": "dito com resignação",
    "sem_entusiasmo": "dito sem entusiasmo",
}


def _etiqueta_voz(chave: Optional[str]) -> str:
    return _ETIQUETAS_DE_VOZ.get(chave or "", "")


def _decimal(valor: Optional[float]) -> str:
    """2,4 e 3: uma casa, com vírgula, sem ",0"."""
    if valor is None:
        return ""
    texto = "{:.1f}".format(valor).replace(".", ",")
    return texto[:-2] if texto.endswith(",0") else texto


def _fatias_do_termometro(termometro: Dict[str, Any]) -> Optional[Dict[str, int]]:
    """As três fatias do Termômetro de texto e voz; None no Termômetro antigo, que media só o texto."""
    if termometro.get("base") != "texto_e_voz" or termometro.get("nota") is None:
        return None
    return {
        "saude": termometro.get("positivos", 0),
        "neutro": termometro.get("neutros", 0),
        "oportunidade": termometro.get("negativos", 0),
    }


def _rotulo_polaridade(polaridade: str) -> str:
    return {"positiva": "elogio", "negativa": "crítica", "mista": "mista", "neutra": "neutra"}.get(polaridade, polaridade)


def _e(itens: List[Markup]) -> Markup:
    if not itens:
        return Markup("")
    if len(itens) == 1:
        return itens[0]
    return Markup(", ").join(itens[:-1]) + Markup(" e ") + itens[-1]


def _referencias(ids: Iterable[str], numeros: Dict[str, str]) -> Markup:
    """"1.1 e 1.2", cada um com o link para o subcapítulo."""
    return _e([Markup('<a href="#{}">{}</a>').format(destino, numeros.get(destino, destino)) for destino in ids])


def _unidades_resumidas(unidades: List[str], mostrar: int = 2) -> str:
    """Duas unidades por nome e "e mais n", para o cartão não virar lista."""
    if len(unidades) <= mostrar:
        return " · ".join(unidades)
    resto = len(unidades) - mostrar
    return "{} e mais {}".format(" · ".join(unidades[:mostrar]), resto)


def _css_string(texto: str) -> Markup:
    """O texto como conteúdo de uma string CSS: o Jinja não pode escapá-lo como HTML, que quebraria as aspas.

    `<` vira `\\3C ` para o texto nunca fechar o `<style>` onde cai.
    """
    seguro = str(texto).replace("\\", "\\\\").replace('"', '\\"').replace("<", "\\3C ").replace("\n", " ")
    return Markup(seguro)


def _grade(voz: Dict[str, Any]) -> Markup:
    return graficos.grade_voz(
        bool(voz.get("avaliavel")), voz.get("direcao", ""), voz.get("nivel", ""), voz.get("respondentes_com_voz", 0)
    )


def _ambiente() -> Environment:
    ambiente = Environment(
        loader=FileSystemLoader(str(PASTA_TEMPLATES)),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    ambiente.filters.update({
        "pct": _pct,
        "nota": _nota,
        "rotulo_polaridade": _rotulo_polaridade,
        "etiqueta_voz": _etiqueta_voz,
        "polaridades_em_palavras": graficos.texto_polaridades,
        "barra_polaridade": graficos.barra_polaridade,
        "barra_fatias": graficos.barra_fatias,
        "texto_fatias": graficos.texto_fatias,
        "distribuicao_dos_assuntos": graficos.distribuicao_dos_assuntos,
        "decimal": _decimal,
        "medidor": graficos.medidor,
        "referencias": _referencias,
        "referencias_de_capitulo": _referencias,
        "unidades_resumidas": _unidades_resumidas,
        "css_string": _css_string,
    })
    ambiente.globals["grade_voz"] = _grade
    return ambiente


_AMBIENTE = _ambiente()


# ---------------------------------------------------------------------------
# Contexto: o que o template precisa e o JSON não traz pronto
# ---------------------------------------------------------------------------

def _secoes(relatorio: Dict[str, Any]) -> Dict[str, Any]:
    """Numeração das seções depois dos capítulos: n+1 e n+2 (spec §3.1).

    "Leituras transversais" só existe se houver alguma; sem nenhuma, a seção
    some e as reclamações passam a n+1. A Matriz de Destaques não é numerada:
    vem logo depois da visão geral dos temas, antes dos capítulos, porque é
    onde a voz mais acrescenta ao texto (validação com a Smart Fit, dez/2026).
    """
    n = len(relatorio["capitulos"])
    tem_transversais = bool(relatorio["transversais"])
    proximo = n + 1
    transversais = None
    if tem_transversais:
        transversais = {"numero": proximo, "titulo": "Leituras transversais", "tem_transversais": True}
        proximo += 1
    return {"transversais": transversais, "reclamacoes": {"numero": proximo, "titulo": TITULO_RECLAMACOES}}


def _visao_geral(relatorio: Dict[str, Any]) -> List[Dict[str, Any]]:
    """As linhas da visão geral, com a largura da barra proporcional aos respondentes."""
    linhas = relatorio["visao_geral"]
    maior = max([linha["respondentes"] for linha in linhas] or [1]) or 1
    return [
        dict(linha, largura=max(_LARGURA_MINIMA_DA_BARRA, _LARGURA_MAXIMA_DA_BARRA * linha["respondentes"] / maior))
        for linha in linhas
    ]


# A capa mostra os 3 temas mais citados e quem empata com o terceiro, até 5;
# passou disso, os empatados viram uma linha "Também com n/N".
DESTAQUES_NA_CAPA = 3
_MAX_DESTAQUES_COM_EMPATE = 5


def _destaques(relatorio: Dict[str, Any], quantos: int = DESTAQUES_NA_CAPA) -> Dict[str, Any]:
    """Os temas mais citados para a capa, com o critério à vista.

    Entram os temas da taxonomia por número de respondentes. Quem empata com
    o último entra junto (até 5), para o corte não depender da ordem dos
    capítulos; o resto do empate vai numa linha. O capítulo "Avaliação geral
    e outros assuntos" fica fora do ranking, por estar fora da taxonomia
    validada, mas aparece numa linha própria quando tem respondentes: na
    validação com a Smart Fit, ele sumir da capa com 2/3 pareceu erro.
    """
    tipos = {capitulo["id"]: capitulo["tipo"] for capitulo in relatorio["capitulos"]}
    todas = _visao_geral(relatorio)
    linhas = sorted((l for l in todas if tipos.get(l["capitulo"]) != "outros"), key=lambda l: -l["respondentes"])
    escolhidas = linhas[:quantos]
    empatadas: List[Dict[str, Any]] = []
    if len(linhas) > quantos and escolhidas:
        corte = escolhidas[-1]["respondentes"]
        mesma_contagem = [l for l in linhas[quantos:] if l["respondentes"] == corte]
        if len(escolhidas) + len(mesma_contagem) <= _MAX_DESTAQUES_COM_EMPATE:
            escolhidas = escolhidas + mesma_contagem
        else:
            empatadas = mesma_contagem
    empate = None
    if empatadas:
        empate = "Também com {}/{}: {}.".format(
            empatadas[0]["respondentes"], empatadas[0]["total"], ", ".join(l["tema"] for l in empatadas)
        )
    outros = next((l for l in todas if tipos.get(l["capitulo"]) == "outros" and l["respondentes"]), None)
    return {"linhas": escolhidas, "empate": empate, "outros": outros}


def _indice(relatorio: Dict[str, Any], secoes: Dict[str, Any]) -> List[Dict[str, Any]]:
    entradas = [
        {"nivel": 0, "numero": "", "rotulo": "Resumo executivo", "ancora": "resumo"},
        {"nivel": 0, "numero": "", "rotulo": "Visão geral dos temas", "ancora": "visao-geral"},
    ]
    if relatorio["matriz"].get("avaliavel"):
        entradas.append({"nivel": 0, "numero": "", "rotulo": "Matriz de Destaques", "ancora": "matriz"})
    for capitulo in relatorio["capitulos"]:
        entradas.append({"nivel": 1, "numero": capitulo["numero"], "rotulo": capitulo["tema"], "ancora": capitulo["id"]})
        for sub in capitulo.get("subcapitulos", []):
            entradas.append({"nivel": 2, "numero": sub["numero"], "rotulo": sub["nome"], "ancora": sub["id"]})
    if secoes["transversais"]:
        entradas.append({"nivel": 1, "numero": secoes["transversais"]["numero"],
                         "rotulo": secoes["transversais"]["titulo"], "ancora": "transversais"})
    entradas.append({"nivel": 1, "numero": secoes["reclamacoes"]["numero"],
                     "rotulo": secoes["reclamacoes"]["titulo"], "ancora": "reclamacoes"})
    entradas.append({"nivel": 0, "numero": "", "rotulo": "Notas metodológicas", "ancora": "notas"})
    return entradas


def _contexto(relatorio: Dict[str, Any]) -> Dict[str, Any]:
    secoes = _secoes(relatorio)
    numeros: Dict[str, str] = {}
    origens: Dict[str, str] = {}
    numeros_de_capitulo: Dict[str, str] = {}
    for capitulo in relatorio["capitulos"]:
        numeros_de_capitulo[capitulo["id"]] = str(capitulo["numero"])
        origens[str(capitulo["numero"])] = capitulo["id"]
        for sub in capitulo.get("subcapitulos", []):
            numeros[sub["id"]] = sub["numero"]
            origens[sub["numero"]] = sub["id"]
    cabecalho = relatorio["cabecalho"]
    return {
        "cabecalho": cabecalho,
        "alertas": relatorio["alertas"],
        "resumo": relatorio["resumo"],
        "termometro": relatorio["termometro"],
        "fatias_do_termometro": _fatias_do_termometro(relatorio["termometro"]),
        "assuntos": relatorio.get("assuntos") or {},
        "como_ler": relatorio["como_ler"],
        "visao_geral": _visao_geral(relatorio),
        "sem_mencao": relatorio["sem_mencao"],
        "capitulos": relatorio["capitulos"],
        "trechos": relatorio["trechos"],
        "transversais": relatorio["transversais"],
        "matriz": relatorio["matriz"],
        "reclamacoes": relatorio["reclamacoes"],
        "notas": relatorio["notas"],
        "anexo": relatorio.get("anexo") or {},
        "exploratoria": bool(cabecalho.get("exploratoria")),
        "unidades_no_recorte": cabecalho.get("unidades") or 0,
        "secao_transversais": secoes["transversais"],
        "secao_reclamacoes": secoes["reclamacoes"],
        "numeros": numeros,
        "numeros_de_capitulo": numeros_de_capitulo,
        "origens": origens,
        "indice": _indice(relatorio, secoes),
        "destaques": _destaques(relatorio),
    }


# ---------------------------------------------------------------------------
# Saídas
# ---------------------------------------------------------------------------

def _ler(nome: str) -> str:
    return (PASTA_STATIC / nome).read_text(encoding="utf-8")


def _corpo(relatorio: Dict[str, Any]) -> Markup:
    return Markup(_AMBIENTE.get_template("corpo.html").render(**_contexto(relatorio)))


def corpo_html(relatorio: Dict[str, Any], com_css: bool = True) -> Markup:
    """O relatório sem capa nem índice, para a página do app.

    O CSS de componentes vai junto, como `<style>`, porque a página recebe um
    pedaço de HTML e não tem folha de estilo própria.
    """
    corpo = _corpo(relatorio)
    if not com_css:
        return corpo
    return Markup("<style>{}</style>").format(Markup(_ler("relatorio.css"))) + corpo


def _cabecalho_direita(cabecalho: Dict[str, Any]) -> str:
    texto = "{} · {}".format(cabecalho.get("projeto", ""), cabecalho.get("recorte", ""))
    return texto if len(texto) <= _CABECALHO_MAXIMO else texto[: _CABECALHO_MAXIMO - 1].rstrip() + "…"


def documento_html(relatorio: Dict[str, Any]) -> str:
    """O documento inteiro para virar PDF: capa, índice e o corpo, com o CSS de impressão."""
    contexto = _contexto(relatorio)
    contexto["css"] = _ler("relatorio.css") + "\n" + _ler("relatorio_pdf.css")
    contexto["cabecalho_direita"] = _cabecalho_direita(relatorio["cabecalho"])
    contexto["corpo"] = _corpo(relatorio)
    return _AMBIENTE.get_template("documento.html").render(**contexto)


# ---------------------------------------------------------------------------
# Texto em markdown: a v2, as análises antigas e o Anexo técnico (spec §9)
# ---------------------------------------------------------------------------

_LIMITE_DA_LINHA_DO_CONTEXTO = 240


def _cortar(texto: str, limite: int) -> str:
    texto = " ".join(str(texto or "").split())
    return texto if len(texto) <= limite else texto[: limite - 1].rstrip() + "…"


def linhas_do_contexto(contexto: Optional[Dict[str, Any]], limite: int = _LIMITE_DA_LINHA_DO_CONTEXTO) -> List[str]:
    """O cadastro do projeto em até duas linhas para a capa (spec §3.1), sem o briefing, que é longo.

    A primeira junta especialidade e histórico; a segunda, as perguntas centrais.
    """
    contexto = contexto or {}
    sobre = " — ".join(
        parte for parte in (_cortar(contexto.get("especialidade"), limite), _cortar(contexto.get("historico"), limite))
        if parte
    )
    linhas = [_cortar(sobre, limite)] if sobre else []
    perguntas = _cortar(contexto.get("problemas"), limite)
    if perguntas:
        linhas.append("Perguntas centrais: " + perguntas)
    return linhas


def _documento_de_markdown(
    modelo_do_template: str,
    texto: Optional[str],
    *,
    projeto: str,
    subtitulo: str,
    gerado_em: str,
    modelo: str,
    extras: Optional[Dict[str, Any]] = None,
) -> str:
    convertido = markdown.converter(texto)
    contexto = {
        "projeto": projeto or "Projeto",
        "subtitulo": subtitulo,
        "gerado_em": gerado_em,
        "modelo": modelo,
        "corpo": convertido.html,
        "titulos": convertido.titulos,
        "css": _ler("relatorio.css") + "\n" + _ler("relatorio_pdf.css"),
        "cabecalho_direita": _cabecalho_direita({"projeto": projeto or "Projeto", "recorte": subtitulo}),
        "sobre": [],
        "citacoes": [],
        "com_anexo": False,
    }
    contexto.update(extras or {})
    return _AMBIENTE.get_template(modelo_do_template).render(**contexto)


def legado_html(
    texto: Optional[str],
    *,
    projeto: str,
    subtitulo: str = "",
    gerado_em: str = "",
    modelo: str = "",
    contexto: Optional[Dict[str, Any]] = None,
    citacoes: Sequence[Dict[str, Any]] = (),
    com_anexo: bool = False,
) -> str:
    """O texto v2 ou antigo como documento para o PDF: capa, índice e o corpo, sem o "Apêndice técnico".

    O apêndice, quando o texto o traz, fica de fora: `com_anexo` só avisa na
    capa que ele existe em arquivo à parte (relatorio_markdown.separar_anexo).
    """
    corpo, _ = markdown.separar_anexo(texto)
    return _documento_de_markdown(
        "legado.html", corpo, projeto=projeto, subtitulo=subtitulo, gerado_em=gerado_em, modelo=modelo,
        extras={"sobre": linhas_do_contexto(contexto), "citacoes": list(citacoes or []), "com_anexo": com_anexo},
    )


def ficha_html(
    texto: Optional[str],
    *,
    projeto: str,
    titulo: str,
    subtitulo: str = "",
    gerado_em: str = "",
    modelo: str = "",
    citacoes: Sequence[Dict[str, Any]] = (),
) -> str:
    """A análise de um áudio (a ficha de contexto, ou a análise aprofundada) num documento curto, sem capa.

    `titulo` é o áudio ("Áudio #12"); `subtitulo`, a unidade e a chegada. É o
    PDF da página do áudio (spec do relatório por tema, §10).
    """
    marca = "NENCBOOST · FICHA DO ÁUDIO" if "Ficha de contexto" in str(texto or "") else "NENCBOOST · ANÁLISE DO ÁUDIO"
    return _documento_de_markdown(
        "ficha.html", texto, projeto=projeto, subtitulo=subtitulo, gerado_em=gerado_em, modelo=modelo,
        extras={
            "titulo": titulo,
            "marca": marca,
            "citacoes": list(citacoes or []),
            "cabecalho_direita": _cabecalho_direita({"projeto": projeto or "Projeto", "recorte": titulo}),
        },
    )


def anexo_html(
    texto: Optional[str],
    *,
    projeto: str,
    subtitulo: str = "",
    gerado_em: str = "",
    modelo: str = "",
) -> str:
    """O Anexo técnico (o markdown do apêndice) como documento para o PDF, em página deitada."""
    return _documento_de_markdown(
        "anexo.html", texto, projeto=projeto, subtitulo=subtitulo, gerado_em=gerado_em, modelo=modelo
    )
