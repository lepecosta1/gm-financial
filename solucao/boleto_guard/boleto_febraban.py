"""
boleto_febraban.py — nucleo deterministico de leitura de boletos (padrao FEBRABAN).

Regra de ouro deste modulo: o LLM nunca decide se um boleto e valido, de quando ele e,
nem quanto vale. Quem decide e este codigo. O LLM so redige o texto em cima do que
sai daqui.

Cobre:
  - Validacao de linha digitavel de 47 digitos (cobranca bancaria) via DV modulo 10
    por campo + DV geral modulo 11 do codigo de barras.
  - Conversao fator de vencimento -> data, JA COM O ROLLOVER de 22/02/2025
    (o fator estourou 9999 e voltou para 1000; codigo ingenuo joga o vencimento
    para 2002 e o boleto aparece como "de dias anteriores").
  - Extracao de valor a partir do codigo de barras (nao do OCR do texto).
  - Chave de idempotencia estavel, para o mesmo boleto nunca entrar duas vezes.
  - Janela do dia com timezone explicito (America/Sao_Paulo), porque
    date(utcNow()) num fluxo que roda 21h BRT devolve o dia seguinte.

Sem dependencias externas. Python 3.9+.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import List, Optional

try:  # pragma: no cover - depende de tzdata instalado
    from zoneinfo import ZoneInfo

    TZ_BR = ZoneInfo("America/Sao_Paulo")
except Exception:  # pragma: no cover
    # O Brasil nao tem horario de verao desde 2019; -03:00 e um fallback seguro.
    TZ_BR = timezone(timedelta(hours=-3))

# --------------------------------------------------------------------------
# Constantes FEBRABAN
# --------------------------------------------------------------------------

# Data base do fator de vencimento. Fator 1000 == 03/07/2000.
_BASE_FATOR = date(1997, 10, 7)

# O fator vai de 1000 a 9999 e entao REINICIA em 1000.
# base + 9999 dias == 21/02/2025 (ultimo dia do 1o ciclo).
# base + 10000 dias == 22/02/2025 == fator 1000 do 2o ciclo.
_CICLO_FATOR = 9000

_SOMENTE_DIGITOS = re.compile(r"\D+")


class BoletoInvalido(ValueError):
    """Erro duro: o dado nao e um boleto de cobranca valido."""


# --------------------------------------------------------------------------
# Digitos verificadores
# --------------------------------------------------------------------------

def dv_modulo10(campo: str) -> int:
    """DV modulo 10 dos campos 1, 2 e 3 da linha digitavel.

    Pesos 2 e 1 alternados da direita para a esquerda; produto > 9 vira a soma
    dos seus proprios digitos.
    """
    soma = 0
    peso = 2
    for ch in reversed(campo):
        produto = int(ch) * peso
        soma += produto if produto < 10 else produto - 9
        peso = 1 if peso == 2 else 2
    return (10 - soma % 10) % 10


def dv_modulo11_codigo_barras(barras_sem_dv: str) -> int:
    """DV geral (posicao 5) do codigo de barras, sobre os outros 43 digitos.

    Pesos ciclicos de 2 a 9, da direita para a esquerda, somando os produtos
    inteiros (diferente do modulo 10, que soma os algarismos do produto).

    DV = 11 - (soma % 11). Se o resultado cair em 0, 10 ou 11 (valores que nao
    cabem em um digito), o DV e 1 -- regra da COBRANCA bancaria (47 digitos).
    ATENCAO: arrecadacao/convenio (48 digitos) usa outra regra, em que esse
    caso vira 0. Nao reaproveite esta funcao la.
    """
    if len(barras_sem_dv) != 43:
        raise BoletoInvalido(
            f"DV geral exige 43 digitos (codigo de barras sem o DV), recebi {len(barras_sem_dv)}"
        )
    soma = 0
    peso = 2
    for ch in reversed(barras_sem_dv):
        soma += int(ch) * peso
        peso = 2 if peso == 9 else peso + 1
    dv = 11 - (soma % 11)
    return 1 if dv in (0, 10, 11) else dv


# --------------------------------------------------------------------------
# Fator de vencimento <-> data
# --------------------------------------------------------------------------

def fator_para_data(fator: int, referencia: Optional[date] = None) -> Optional[date]:
    """Converte o fator de vencimento em data, resolvendo o ciclo correto.

    Fator 0000 significa "boleto sem vencimento" e devolve None.

    O fator reiniciou em 1000 no dia 22/02/2025. Sem tratar isso, um boleto
    vencendo hoje e lido como se tivesse vencido em 2002 -- e some da fila
    "de hoje" ou aparece como atrasado antigo.
    """
    if fator == 0:
        return None
    if not 1000 <= fator <= 9999:
        raise BoletoInvalido(f"fator de vencimento fora da faixa 1000-9999: {fator}")

    referencia = referencia or datetime.now(TZ_BR).date()
    candidatas: List[date] = []
    ciclo = 0
    while True:
        candidata = _BASE_FATOR + timedelta(days=fator + _CICLO_FATOR * ciclo)
        if candidata > referencia + timedelta(days=365 * 10):
            break
        candidatas.append(candidata)
        ciclo += 1

    # Boleto pago hoje esta perto de hoje. Escolhe o ciclo mais proximo da
    # referencia, com leve preferencia por datas nao absurdamente antigas.
    return min(candidatas, key=lambda d: abs((d - referencia).days))


def data_para_fator(vencimento: date) -> int:
    """Fator de vencimento vigente para uma data (util em testes e fixtures)."""
    dias = (vencimento - _BASE_FATOR).days
    if dias < 1000:
        raise BoletoInvalido(f"data anterior ao inicio do padrao: {vencimento}")
    while dias > 9999:
        dias -= _CICLO_FATOR
    return dias


# --------------------------------------------------------------------------
# Parse
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Boleto:
    linha_digitavel: str          # 47 digitos, so numeros
    codigo_barras: str            # 44 digitos, so numeros
    banco: str
    moeda: str
    fator_vencimento: int
    vencimento: Optional[date]
    valor: Decimal
    campo_livre: str
    chave_idempotencia: str
    avisos: List[str] = field(default_factory=list)

    @property
    def valor_centavos(self) -> int:
        return int(self.valor * 100)


def normalizar(entrada: str) -> str:
    """Remove tudo que nao e digito. OCR devolve ponto, espaco e as vezes 'l' por '1'."""
    return _SOMENTE_DIGITOS.sub("", entrada or "")


def linha_para_codigo_barras(linha47: str) -> str:
    """Remonta o codigo de barras (44) a partir da linha digitavel (47)."""
    if len(linha47) != 47:
        raise BoletoInvalido(f"linha digitavel deve ter 47 digitos, recebi {len(linha47)}")
    banco_moeda = linha47[0:4]        # campo 1, posicoes 1-4
    livre_1 = linha47[4:9]            # campo 1, posicoes 5-9  -> barras 20-24
    livre_2 = linha47[10:20]          # campo 2               -> barras 25-34
    livre_3 = linha47[21:31]          # campo 3               -> barras 35-44
    dv_geral = linha47[32]            # campo 4
    fator_valor = linha47[33:47]      # campo 5               -> barras 6-19
    return banco_moeda + dv_geral + fator_valor + livre_1 + livre_2 + livre_3


def chave_idempotencia(linha47: str) -> str:
    """Identidade do boleto. Mesmo boleto lido 5x = mesma chave = 1 pagamento."""
    return "blt_" + hashlib.sha256(linha47.encode("ascii")).hexdigest()[:32]


def parse_linha_digitavel(entrada: str, referencia: Optional[date] = None) -> Boleto:
    """Valida e interpreta uma linha digitavel de cobranca bancaria (47 digitos).

    Levanta BoletoInvalido em qualquer inconsistencia estrutural. Nao "tenta
    adivinhar": um boleto que nao passa aqui vira excecao humana, nunca pagamento.
    """
    linha = normalizar(entrada)

    if len(linha) == 48:
        raise BoletoInvalido(
            "48 digitos: isso e conta de consumo/arrecadacao, nao boleto bancario. "
            "Tratar em rotina separada."
        )
    if len(linha) != 47:
        raise BoletoInvalido(f"linha digitavel deve ter 47 digitos, recebi {len(linha)}")

    campos = [
        ("campo 1", linha[0:9], int(linha[9])),
        ("campo 2", linha[10:20], int(linha[20])),
        ("campo 3", linha[21:31], int(linha[31])),
    ]
    for nome, corpo, dv_lido in campos:
        dv_calc = dv_modulo10(corpo)
        if dv_calc != dv_lido:
            raise BoletoInvalido(
                f"DV do {nome} nao confere: lido {dv_lido}, calculado {dv_calc}. "
                "Erro de OCR ou boleto adulterado."
            )

    barras = linha_para_codigo_barras(linha)
    dv_geral_lido = int(barras[4])
    dv_geral_calc = dv_modulo11_codigo_barras(barras[:4] + barras[5:])
    if dv_geral_lido != dv_geral_calc:
        raise BoletoInvalido(
            f"DV geral do codigo de barras nao confere: lido {dv_geral_lido}, "
            f"calculado {dv_geral_calc}. NAO PAGAR."
        )

    fator = int(barras[5:9])
    vencimento = fator_para_data(fator, referencia=referencia)
    valor = Decimal(barras[9:19]) / Decimal(100)

    avisos: List[str] = []
    if vencimento is None:
        avisos.append("boleto sem data de vencimento no codigo de barras (fator 0000)")
    if valor == 0:
        avisos.append("valor zerado no codigo de barras: valor real vem do sistema do banco")

    return Boleto(
        linha_digitavel=linha,
        codigo_barras=barras,
        banco=barras[0:3],
        moeda=barras[3],
        fator_vencimento=fator,
        vencimento=vencimento,
        valor=valor,
        campo_livre=barras[19:44],
        chave_idempotencia=chave_idempotencia(linha),
        avisos=avisos,
    )


# --------------------------------------------------------------------------
# Janela do dia — a armadilha de fuso
# --------------------------------------------------------------------------

def janela_do_dia(agora: Optional[datetime] = None) -> tuple[datetime, datetime]:
    """Inicio e fim do dia operacional em Sao Paulo, devolvidos em UTC.

    Use isto no WHERE da consulta. Nunca peca ao modelo para "considerar so hoje":
    filtro e clausula, nao sugestao.
    """
    agora = agora or datetime.now(timezone.utc)
    if agora.tzinfo is None:
        raise ValueError("passe um datetime com timezone; naive datetime e a origem do bug")
    hoje_br = agora.astimezone(TZ_BR).date()
    inicio = datetime.combine(hoje_br, time.min, tzinfo=TZ_BR)
    fim = inicio + timedelta(days=1)
    return inicio.astimezone(timezone.utc), fim.astimezone(timezone.utc)


# --------------------------------------------------------------------------
# Geracao (fixtures de teste e conferencia contra boletos reais)
# --------------------------------------------------------------------------

def montar_linha_digitavel(
    banco: str,
    moeda: str,
    vencimento: Optional[date],
    valor: Decimal,
    campo_livre: str,
) -> str:
    """Monta uma linha digitavel valida de 47 digitos.

    Serve para gerar fixtures e, principalmente, para o teste de aceitacao:
    rode contra 20 boletos REAIS ja pagos e confira se a linha remontada bate
    digito a digito com a original antes de colocar isso no caminho critico.
    """
    if len(banco) != 3 or len(moeda) != 1 or len(campo_livre) != 25:
        raise BoletoInvalido("banco=3, moeda=1, campo_livre=25 digitos")

    fator = f"{data_para_fator(vencimento):04d}" if vencimento else "0000"
    valor_str = f"{int(valor * 100):010d}"
    if len(valor_str) != 10:
        raise BoletoInvalido(f"valor nao cabe em 10 digitos: {valor}")

    barras_sem_dv = banco + moeda + fator + valor_str + campo_livre
    dv_geral = dv_modulo11_codigo_barras(barras_sem_dv)

    campo1 = banco + moeda + campo_livre[0:5]
    campo2 = campo_livre[5:15]
    campo3 = campo_livre[15:25]
    return (
        campo1 + str(dv_modulo10(campo1))
        + campo2 + str(dv_modulo10(campo2))
        + campo3 + str(dv_modulo10(campo3))
        + str(dv_geral)
        + fator + valor_str
    )


def formatar_linha_digitavel(linha47: str) -> str:
    """Formata para exibicao humana: 00000.00000 00000.000000 00000.000000 0 00000000000000"""
    linha = normalizar(linha47)
    if len(linha) != 47:
        raise BoletoInvalido(f"esperava 47 digitos, recebi {len(linha)}")
    return (
        f"{linha[0:5]}.{linha[5:10]} {linha[10:15]}.{linha[15:21]} "
        f"{linha[21:26]}.{linha[26:32]} {linha[32]} {linha[33:47]}"
    )
