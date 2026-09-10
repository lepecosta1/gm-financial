# boleto_guard

Núcleo determinístico para leitura de boletos em contas a pagar, e a camada de auditoria
que impede um agente de IA de apresentar dado que não veio do banco de dados.

## Por que existe

Um agente que **lê** boletos e **apresenta** o lote do dia tem três pontos onde dado velho
entra: o histórico da conversa, a busca semântica sem filtro, e a conversão errada do fator
de vencimento. Nenhum dos três se resolve pedindo ao modelo que "não alucine".

A correção é estrutural: o modelo deixa de ser a fonte do dado e passa a ser só o redator.

## Ordem de leitura

| Arquivo | O que resolve |
|---|---|
| `boleto_febraban.py` | Valida DV, resolve o fator de vencimento (com o rollover de 22/02/2025), gera a chave de idempotência |
| `01_ledger.sql` | Livro-razão com unicidade por linha digitável e trilha de auditoria |
| `02_lote_do_dia.sql` | O `WHERE` que o prompt não consegue fazer |
| `03_encontro_de_contas.sql` | Decisão de pagamento por aritmética, não por modelo |
| `04_instrucoes_do_agente.md` | Instruções para colar no Copilot Studio |
| `05_contrato_da_ferramenta.json` | Schema da resposta da ferramenta |
| `output_guard.py` | Audita a resposta do agente antes dela chegar ao operador |

## Testes

```bash
python3 -m unittest discover -s solucao -t . -p 'test_*.py' -v
```

## Antes de colocar no caminho crítico

`boleto_febraban.py` foi validado por round-trip e contra os dígitos verificadores de uma
linha digitável real, mas **valide contra pelo menos 20 boletos reais já pagos** antes de
usar em produção: rode `montar_linha_digitavel(...)` com os dados conhecidos e confira se a
linha remontada bate dígito a dígito com a original. Código de pagamento não entra em
produção com base em teste sintético.
