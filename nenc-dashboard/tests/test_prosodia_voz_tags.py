"""A voz depois da reunião com a Smart Fit de dez/2026 (PR 2).

- Nos projetos com tags abertas a voz do índice combinado é o z da valência ÷ 1
  (e não ÷ 2), e o limiar das etiquetas de voz e da Matriz sobe de 0,15 para
  0,30, para que elas não mudem.
- Quando "Neutro" vence na emoção da voz, aparece também a segunda emoção.
- A explicação da voz na página do áudio e no "Como ler" do relatório.
"""

import io
import unittest

import pandas as pd

from tests.test_prosodia_capitulos import CABECALHO, CONSOLIDACAO, TAXONOMIA, _cenario
from utils import prosodia_audio as pa
from utils import prosodia_capitulos as capitulos
from utils import prosodia_indice as indice
from utils import prosodia_relatorio as rel
from utils import prosodia_signals as sinais

TAGS = "Equipamentos: máquinas\nAtendimento"
CATEGORIAS = "Equipamentos > Máquinas\nAtendimento > Atendente"


def _sinc(valencias, texto=0.0, sessao="s1"):
    return pd.DataFrame([
        {"session_id": sessao, "segmento_idx": i, "start_s": float(i), "end_s": i + 0.9,
         "sentimento_texto": texto, "dim_valence": v}
        for i, v in enumerate(valencias)
    ])


class DivisorDaVozTests(unittest.TestCase):
    def test_um_desvio_com_tags_abertas_e_dois_nos_demais(self):
        self.assertEqual(sinais.z_extremo_voz(True), 1.0)
        self.assertEqual(sinais.z_extremo_voz(False), 2.0)
        self.assertEqual(indice.z_extremo_do_projeto({"taxonomia": TAGS}), 1.0)
        self.assertEqual(indice.z_extremo_do_projeto({"taxonomia": CATEGORIAS}), 2.0)
        self.assertEqual(indice.z_extremo_do_projeto({"taxonomia": None}), 2.0)
        self.assertEqual(indice.z_extremo_do_projeto(None), 2.0)

    def test_a_regua_leva_o_divisor_e_a_voz_dobra(self):
        sinc = _sinc([0.2, 0.4, 0.3, 0.1, 0.5, 0.3, 0.2, 0.4, 0.35, 0.25])
        dois = sinais.referencia_valencia(sinc)
        um = sinais.referencia_valencia(sinc, 1.0)
        self.assertEqual((dois.z_extremo, um.z_extremo), (2.0, 1.0))
        self.assertEqual((um.media, um.desvio), (dois.media, dois.desvio))

        ref = sinais.ReferenciaVoz(media=0.0, desvio=0.1, linhas=100, audios=3, z_extremo=1.0)
        trechos = sinais.indice_combinado_por_trecho(_sinc([0.05, 0.3], texto=0.1), ref)
        # z = +0,5 -> voz +0,5 (era +0,25); z = +3 -> limitada a +1.
        self.assertAlmostEqual(trechos.loc[0, "voz"], 0.5)
        self.assertAlmostEqual(trechos.loc[0, "indice"], 0.3)
        self.assertAlmostEqual(trechos.loc[1, "voz"], 1.0)

    def test_tabela_do_indice_diz_o_divisor(self):
        sinc = _sinc([0.2, 0.4, 0.3, 0.1, 0.5, 0.3, 0.2, 0.4, 0.35, 0.25], texto=0.3)
        self.assertIn("divididos por 1 e", sinais.indice_combinado_texto(sinc, sinais.referencia_valencia(sinc, 1.0)))
        self.assertIn("divididos por 2 e", sinais.indice_combinado_texto(sinc, sinais.referencia_valencia(sinc)))
        self.assertEqual(sinais.numero_de_desvios(1.0), "1 desvio-padrão")
        self.assertEqual(sinais.numero_de_desvios(2.0), "2 desvios-padrão")

    def test_indice_gravado_usa_o_divisor_pedido(self):
        def csv(texto, deslocamento):
            buffer = io.StringIO()
            _sinc([deslocamento + 0.01 * i for i in range(10)], texto).drop(columns="session_id").to_csv(
                buffer, index=False)
            return buffer.getvalue().encode()

        sincronizados = {"A": csv(0.0, 0.3), "B": csv(0.0, -0.3)}
        dois = indice.calcular_indices(sincronizados)
        um = indice.calcular_indices(sincronizados, 1.0)
        self.assertGreater(abs(um["A"][2]), abs(dois["A"][2]))
        self.assertLessEqual(abs(um["A"][2]), 1.0)


class LimiarDaValenciaTests(unittest.TestCase):
    def test_limiar_acompanha_o_divisor(self):
        self.assertEqual(rel.limiar_valencia(None), 0.15)
        self.assertEqual(rel.limiar_valencia(sinais.ReferenciaVoz(0, 1, 10, 1)), 0.15)
        self.assertEqual(rel.limiar_valencia(sinais.ReferenciaVoz(0, 1, 10, 1, 1.0)), 0.30)

    def test_a_etiqueta_da_fala_nao_muda_com_o_divisor(self):
        vad = pd.DataFrame({"inicio": [0.0, 1.0], "segmento": [1, 1], "valencia": [0.04, 0.04],
                            "ativacao": [None, None], "nota": [0.5, 0.5], "peso": [1.0, 1.0]})
        leituras = {}
        for z in (2.0, 1.0):
            reguas = rel.Reguas(sinais.ReferenciaVoz(0.0, 0.1, 100, 10, z), None)
            leituras[z] = rel._ler(vad, reguas, 0.5)
        # z da valência = +0,4: ÷ 2 dá +0,20 (limiar 0,15); ÷ 1 dá +0,40 (limiar 0,30).
        self.assertAlmostEqual(leituras[2.0].voz, 0.2)
        self.assertAlmostEqual(leituras[1.0].voz, 0.4)
        self.assertEqual((leituras[2.0].limiar, leituras[1.0].limiar), (0.15, 0.30))
        for leitura in leituras.values():
            self.assertEqual(capitulos.quadrante(0.5, leitura.voz, None, leitura.limiar), capitulos.ENCANTAMENTO)
        # A mesma voz de +0,25, sem o limiar novo, já seria encantamento com o divisor 1; com ele, não.
        self.assertIsNone(capitulos.quadrante(0.5, 0.25, None, 0.30))

    def test_voz_do_tema_usa_o_limiar_das_leituras(self):
        def leituras(voz, limiar):
            return [("r{}".format(i), rel.LeituraTrecho(voz, None, 2.0, 0.5, limiar)) for i in range(5)]

        self.assertEqual(rel.ler_voz(leituras(0.2, 0.15), rel.POSITIVO).direcao, rel.ACIMA)
        self.assertEqual(rel.ler_voz(leituras(0.2, 0.30), rel.POSITIVO).direcao, rel.NO_HABITUAL)
        self.assertEqual(rel.ler_voz(leituras(0.4, 0.30), rel.POSITIVO).direcao, rel.ACIMA)


class RelatorioComTagsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, cls.agregacao = _cenario()
        cls.doc = capitulos.montar_relatorio(cls.agregacao, TAXONOMIA, CONSOLIDACAO, CABECALHO)

    def test_projeto_com_tags_mede_com_um_desvio(self):
        # O cenário não tem VAD: sem régua, o texto do Termômetro diz o divisor das tags.
        self.assertIn("÷ 1 desvio-padrão", rel.termometro_conta_markdown(self.agregacao))

    def test_como_ler_explica_a_voz_entre_os_tres_primeiros(self):
        itens = [i["observamos"] for i in self.doc["como_ler"]]
        self.assertEqual(len(itens), 3)
        self.assertTrue(itens[1].startswith("O tom de voz entra no Termômetro"))
        self.assertIn("comparada com a média do próprio projeto", self.doc["como_ler"][1]["significa"])

    def test_anexo_da_matriz_diz_o_divisor_e_o_limiar(self):
        regua = sinais.ReferenciaVoz(0.0, 0.1, 100, 10, 1.0)
        doc = dict(self.doc, matriz={"avaliavel": True, "grupos": []})
        texto = capitulos.matriz_numeros_markdown(doc, regua)
        self.assertIn("÷ 1 e limitado", texto)
        self.assertIn("a partir de +0,30, mais negativa até -0,30", texto)
        self.assertIn("÷ 2 e limitado", capitulos.matriz_numeros_markdown(doc))


class SegundaEmocaoTests(unittest.TestCase):
    def _sinc(self, vencedoras):
        colunas = {"Neutro": "emocao_neutral", "Alegria": "emocao_happy", "Tristeza": "emocao_sad", "Raiva": "emocao_angry"}
        linhas = []
        for vencedora in vencedoras:
            linha = {coluna: 0.1 for coluna in colunas.values()}
            linha[colunas[vencedora]] = 0.7
            linhas.append(linha)
        return pd.DataFrame(linhas)

    def test_neutro_vence_e_a_segunda_aparece(self):
        fatias = sinais.emocoes_predominantes(self._sinc(["Neutro"] * 6 + ["Alegria"] * 3 + ["Raiva"]))
        self.assertEqual([r for r, _ in fatias], ["Neutro", "Alegria", "Raiva"])
        self.assertEqual(sinais.segunda_emocao(fatias), ("Alegria", 0.3))
        self.assertEqual(sinais.texto_emocao(fatias), "Neutro 60%, depois alegria 30%")

    def test_outra_emocao_vence_e_fica_sozinha(self):
        fatias = sinais.emocoes_predominantes(self._sinc(["Alegria"] * 6 + ["Neutro"] * 4))
        self.assertIsNone(sinais.segunda_emocao(fatias))
        self.assertEqual(sinais.texto_emocao(fatias), "Alegria 60%")

    def test_so_neutro_e_sem_emocao(self):
        self.assertEqual(sinais.texto_emocao(sinais.emocoes_predominantes(self._sinc(["Neutro"] * 3))), "Neutro 100%")
        self.assertEqual(sinais.emocoes_predominantes(pd.DataFrame()), [])
        self.assertEqual(sinais.texto_emocao([]), "")

    def test_tabela_de_emocoes_da_ia_traz_a_segunda(self):
        sinc = self._sinc(["Neutro"] * 6 + ["Tristeza"] * 4)
        sinc["SpeakerName"] = "S1"
        self.assertIn("| Neutro (depois tristeza) |", sinais.emotion_distribution_text(sinc))


class ComoLerAVozTests(unittest.TestCase):
    def test_explicacao_diz_o_divisor_do_projeto(self):
        tags = pa.como_ler_a_voz(1.0)
        self.assertIn("um desvio-padrão acima ou abaixo da média já conta como o extremo", tags)
        self.assertIn("2 desvios-padrão acima ou abaixo", pa.como_ler_a_voz(2.0))
        for termo in ("**Índice combinado**", "**Tom de voz**", "**Emoção na voz**", "segunda emoção",
                      "**Ativação**", "**Divergência**"):
            self.assertIn(termo, tags)


if __name__ == "__main__":
    unittest.main()
