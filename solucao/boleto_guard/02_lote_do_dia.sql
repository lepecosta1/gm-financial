-- =====================================================================
-- 02_lote_do_dia.sql - a UNICA porta pela qual o agente ve boletos.
--
-- Repare no que NAO tem aqui: nada de "hoje" implicito, nada de busca
-- semantica, nada de top-K por similaridade. E um WHERE. Filtro e clausula,
-- nao sugestao ao modelo.
--
-- @dia vem do fluxo, ja convertido para America/Sao_Paulo. Nunca use
-- CAST(GETUTCDATE() AS DATE): das 21h as 24h BRT isso ja e amanha.
-- =====================================================================
CREATE OR ALTER PROCEDURE dbo.sp_lote_do_dia
    @dia            DATE,
    @incluir_atraso BIT = 1     -- vencidos e nao pagos continuam sendo problema de hoje
AS
BEGIN
    SET NOCOUNT ON;

    DECLARE @itens TABLE (
        id_ledger VARCHAR(36), beneficiario NVARCHAR(200), vencimento DATE,
        valor_centavos BIGINT, status VARCHAR(20), classificacao VARCHAR(12)
    );

    INSERT INTO @itens
    SELECT
        b.id_ledger,
        COALESCE(b.beneficiario_nome, N'(beneficiario nao extraido)'),
        b.vencimento,
        b.valor_centavos,
        b.status,
        CASE WHEN b.vencimento IS NULL      THEN 'SEM_VENC'
             WHEN b.vencimento <  @dia      THEN 'ATRASADO'
             WHEN b.vencimento =  @dia      THEN 'VENCE_HOJE'
             ELSE 'FUTURO' END
    FROM dbo.boleto_ledger AS b
    WHERE b.status IN ('PENDENTE','APTO','BLOQUEADO')     -- PAGO/DESCARTADO nunca reaparecem
      AND (
            b.dia_operacional = @dia                       -- chegou hoje
         OR (@incluir_atraso = 1 AND b.vencimento < @dia)  -- ou venceu e ficou para tras
          );

    -- Cabecalho de controle. O agente e OBRIGADO a ecoar hash_lote e
    -- total_registros; a auditoria da resposta compara. Se ele responder de
    -- memoria, nao tem como acertar o hash.
    SELECT
        @dia                                        AS dia_operacional,
        COUNT(*)                                    AS total_registros,
        COALESCE(SUM(valor_centavos), 0)            AS soma_centavos,
        CONVERT(CHAR(16),
            HASHBYTES('SHA2_256',
                CONVERT(NVARCHAR(10), @dia) + N'|' +
                COALESCE(STRING_AGG(CONVERT(NVARCHAR(MAX), id_ledger) + N':' +
                                    CONVERT(NVARCHAR(20), valor_centavos), N'|')
                         WITHIN GROUP (ORDER BY id_ledger), N'')
            ), 2)                                   AS hash_lote
    FROM @itens;

    SELECT id_ledger, beneficiario, vencimento, valor_centavos, status, classificacao
    FROM @itens
    ORDER BY CASE classificacao WHEN 'ATRASADO' THEN 0 WHEN 'VENCE_HOJE' THEN 1
                                WHEN 'SEM_VENC' THEN 2 ELSE 3 END,
             vencimento, id_ledger;
END;
GO
