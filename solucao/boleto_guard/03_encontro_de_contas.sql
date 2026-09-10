-- =====================================================================
-- 03_encontro_de_contas.sql - o que da para pagar hoje, e em que ordem.
--
-- Esta decisao e ARITMETICA, e o modelo erra aritmetica. Quem decide e o
-- SQL; o agente so explica o resultado em portugues.
--
-- Regra de alocacao: caixa disponivel cobre a fila em ordem de criticidade
-- (atrasado primeiro, depois vence hoje, maior valor antes em empate --
-- evita ficar com um elefante encalhado no fim do dia).
-- =====================================================================
CREATE OR ALTER PROCEDURE dbo.sp_encontro_de_contas
    @dia                    DATE,
    @saldo_centavos         BIGINT,      -- saldo em conta AGORA
    @recebiveis_centavos    BIGINT = 0,  -- so o que liquida HOJE e esta confirmado
    @reserva_centavos       BIGINT = 0   -- colchao que nao se toca
AS
BEGIN
    SET NOCOUNT ON;

    DECLARE @caixa BIGINT = @saldo_centavos + @recebiveis_centavos - @reserva_centavos;

    ;WITH fila AS (
        SELECT
            b.id_ledger, b.beneficiario_nome, b.beneficiario_doc,
            b.vencimento, b.valor_centavos, b.status, b.motivo_bloqueio,
            CASE WHEN b.vencimento IS NOT NULL AND b.vencimento < @dia THEN 0
                 WHEN b.vencimento = @dia                             THEN 1
                 ELSE 2 END AS prioridade
        FROM dbo.boleto_ledger AS b
        WHERE b.status IN ('PENDENTE','APTO')
          AND (b.dia_operacional = @dia OR b.vencimento < @dia)
    ),
    acumulado AS (
        SELECT f.*,
               SUM(f.valor_centavos) OVER (
                   ORDER BY f.prioridade, f.valor_centavos DESC, f.id_ledger
                   ROWS UNBOUNDED PRECEDING
               ) AS acumulado_centavos
        FROM fila AS f
    )
    SELECT
        a.id_ledger,
        a.beneficiario_nome,
        a.beneficiario_doc,
        a.vencimento,
        a.valor_centavos,
        a.acumulado_centavos,
        CASE WHEN a.status = 'BLOQUEADO'              THEN 'RETIDO'
             WHEN a.acumulado_centavos <= @caixa      THEN 'PAGAR'
             ELSE 'ADIAR' END                          AS decisao,
        CASE WHEN a.status = 'BLOQUEADO'              THEN a.motivo_bloqueio
             WHEN a.acumulado_centavos <= @caixa      THEN N'Coberto pelo caixa disponivel.'
             ELSE N'Caixa insuficiente apos itens de maior prioridade.' END AS justificativa
    FROM acumulado AS a
    ORDER BY a.prioridade, a.valor_centavos DESC, a.id_ledger;

    SELECT @caixa AS caixa_disponivel_centavos,
           @saldo_centavos AS saldo, @recebiveis_centavos AS recebiveis, @reserva_centavos AS reserva;
END;
GO
