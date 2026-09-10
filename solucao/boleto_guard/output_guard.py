"""
output_guard.py — auditoria automatica da resposta do agente.

Premissa: o modelo vai errar. Nao adianta so pedir "nao alucine" no prompt.
A resposta do agente e conferida contra o lote deterministico ANTES de chegar
na tela da pessoa. Se nao bater, a resposta e barrada e o operador ve o lote
cru, nao o texto do modelo.

Isto e o que transforma "confio no agente" em "confio no processo".
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Dict, Iterable, List, Optional, Sequence

_RE_ID = re.compile(r"blt_[0-9a-f]{32}")
# R$ 1.234,56 | 1234.56 | 1.234,56
_RE_VALOR = re.compile(r"(?:R\$\s*)?(\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2}|\d+\.\d{2})")


def _para_centavos(texto: str) -> int:
    t = texto.strip()
    if "," in t:                       # formato br: 1.234,56
        t = t.replace(".", "").replace(",", ".")
    return int(round(float(t) * 100))


# --------------------------------------------------------------------------
# Lote deterministico
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class ItemLote:
    id_ledger: str          # blt_...
    beneficiario: str
    vencimento: Optional[date]
    valor_centavos: int
    status: str


@dataclass(frozen=True)
class Lote:
    """O que a ferramenta devolve ao agente. Fonte unica da verdade."""

    janela_inicio: datetime
    janela_fim: datetime
    itens: List[ItemLote]
    hash_lote: str
    total_registros: int
    soma_centavos: int

    def to_json(self) -> str:
        return json.dumps(
            {
                "janela_inicio": self.janela_inicio.isoformat(),
                "janela_fim": self.janela_fim.isoformat(),
                "total_registros": self.total_registros,
                "soma_centavos": self.soma_centavos,
                "hash_lote": self.hash_lote,
                "itens": [
                    {
                        "id_ledger": i.id_ledger,
                        "beneficiario": i.beneficiario,
                        "vencimento": i.vencimento.isoformat() if i.vencimento else None,
                        "valor_centavos": i.valor_centavos,
                        "status": i.status,
                    }
                    for i in self.itens
                ],
            },
            ensure_ascii=False,
            indent=2,
        )


def montar_lote(
    itens: Iterable[ItemLote], janela_inicio: datetime, janela_fim: datetime
) -> Lote:
    itens = sorted(itens, key=lambda i: (i.vencimento or date.max, i.id_ledger))
    soma = sum(i.valor_centavos for i in itens)
    corpo = "|".join(f"{i.id_ledger}:{i.valor_centavos}" for i in itens)
    assinatura = f"{janela_inicio.isoformat()}|{janela_fim.isoformat()}|{corpo}"
    return Lote(
        janela_inicio=janela_inicio,
        janela_fim=janela_fim,
        itens=list(itens),
        hash_lote="lote_" + hashlib.sha256(assinatura.encode("utf-8")).hexdigest()[:16],
        total_registros=len(itens),
        soma_centavos=soma,
    )


# --------------------------------------------------------------------------
# Auditoria
# --------------------------------------------------------------------------

@dataclass
class Veredito:
    aprovado: bool
    violacoes: List[str] = field(default_factory=list)

    def __str__(self) -> str:
        if self.aprovado:
            return "APROVADO: resposta do agente confere com o lote."
        return "BLOQUEADO:\n  - " + "\n  - ".join(self.violacoes)


def auditar_resposta(resposta_do_agente: str, lote: Lote) -> Veredito:
    """Confere a resposta do agente contra o lote. Barra qualquer divergencia.

    Pega os quatro modos de falha que importam:
      1. citou boleto que nao esta no lote  -> resquicio de conversa anterior
      2. omitiu boleto do lote              -> pagamento esquecido
      3. somou errado                       -> LLM fazendo aritmetica
      4. nao ecoou o hash do lote           -> respondeu de memoria, sem consultar
    """
    v = Veredito(aprovado=True)
    ids_lote = {i.id_ledger for i in lote.itens}
    ids_citados = set(_RE_ID.findall(resposta_do_agente))

    for extra in sorted(ids_citados - ids_lote):
        v.violacoes.append(
            f"boleto {extra} citado mas ausente do lote de hoje "
            "(contaminacao de contexto ou dado inventado)"
        )
    for faltante in sorted(ids_lote - ids_citados):
        item = next(i for i in lote.itens if i.id_ledger == faltante)
        v.violacoes.append(
            f"boleto {faltante} ({item.beneficiario}) esta no lote e o agente nao citou"
        )

    if lote.hash_lote not in resposta_do_agente:
        v.violacoes.append(
            f"resposta nao carrega o hash do lote ({lote.hash_lote}): "
            "o agente respondeu sem consultar a ferramenta"
        )

    valores = {_para_centavos(m) for m in _RE_VALOR.findall(resposta_do_agente)}
    if valores and lote.soma_centavos not in valores:
        v.violacoes.append(
            f"total do lote e {lote.soma_centavos} centavos e nao aparece na resposta; "
            f"valores citados: {sorted(valores)}"
        )

    v.aprovado = not v.violacoes
    return v
