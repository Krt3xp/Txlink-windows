-- Contrato esperado no banco work7078_cont_app.
-- O TxLink nao executa este arquivo; ele apenas faz UPSERT na tabela existente.

CREATE TABLE IF NOT EXISTS nf_importada (
    id INT AUTO_INCREMENT NOT NULL,
    nf_unidade_cnpj VARCHAR(20),
    nf_fornecedor_cnpj VARCHAR(20),
    nf_fornecedor VARCHAR(250),
    nf_numero VARCHAR(20),
    nf_emissao DATETIME,
    nf_valor DOUBLE,
    nf_chave_acesso VARCHAR(50) NOT NULL,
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
