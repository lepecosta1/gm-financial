-- =====================================================================
-- 01_ledger.sql - o livro-razao dos boletos.
--
-- O agente NAO tem memoria. Esta tabela tem. Todo boleto que entra vira
-- uma linha aqui, com identidade estavel, e nunca mais e "lido de novo":
-- e consultado.
--
-- Dialeto: T-SQL (Azure SQL / SQL Server / Dataverse via SQL endpoint).
-- =====================================================================

CREATE TABLE dbo.boleto_ledger
(
    id_ledger            VARCHAR(36)     NOT NULL,   -- blt_<sha256[:32]> da linha digitavel
    linha_digitavel      CHAR(47)        NOT NULL,
    codigo_barras        CHAR(44)        NOT NULL,

    banco                CHAR(3)         NOT NULL,
    beneficiario_nome    NVARCHAR(200)   NULL,
    beneficiario_doc     VARCHAR(14)     NULL,       -- CNPJ/CPF so digitos
    vencimento           DATE            NULL,       -- fator ja resolvido no ciclo correto
    valor_centavos       BIGINT          NOT NULL,

    -- Proveniencia: sem isto nao ha auditoria nem como achar a origem do lixo.
    origem_tipo          VARCHAR(20)     NOT NULL,   -- EMAIL | SHAREPOINT | UPLOAD
    origem_ref           NVARCHAR(400)   NOT NULL,   -- messageId ou driveItem.id
    origem_recebido_em   DATETIMEOFFSET  NOT NULL,   -- quando CHEGOU, nao quando foi lido
    arquivo_hash         CHAR(64)        NOT NULL,   -- sha256 do PDF

    -- Ciclo de vida. O filtro do dia usa dia_operacional, nao "hoje" implicito.
    dia_operacional      DATE            NOT NULL,   -- data America/Sao_Paulo da ingestao
    status               VARCHAR(20)     NOT NULL,   -- PENDENTE|APTO|BLOQUEADO|PAGO|DESCARTADO
    motivo_bloqueio      NVARCHAR(400)   NULL,

    validacao_dv_ok      BIT             NOT NULL,
    confianca_ocr        DECIMAL(5,4)    NULL,       -- 0..1, vindo do AI Builder

    criado_em            DATETIMEOFFSET  NOT NULL CONSTRAINT DF_ledger_criado DEFAULT SYSDATETIMEOFFSET(),
    atualizado_em        DATETIMEOFFSET  NOT NULL CONSTRAINT DF_ledger_atualiz DEFAULT SYSDATETIMEOFFSET(),
    pago_em              DATETIMEOFFSET  NULL,

    CONSTRAINT PK_boleto_ledger PRIMARY KEY (id_ledger),
    CONSTRAINT CK_ledger_status CHECK (status IN ('PENDENTE','APTO','BLOQUEADO','PAGO','DESCARTADO')),
    CONSTRAINT CK_ledger_valor  CHECK (valor_centavos >= 0)
);
GO

-- O boleto e unico pela linha digitavel. Esta constraint e a diferenca entre
-- "pagou duas vezes" e "nao pagou duas vezes".
CREATE UNIQUE INDEX UX_ledger_linha ON dbo.boleto_ledger (linha_digitavel);
GO

CREATE INDEX IX_ledger_dia_status ON dbo.boleto_ledger (dia_operacional, status)
    INCLUDE (vencimento, valor_centavos, beneficiario_nome);
GO

-- Trilha imutavel. Auditoria interna vai pedir. Nao e opcional em banco.
CREATE TABLE dbo.boleto_ledger_evento
(
    id_evento        BIGINT IDENTITY(1,1) PRIMARY KEY,
    id_ledger        VARCHAR(36)    NOT NULL,
    ocorrido_em      DATETIMEOFFSET NOT NULL CONSTRAINT DF_evt_em DEFAULT SYSDATETIMEOFFSET(),
    ator             NVARCHAR(200)  NOT NULL,  -- UPN da pessoa ou 'flow:ingestao-boletos'
    status_anterior  VARCHAR(20)    NULL,
    status_novo      VARCHAR(20)    NOT NULL,
    detalhe          NVARCHAR(MAX)  NULL
);
GO


-- =====================================================================
-- Ingestao idempotente.
-- Reprocessar a mesma caixa de entrada 10x produz o MESMO estado.
-- Boleto ja PAGO nunca volta para a fila, mesmo que o PDF reapareca.
-- =====================================================================
CREATE OR ALTER PROCEDURE dbo.sp_ingerir_boleto
    @id_ledger          VARCHAR(36),
    @linha_digitavel    CHAR(47),
    @codigo_barras      CHAR(44),
    @banco              CHAR(3),
    @beneficiario_nome  NVARCHAR(200),
    @beneficiario_doc   VARCHAR(14),
    @vencimento         DATE,
    @valor_centavos     BIGINT,
    @origem_tipo        VARCHAR(20),
    @origem_ref         NVARCHAR(400),
    @origem_recebido_em DATETIMEOFFSET,
    @arquivo_hash       CHAR(64),
    @dia_operacional    DATE,
    @validacao_dv_ok    BIT,
    @confianca_ocr      DECIMAL(5,4)
AS
BEGIN
    SET NOCOUNT ON;

    DECLARE @status VARCHAR(20), @motivo NVARCHAR(400);

    IF @validacao_dv_ok = 0
        SELECT @status = 'BLOQUEADO', @motivo = N'Digito verificador invalido: OCR falhou ou boleto adulterado.';
    ELSE IF @confianca_ocr IS NOT NULL AND @confianca_ocr < 0.90
        SELECT @status = 'BLOQUEADO', @motivo = N'Confianca de extracao abaixo de 0,90. Conferencia humana obrigatoria.';
    ELSE
        SELECT @status = 'PENDENTE', @motivo = NULL;

    MERGE dbo.boleto_ledger AS alvo
    USING (SELECT @id_ledger AS id_ledger) AS fonte
        ON alvo.id_ledger = fonte.id_ledger

    -- Ja existe: e o MESMO boleto chegando de novo. Nao duplica, nao ressuscita.
    WHEN MATCHED AND alvo.status NOT IN ('PAGO','DESCARTADO') THEN
        UPDATE SET
            alvo.origem_recebido_em = CASE WHEN @origem_recebido_em < alvo.origem_recebido_em
                                           THEN @origem_recebido_em ELSE alvo.origem_recebido_em END,
            alvo.atualizado_em      = SYSDATETIMEOFFSET()

    WHEN NOT MATCHED BY TARGET THEN
        INSERT (id_ledger, linha_digitavel, codigo_barras, banco,
                beneficiario_nome, beneficiario_doc, vencimento, valor_centavos,
                origem_tipo, origem_ref, origem_recebido_em, arquivo_hash,
                dia_operacional, status, motivo_bloqueio, validacao_dv_ok, confianca_ocr)
        VALUES (@id_ledger, @linha_digitavel, @codigo_barras, @banco,
                @beneficiario_nome, @beneficiario_doc, @vencimento, @valor_centavos,
                @origem_tipo, @origem_ref, @origem_recebido_em, @arquivo_hash,
                @dia_operacional, @status, @motivo, @validacao_dv_ok, @confianca_ocr);

    SELECT id_ledger, status, motivo_bloqueio, dia_operacional
    FROM dbo.boleto_ledger WHERE id_ledger = @id_ledger;
END;
GO
