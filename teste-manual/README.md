# Cenário manual de XMLs

Este conjunto é totalmente fictício e utiliza um SQLite separado do banco
principal. Ele valida três entradas, processadas pela ordem dos nomes:

1. `01-nota-normal.xml`: cria a nota `TESTE-0001` com valor `123,45`;
2. `02-evento-da-nota-normal.xml`: cancela a nota anterior com o evento `101101`;
3. `03-evento-de-nota-ainda-nao-recebida.xml`: registra o evento `105102` para
   uma chave cujo XML de nota ainda não chegou.

## Executar sem MySQL

Na raiz de `TxLink-Windows`, com a `.venv` ativada:

```powershell
taxlink-nfse --config teste-manual/config.teste.toml init-db
taxlink-nfse --config teste-manual/config.teste.toml import-xml
taxlink-nfse --config teste-manual/config.teste.toml status
```

Resultado esperado da primeira importação:

```text
scanned=3, inserted=2, updated=1, events=2, failed=0
total=2, pendentes=2
```

Ao repetir `import-xml`, o resultado esperado é `unchanged=3`, demonstrando que
os mesmos arquivos não geram novas atualizações nem duplicidades.

O SQLite de teste será criado em:

```text
teste-manual/data/taxlink-teste.sqlite3
```

Consulte os resultados no DB Browser usando:

```sql
SELECT
    chave_acesso,
    numero_nota,
    fornecedor,
    nf_detalhe,
    codigo_evento,
    situacao,
    enviado_mysql,
    length(arquivo_xml) AS tamanho_xml
FROM taxlink_nfse
ORDER BY id;
```

Resultado funcional esperado:

- primeira chave: mantém o XML da nota e fica `CANCELADA`, código `101101`;
- segunda chave: fica `SUBSTITUIDA`, código `105102`, sem número/fornecedor até
  o XML principal chegar; por enquanto seu BLOB contém o XML do evento.

## Testar o MySQL local conscientemente

Os documentos possuem fornecedor e número claramente identificados como teste.
Para enviá-los ao MySQL local, altere temporariamente `mysql.enabled` para
`true`, configure `TAXLINK_MYSQL_PASSWORD` e execute:

```powershell
taxlink-nfse --config teste-manual/config.teste.toml sync-mysql
```

As chaves sintéticas são:

```text
52260899999999000199550010000000011000000010
52260899999999000199550010000000021000000020
```

Para removê-las depois do teste, execute no MySQL:

```sql
DELETE FROM nf_importada
WHERE nf_chave_acesso IN (
    '52260899999999000199550010000000011000000010',
    '52260899999999000199550010000000021000000020'
);
```
