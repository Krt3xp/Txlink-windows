-- Contrato esperado no banco work7078_cont_app.
-- O TxLink nao executa este arquivo; ele apenas faz UPSERT na tabela existente.
-- A chave unica abaixo e essencial para impedir duplicidade e transformar o
-- INSERT ... ON DUPLICATE KEY UPDATE em uma atualizacao quando a nota ja existe.

CREATE TABLE IF NOT EXISTS nf_importada (
    id INT AUTO_INCREMENT NOT NULL,
    nf_unidade_cnpj VARCHAR(20),
    nf_fornecedor_cnpj VARCHAR(20),
    -- Nome/razao social extraido do xNome do prestador no XML.
    nf_fornecedor VARCHAR(250),
    -- Descricao detalhada do servico, normalmente extraida de xDescServ.
    nf_detalhe TEXT,
    nf_numero VARCHAR(20),
    nf_emissao DATETIME,
    nf_valor DOUBLE,
    nf_chave_acesso VARCHAR(50) NOT NULL,
    -- Eventos atualizam esta coluna na mesma linha consolidada da nota.
    nf_cod_evento VARCHAR(30),
    nf_xml TEXT,
    nf_dispensada BOOLEAN DEFAULT 0,
    fornecedor_id INT,
    contrato_id INT,
    nf_competencia DATE,
    nota_fiscal_id INT,
    system_unit_id INT,
    PRIMARY KEY (id),
    UNIQUE KEY nf_chave_acesso (nf_chave_acesso)
) ENGINE=InnoDB DEFAULT CHARSET=utf8 COLLATE=utf8_unicode_ci;
