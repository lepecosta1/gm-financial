"""Testes do nucleo deterministico. Rode com: python3 -m unittest discover -s solucao -v"""

import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from solucao.boleto_guard.boleto_febraban import (
    BoletoInvalido, TZ_BR, data_para_fator, dv_modulo10, fator_para_data,
    formatar_linha_digitavel, janela_do_dia, montar_linha_digitavel,
    normalizar, parse_linha_digitavel,
)
from solucao.boleto_guard.output_guard import ItemLote, auditar_resposta, montar_lote

CAMPO_LIVRE = "1790001043510049102015000"


class TestDigitosVerificadores(unittest.TestCase):
    def test_modulo10_contra_boleto_real(self):
        # Campos de uma linha digitavel Itau real: 34191.79001 01043.510047 91020.150008
        self.assertEqual(dv_modulo10("341917900"), 1)
        self.assertEqual(dv_modulo10("0104351004"), 7)
        self.assertEqual(dv_modulo10("9102015000"), 8)

    def test_dv_de_campo_adulterado_e_recusado(self):
        linha = montar_linha_digitavel("341", "9", date(2026, 9, 10), Decimal("100.00"), CAMPO_LIVRE)
        # Troca um digito do campo 1 sem recalcular o DV: e o que acontece quando
        # o OCR le 8 no lugar de 3, ou quando alguem edita o PDF.
        adulterada = linha[:3] + ("8" if linha[3] != "8" else "7") + linha[4:]
        with self.assertRaises(BoletoInvalido):
            parse_linha_digitavel(adulterada, referencia=date(2026, 9, 10))


class TestFatorDeVencimento(unittest.TestCase):
    def test_marcos_oficiais_febraban(self):
        self.assertEqual(fator_para_data(1000, referencia=date(2000, 7, 3)), date(2000, 7, 3))
        # Ultimo dia do 1o ciclo e o reinicio no dia seguinte.
        self.assertEqual(fator_para_data(9999, referencia=date(2025, 2, 21)), date(2025, 2, 21))
        self.assertEqual(fator_para_data(1000, referencia=date(2025, 2, 22)), date(2025, 2, 22))

    def test_rollover_nao_joga_vencimento_para_2002(self):
        """O bug que faz boleto de hoje parecer boleto velho."""
        hoje = date(2026, 9, 10)
        fator = data_para_fator(hoje)
        ingenuo = date(1997, 10, 7) + timedelta(days=fator)
        self.assertEqual(ingenuo.year, 2002)                       # o que o codigo errado ve
        self.assertEqual(fator_para_data(fator, referencia=hoje), hoje)  # o que e verdade

    def test_roundtrip_em_toda_a_faixa_util(self):
        d = date(2025, 2, 22)
        while d <= date(2030, 1, 1):
            self.assertEqual(fator_para_data(data_para_fator(d), referencia=d), d)
            d += timedelta(days=17)

    def test_fator_zero_significa_sem_vencimento(self):
        self.assertIsNone(fator_para_data(0))


class TestParse(unittest.TestCase):
    def test_roundtrip_completo(self):
        venc, valor = date(2026, 9, 10), Decimal("12345.67")
        linha = montar_linha_digitavel("341", "9", venc, valor, CAMPO_LIVRE)
        b = parse_linha_digitavel(linha, referencia=venc)
        self.assertEqual(b.banco, "341")
        self.assertEqual(b.vencimento, venc)
        self.assertEqual(b.valor, valor)
        self.assertEqual(b.valor_centavos, 1234567)
        self.assertEqual(len(b.codigo_barras), 44)

    def test_ocr_sujo_e_normalizado(self):
        linha = montar_linha_digitavel("341", "9", date(2026, 9, 10), Decimal("50.00"), CAMPO_LIVRE)
        bonito = formatar_linha_digitavel(linha)
        self.assertEqual(parse_linha_digitavel(bonito, referencia=date(2026, 9, 10)).linha_digitavel, linha)
        self.assertEqual(normalizar(" 341-9.1  "), "34191")

    def test_chave_de_idempotencia_e_estavel_e_distinta(self):
        a = montar_linha_digitavel("341", "9", date(2026, 9, 10), Decimal("10.00"), CAMPO_LIVRE)
        b = montar_linha_digitavel("341", "9", date(2026, 9, 10), Decimal("10.01"), CAMPO_LIVRE)
        ref = date(2026, 9, 10)
        self.assertEqual(
            parse_linha_digitavel(a, referencia=ref).chave_idempotencia,
            parse_linha_digitavel(formatar_linha_digitavel(a), referencia=ref).chave_idempotencia,
        )
        self.assertNotEqual(
            parse_linha_digitavel(a, referencia=ref).chave_idempotencia,
            parse_linha_digitavel(b, referencia=ref).chave_idempotencia,
        )

    def test_conta_de_consumo_48_digitos_tem_erro_explicito(self):
        with self.assertRaisesRegex(BoletoInvalido, "arrecadacao"):
            parse_linha_digitavel("8" * 48)


class TestJanelaDoDia(unittest.TestCase):
    def test_noite_brt_ainda_e_o_mesmo_dia_operacional(self):
        # 21h30 em Sao Paulo = 00h30 UTC do dia seguinte. Aqui mora o off-by-one.
        agora = datetime(2026, 9, 11, 0, 30, tzinfo=timezone.utc)
        self.assertEqual(agora.date(), date(2026, 9, 11))          # o que utcNow() diz
        inicio, _ = janela_do_dia(agora)
        self.assertEqual(inicio.astimezone(TZ_BR).date(), date(2026, 9, 10))  # o dia real

    def test_datetime_sem_timezone_e_rejeitado(self):
        with self.assertRaises(ValueError):
            janela_do_dia(datetime(2026, 9, 10, 12, 0))


class TestAuditoriaDaResposta(unittest.TestCase):
    def setUp(self):
        self.itens = [
            ItemLote("blt_" + "a" * 32, "Fornecedor Alfa Ltda", date(2026, 9, 10), 1234567, "APTO"),
            ItemLote("blt_" + "b" * 32, "Beta Servicos SA", date(2026, 9, 10), 890000, "APTO"),
        ]
        self.lote = montar_lote(
            self.itens,
            datetime(2026, 9, 10, 3, tzinfo=timezone.utc),
            datetime(2026, 9, 11, 3, tzinfo=timezone.utc),
        )

    def _resposta_fiel(self):
        return (f"Lote {self.lote.hash_lote} - 2 boletos, total R$ 21.245,67. "
                f"blt_{'a'*32} Alfa R$ 12.345,67; blt_{'b'*32} Beta R$ 8.900,00.")

    def test_resposta_fiel_passa(self):
        self.assertTrue(auditar_resposta(self._resposta_fiel(), self.lote).aprovado)

    def test_boleto_de_ontem_vazando_e_barrado(self):
        v = auditar_resposta(self._resposta_fiel() + f" blt_{'c'*32} Gama R$ 4.100,00.", self.lote)
        self.assertFalse(v.aprovado)
        self.assertTrue(any("ausente do lote" in m for m in v.violacoes))

    def test_omissao_de_boleto_e_barrada(self):
        v = auditar_resposta(f"Lote {self.lote.hash_lote}: blt_{'a'*32} R$ 12.345,67. Total R$ 21.245,67", self.lote)
        self.assertFalse(v.aprovado)
        self.assertTrue(any("nao citou" in m for m in v.violacoes))

    def test_resposta_sem_consultar_ferramenta_e_barrada(self):
        v = auditar_resposta("Hoje temos Alfa e Beta para pagar.", self.lote)
        self.assertFalse(v.aprovado)
        self.assertTrue(any("hash do lote" in m for m in v.violacoes))

    def test_hash_muda_quando_o_lote_muda(self):
        outro = montar_lote(self.itens[:1], self.lote.janela_inicio, self.lote.janela_fim)
        self.assertNotEqual(self.lote.hash_lote, outro.hash_lote)


if __name__ == "__main__":
    unittest.main()
