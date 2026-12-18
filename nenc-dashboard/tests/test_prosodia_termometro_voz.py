"""O relatório por tema depois da reunião com a Smart Fit de dez/2026.

- Termômetro de texto e voz (índice combinado por respondente), com quem não
  tem voz entrando pelo texto;
- as fatias Saúde, Neutro e Oportunidade de melhoria por tema;
- quantos assuntos cada áudio trouxe;
- a lista de áudios, tags e frases do Anexo técnico, sem máscara.

O cenário de capítulos é a rede fictícia "Lava Já" de test_prosodia_capitulos.
"""

import unittest

import pandas as pd

from tests.test_prosodia_capitulos import CABECALHO, CONSOLIDACAO, TAXONOMIA, _audio, _cenario
from utils import prosodia_capitulos as capitulos
from utils import prosodia_relatorio as rel
from utils import prosodia_signals as sinais
from utils.prosodia_project_types import PESQUISA_OPINIAO
from utils.prosodia_temas import parse_taxonomia


def _sinc(valencias_por_sessao, texto=0.0):
    """Sincronizado com quatro linhas de VAD por sessão, uma por segmento, todas com a mesma nota do texto."""
    return pd.DataFrame([
        {"session_id": sessao, "segmento_idx": i, "start_s": 2.0 * i, "end_s": 2.0 * i + 2,
         "dim_valence": valencia, "sentimento_texto": texto}
        for sessao, valencias in valencias_por_sessao.items()
        for i, valencia in enumerate(valencias, 1)
    ])


class TermometroDeTextoEVozTests(unittest.TestCase):
    def setUp(self):
        self.audios = [_audio(i, [("fala {}".format(i), 0.0)]) for i in (1, 2, 3)]
        s1, s2, s3 = (a.session_id for a in self.audios)
        self.sinc = _sinc({s1: [0.9] * 4, s2: [0.1] * 4})
        self.transcricao = pd.DataFrame([
            {"session_id": s, "segmento_idx": 1, "sentimento_texto": 0.0} for s in (s1, s2, s3)
        ])

    def test_voz_tira_do_neutro_quem_falou_com_tom_marcado(self):
        regua = sinais.referencia_valencia(self.sinc)
        so_texto = rel.calcular_termometro(rel._medias_do_texto(self.transcricao, self.sinc, self.audios, PESQUISA_OPINIAO))
        self.assertEqual((so_texto.positivos, so_texto.neutros, so_texto.negativos), (0, 3, 0))

        termometro = rel.termometro_texto_e_voz(self.transcricao, self.sinc, self.audios, PESQUISA_OPINIAO, regua)

        self.assertEqual(termometro.base, rel.BASE_TEXTO_E_VOZ)
        self.assertEqual((termometro.positivos, termometro.neutros, termometro.negativos), (1, 1, 1))
        self.assertEqual((termometro.respondentes, termometro.so_texto), (3, 1))

    def test_sem_regua_de_voz_todos_entram_pelo_texto(self):
        termometro = rel.termometro_texto_e_voz(self.transcricao, None, self.audios, PESQUISA_OPINIAO, None)
        self.assertEqual((termometro.respondentes, termometro.so_texto, termometro.neutros), (3, 3, 3))

    def test_o_indice_do_respondente_e_o_da_lista_de_audios(self):
        regua = sinais.referencia_valencia(self.sinc)
        indices = rel._indices_por_respondente(self.sinc, self.audios, PESQUISA_OPINIAO, regua)
        tabela = sinais.indice_combinado_por_grupo(self.sinc, regua, "session_id")
        por_sessao = dict(zip(tabela["grupo"], tabela["indice"]))
        for audio in self.audios[:2]:
            chave = rel.chave_respondente(audio.session_id, PESQUISA_OPINIAO)
            self.assertAlmostEqual(indices[chave], por_sessao[audio.session_id])

    def test_markdown_e_conta_dizem_que_junta_texto_e_voz(self):
        _, agregacao = _cenario()
        self.assertEqual(agregacao.termometro.base, rel.BASE_TEXTO_E_VOZ)
        self.assertIn("tom de voz", rel.termometro_markdown(agregacao))
        conta = rel.termometro_conta_markdown(agregacao)
        self.assertIn("Índice combinado médio", conta)
        # Projeto com tags abertas: a voz é dividida por 1 desvio (PR 2 da reunião de dez/2026).
        self.assertIn("÷ 1 desvio-padrão", conta)
        self.assertIn("Não se compara", conta)

    def test_relatorio_v2_segue_medindo_so_o_texto(self):
        audios, _ = _cenario()
        taxonomia = parse_taxonomia("Equipamentos > Máquinas\nAtendimento > Atendente")
        agregacao = rel.agregar(audios, [a.audio_id for a in audios], taxonomia, PESQUISA_OPINIAO)
        self.assertEqual(agregacao.termometro.base, rel.BASE_TEXTO)
        self.assertNotIn("tom de voz", rel.termometro_markdown(agregacao))


class FatiasPorTemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, cls.agregacao = _cenario()
        cls.doc = capitulos.montar_relatorio(cls.agregacao, TAXONOMIA, CONSOLIDACAO, CABECALHO)
        cls.caps = {c["tema"]: c for c in cls.doc["capitulos"]}

    def test_o_documento_segue_o_contrato(self):
        self.assertEqual(capitulos.erros(self.doc), [])
        self.assertEqual(self.doc["termometro"]["base"], "texto_e_voz")
        self.assertEqual(self.doc["termometro"]["so_texto"], 12)

    def test_cada_respondente_do_tema_cai_numa_fatia(self):
        # Respondente 4: crítica (-0,8) e elogio (+0,5) no mesmo tema, média -0,15: neutro.
        self.assertEqual(self.caps["Equipamentos"]["fatias"],
                         {"saude": 2, "neutro": 1, "oportunidade": 5, "so_texto": 8})
        for cap in self.doc["capitulos"]:
            fatias = cap["fatias"]
            self.assertEqual(fatias["saude"] + fatias["neutro"] + fatias["oportunidade"], cap["respondentes"])

    def test_voz_da_fala_entra_com_metade_do_peso(self):
        trecho = rel.Trecho(1, "Áudio 01", 1, 0.0, "fala", "positiva", nota_texto=0.1)
        com_voz = rel.LeituraTrecho(voz=0.5, ativacao=None, peso=2.0, nota_texto=0.1)
        curta = rel.LeituraTrecho(voz=0.5, ativacao=None, peso=0.5, nota_texto=0.1)
        self.assertAlmostEqual(capitulos._valor_da_fala(trecho, com_voz), 0.3)
        self.assertEqual(capitulos.fatia(capitulos._valor_da_fala(trecho, com_voz)), capitulos.SAUDE)
        # Menos de 1 s de voz: a leitura é ruído, e a fala vale pelo texto.
        self.assertEqual(capitulos.fatia(capitulos._valor_da_fala(trecho, curta)), capitulos.NEUTRO)

    def test_grupos_da_matriz_descrevem_sem_orientar(self):
        for titulo, descricao in capitulos.GRUPOS_DA_MATRIZ.values():
            for termo in ("risco", "investigar", "detração", "abandono"):
                self.assertNotIn(termo, descricao.lower(), titulo)

    def test_capitulo_nao_leva_hipotese_recomendacao_nem_acompanhar(self):
        for cap in self.doc["capitulos"]:
            for chave in ("hipotese", "recomendacao", "acompanhar"):
                self.assertNotIn(chave, cap)
        self.assertTrue(all("acao" not in g for g in self.doc["matriz"].get("grupos", [])))

    def test_markdown_traz_as_fatias_e_o_titulo_novo(self):
        texto = capitulos.markdown_do_relatorio(self.doc)
        self.assertIn("Texto e voz: Saúde 2 de 8 (25%) · Neutro 1 de 8 (13%) · Oportunidade de melhoria 5 de 8 (63%).",
                      texto)
        self.assertIn("**Termômetro de Experiência** (texto e voz)", texto)
        self.assertIn("## Oportunidades de melhoria", texto)
        self.assertNotIn("Reclamações", texto)


class AssuntosPorAudioTests(FatiasPorTemaTests):
    def test_conta_assuntos_por_audio(self):
        self.assertEqual(self.doc["assuntos"], {
            "audios": 12, "assuntos": 4, "media_por_audio": 1.3, "maximo": 2,
            "um": 8, "dois": 4, "tres_ou_mais": 0, "nenhum": 0,
        })

    def test_markdown_abre_a_visao_geral_com_os_assuntos(self):
        texto = capitulos.markdown_do_relatorio(self.doc)
        self.assertIn("12 respondentes (12 áudios contados) trouxeram 4 assuntos nesta análise. Cada áudio tratou, "
                      "em média, de 1,3 assuntos, e no máximo de 2. Com 1 assunto: 8 áudios · com 2: 4 áudios.", texto)

    def test_distribuicao_nao_comeca_frase_com_numero(self):
        self.assertEqual(
            capitulos.distribuicao_dos_assuntos({"um": 1, "dois": 0, "tres_ou_mais": 3, "nenhum": 2}),
            "Com 1 assunto: 1 áudio · com 3 ou mais: 3 áudios · sem assunto da taxonomia: 2 áudios.",
        )
        self.assertEqual(capitulos.distribuicao_dos_assuntos({}), "")


class ListaDoAnexoTests(FatiasPorTemaTests):
    def setUp(self):
        self.lista = capitulos.audios_e_tags_markdown(self.agregacao)

    def test_uma_linha_por_frase_e_por_tag(self):
        self.assertIn("| Áudio 04 | Moema · LJ-MOE-01 | Equipamentos › Máquina travou | crítica |", self.lista)
        self.assertIn("| Áudio 04 | Moema · LJ-MOE-01 | Equipamentos › Fora de serviço | elogio |", self.lista)
        self.assertIn("Outros (fora da taxonomia) › Avaliação geral", self.lista)

    def test_frases_sem_mascara_e_sem_a_fala_de_alerta(self):
        # No corpo, a crítica da Juliana sai como [funcionário]; aqui, como foi dita.
        self.assertIn("atendente Juliana demorou", self.lista)
        self.assertNotIn("Sumiu minha bolsa", self.lista)
        self.assertIn("Fala de alerta crítico", self.lista)


if __name__ == "__main__":
    unittest.main()
