# TxLink NFS-e — versão Windows local

O TxLink executa na mesma máquina Windows em que o SAAM armazena XMLs e PDFs de
NFS-e. Ele importa os XMLs para um banco SQLite local, envia as notas pendentes
ao MySQL e organiza os PDFs na árvore oficial das empresas por competência.

```text
C:\SAAM\XML\XML NFSE -> SQLite taxlink_nfse -> MySQL nf_importada
C:\SAAM\sam\*.pdf -> X:\AGIR\Ano YYYY\Empresas\EMPRESA\MM\02.01. SERVICOS CONTRATADOS
```

O fluxo antigo de consultas ao ADN, certificados digitais, SFTP e APIs externas
não faz parte desta versão.

## Como a aplicação funciona

1. Consulta recursivamente o diretório definido em `pipeline.xml_directory`.
2. Compara caminho, tamanho e última modificação com o registro persistente no
   SQLite e ignora, sem abrir, os XMLs que já foram processados.
3. Lê somente XMLs novos ou substituídos e extrai fornecedor, CNPJ, descrição
   do serviço, número, chave de acesso, emissão, valor, evento e o conteúdo.
4. Insere ou atualiza os dados na tabela SQLite `taxlink_nfse`.
5. Marca notas novas ou alteradas com `enviado_mysql = 0`.
6. Envia os registros pendentes para `work7078_cont_app.nf_importada`.
7. Depois do `COMMIT` no MySQL, marca o registro com `enviado_mysql = 1`.
8. Quando `pdf_routing.enabled = true`, identifica a unidade pela pasta CNPJ,
   extrai do PDF a razão social e a emissão, e copia a nota para empresa/ano/mês.

A duplicidade é controlada pela `chave_acesso` no SQLite e pela
`nf_chave_acesso` no MySQL. Os XMLs de origem nunca são movidos ou excluídos.
O controle `taxlink_xml_processado` é preenchido na mesma transação da nota;
arquivos com falha não são marcados e voltam a ser tentados no ciclo seguinte.

## Mapa técnico do código

| Arquivo | Responsabilidade |
| --- | --- |
| `cli.py` | Recebe comandos e coordena cada ciclo da aplicação. |
| `config.py` | Carrega e valida `config.toml`, unidades e conexão MySQL. |
| `parser.py` | Interpreta XMLs de NFS-e e eventos sem depender do namespace. |
| `directory_importer.py` | Varre `CNPJ\Ano\Mês` e determina a unidade. |
| `pdf_router.py` | Extrai os campos dos PDFs, copia por competência e isola erros. |
| `storage.py` | Migra o SQLite, consolida notas e mantém a fila de envio. |
| `mysql_delivery.py` | Envia por UPSERT e confirma somente após o COMMIT. |
| `instance_lock.py` | Impede duas instâncias usando o mesmo SQLite. |
| `logging_setup.py` | Grava logs rotativos do processo. |
| `scripts/monitor.ps1` | Exibe indicadores sem alterar dados. |
| `scripts/install-task.ps1` | Instala a execução diária no Windows. |

### Estado da sincronização

`enviado_mysql` representa somente se o estado atual da nota foi confirmado no
MySQL:

```text
0 = nota nova ou alterada aguardando sincronização
1 = estado atual confirmado no MySQL
```

Quando chega um evento, a mesma linha recebe `codigo_evento`, tem sua `situacao`
atualizada e volta para `enviado_mysql = 0`. O envio continua usando
`INSERT ... ON DUPLICATE KEY UPDATE`: se a chave já existir, o próprio MySQL
executa a atualização. Isso mantém o fluxo idempotente e seguro para repetição.

`mysql_enviado_em` é um campo operacional do SQLite utilizado pelo monitor para
mostrar o horário do último COMMIT confirmado. Ele não é enviado à tabela
`nf_importada`.

### Reenvio completo para testes ou recuperação

Se `nf_importada` for esvaziada manualmente, o SQLite continuará considerando
as notas sincronizadas. Para reconstruir o MySQL sem editar o SQLite pelo DB
Browser, feche qualquer programa que esteja com o banco aberto e execute:

```powershell
taxlink-nfse --config config.toml resync-mysql
```

O comando altera as linhas enviadas para `enviado_mysql = 0` e tenta reenviá-las
na mesma execução. Se o MySQL estiver indisponível, elas permanecerão pendentes
para uma tentativa posterior com `sync-mysql`.

## Requisitos

- Windows;
- Git;
- Python 3.11 ou superior;
- acesso ao servidor MySQL;
- tabela `nf_importada` criada no banco `work7078_cont_app`;
- permissão de leitura no diretório dos XMLs;
- permissão de leitura/escrita na origem dos PDFs (erros são movidos);
- permissão de escrita no drive ou compartilhamento de destino dos PDFs;
- permissão de escrita nos diretórios `data` e `logs`.

## Instalação em outra máquina ou servidor

Antes da implantação, confirme que a versão atual foi commitada e enviada ao
repositório remoto. Alterações existentes apenas na máquina de desenvolvimento
não serão obtidas por um novo clone.

### 1. Clonar o projeto

```powershell
git clone https://github.com/Krt3xp/TxLink.git C:\TaxLink
cd C:\TaxLink\TxLink-Windows
git checkout main
```

### 2. Criar o ambiente Python

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .
```

### 3. Criar a configuração local

```powershell
Copy-Item config.example.toml config.toml
notepad config.toml
```

O diretório do SAAM pode conter quantas unidades e competências forem
necessárias:

```text
C:\SAAM\XML\XML NFSE\CNPJ DA UNIDADE\Ano\Mês\arquivo.xml
```

A busca é recursiva. A unidade é identificada primeiro pelo CNPJ do tomador no
XML. Em XMLs de evento sem tomador, o TxLink também reconhece o CNPJ ou o `code`
presente no caminho das subpastas.

`units.start_year` é configurado separadamente em cada unidade. Quando presente,
deve conter exatamente quatro dígitos. O TxLink considera as pastas de ano maiores
ou iguais a esse valor e percorre somente os dois anos mais recentes entre elas.
Por exemplo, com `start_year = 2024` e pastas de 2024 a 2027, somente 2026 e 2027
são visitadas.

Uma unidade habilitada sem `start_year` é ignorada com um aviso no log, sem
impedir as demais. Um valor presente mas inválido encerra a inicialização. Se
nenhuma unidade habilitada possuir um ano configurado, o TxLink também encerra
para evitar permanecer ativo sem processar arquivos.

Para PDFs, o primeiro diretório abaixo de `pdf_routing.source_directory` deve
ser o CNPJ da unidade, no formato `CNPJ\Ano\Mês\arquivo.pdf`. Esse diretório é
comparado a `units.tax_id`; qualquer CNPJ escrito dentro do PDF é ignorado. O
formato SAAM com um zero omitido na filial, como `0502960000368`, também é
normalizado para `05029600000368`.

`units.destination_name` define o nome exato da pasta da empresa. Se esse campo
for omitido, o TxLink usa `units.name`. A data de emissão extraída do PDF gera
`Ano YYYY` e o mês com dois dígitos. A estrutura ausente é criada automaticamente.

O padrão de duplicidade é `rename`: conteúdo idêntico é ignorado e um arquivo
diferente com o mesmo nome recebe um timestamp. `overwrite` e `skip` também são
aceitos. CNPJ sem cadastro é movido para
`erros\cnpj_desconhecido`; PDF ilegível ou sem os três campos obrigatórios vai
para `erros\pdf_invalido`. PDFs digitalizados como imagem, sem camada de texto,
são considerados inválidos; esta versão não executa OCR.

### 4. Configurar a senha do MySQL

A senha não deve ser gravada no `config.toml`. Para a sessão atual do
PowerShell:

```powershell
$env:TAXLINK_MYSQL_PASSWORD = "senha_mysql"
```

Para disponibilizá-la permanentemente ao usuário que executará o TxLink:

```powershell
[Environment]::SetEnvironmentVariable(
    "TAXLINK_MYSQL_PASSWORD",
    "senha_mysql",
    "User"
)
```

Depois de criar uma variável permanente, abra uma nova sessão do Windows ou do
PowerShell antes de executar a aplicação.

### 5. Inicializar e testar

```powershell
taxlink-nfse --config config.toml init-db
taxlink-nfse --config config.toml doctor
taxlink-nfse --config config.toml once
taxlink-nfse --config config.toml status
```

O comando `once` executa uma rodada completa: roteia os PDFs (se habilitado),
importa os XMLs e envia os registros pendentes ao MySQL.

Para testar as etapas separadamente:

```powershell
taxlink-nfse --config config.toml import-xml
taxlink-nfse --config config.toml route-pdf
taxlink-nfse --config config.toml sync-mysql
taxlink-nfse --config config.toml resync-mysql
```

Validação básica no MySQL:

```sql
SELECT COUNT(*) AS total
FROM nf_importada;

SELECT
    id,
    nf_numero,
    nf_fornecedor,
    nf_detalhe,
    nf_fornecedor_cnpj,
    nf_valor,
    nf_chave_acesso
FROM nf_importada
ORDER BY id DESC
LIMIT 20;
```

### 6. Executar continuamente

Durante a validação, o processo contínuo pode ser iniciado diretamente:

```powershell
taxlink-nfse --config config.toml run
```

O comando repete a importação e a sincronização no intervalo definido por
`pipeline.scan_interval_seconds`.

## Executável e tarefa agendada do Windows

Para gerar o executável e instalar a tarefa agendada:

```powershell
python -m pip install -r requirements.txt
.\scripts\build.ps1
.\scripts\install-task.ps1 -DailyAt "02:00" -StartNow -Force
```

A tarefa executa o comando `once` diariamente no horário local informado em
`-DailyAt`, no formato `HH:mm`. O horário padrão é `02:00`; `-StartNow` também
executa uma rodada imediatamente após a instalação e pode ser omitido. Como a
tarefa usa uma conta interativa, o usuário que a instalou precisa estar conectado
ao Windows no momento da execução.

`pipeline.scan_interval_seconds` é usado somente pelo comando contínuo `run` e
não interfere na tarefa diária.

## Monitor PowerShell

O painel exibe a disponibilidade do diretório, o XML alterado mais recentemente,
os totais do SQLite, as pendências e o último envio confirmado ao MySQL:

```powershell
.\scripts\monitor.ps1
```

Também é possível abrir o painel com dois cliques em `Abrir-Monitor.cmd`.

Por padrão, a tela é atualizada a cada 30 segundos. Para escolher outro
intervalo:

```powershell
.\scripts\monitor.ps1 -RefreshSeconds 30
```

O painel é apenas de consulta e pode permanecer aberto enquanto a tarefa do
TxLink executa em segundo plano. Os horários operacionais gravados em UTC são
convertidos para o fuso horário local do Windows na exibição.

## Comandos disponíveis

```powershell
taxlink-nfse --config config.toml init-db
taxlink-nfse --config config.toml import-xml
taxlink-nfse --config config.toml route-pdf
taxlink-nfse --config config.toml sync-mysql
taxlink-nfse --config config.toml resync-mysql
taxlink-nfse --config config.toml once
taxlink-nfse --config config.toml run
taxlink-nfse --config config.toml status
taxlink-nfse --config config.toml doctor
```

| Comando | Finalidade |
| --- | --- |
| `init-db` | Cria ou atualiza a estrutura do SQLite. |
| `import-xml` | Importa os XMLs para o SQLite. |
| `route-pdf` | Lê e copia os PDFs do SAM para empresa/ano/mês. |
| `sync-mysql` | Envia ao MySQL os registros com `enviado_mysql = 0`. |
| `resync-mysql` | Marca todas as notas como pendentes e as reenvia ao MySQL. |
| `once` | Roteia PDFs, importa XMLs e sincroniza o MySQL uma vez. |
| `run` | Mantém o fluxo em execução contínua. |
| `status` | Exibe a situação dos registros locais. |
| `doctor` | Verifica configuração, diretórios, SQLite e conexão MySQL. |

## Estrutura SQLite

```sql
CREATE TABLE IF NOT EXISTS taxlink_nfse (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    fornecedor       TEXT,
    cnpj_fornecedor  TEXT,
    cnpj_unidade     TEXT,
    nf_detalhe       TEXT,
    chave_acesso     TEXT NOT NULL,
    codigo_evento    TEXT,
    numero_nota      TEXT,
    emissao          TEXT,
    valor_nfs        NUMERIC,
    arquivo_xml      BLOB,
    nsu              INTEGER,
    situacao         TEXT NOT NULL DEFAULT 'NORMAL',
    enviado_mysql    INTEGER NOT NULL DEFAULT 1,
    mysql_enviado_em TEXT,
    nota_fiscal_id   INTEGER,
    importado_em     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    atualizado_em    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE UNIQUE INDEX uk_taxlink_chave
    ON taxlink_nfse(chave_acesso);

CREATE TABLE IF NOT EXISTS taxlink_xml_processado (
    caminho_relativo TEXT PRIMARY KEY COLLATE NOCASE,
    tamanho_bytes    INTEGER NOT NULL,
    modificado_ns    INTEGER NOT NULL,
    processado_em    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
```

`taxlink_xml_processado` guarda somente metadados dos arquivos concluídos. Na
primeira execução apó a criação dessa tabela, os XMLs existentes são lidos para
preencher o controle. Nos ciclos seguintes, arquivos com a mesma assinatura são
contabilizados como `skipped` e não são abertos novamente.

A estrutura sugerida para a tabela MySQL está em
`scripts/create-nf-importada-mysql.sql`. O envio utiliza
`INSERT ... ON DUPLICATE KEY UPDATE`.

O campo `taxlink_nfse.fornecedor` do SQLite é enviado para
`nf_importada.nf_fornecedor` no MySQL. Depois de adicionar essa coluna a uma
tabela MySQL que já possua notas, execute uma única vez no SQLite:

```sql
UPDATE taxlink_nfse
SET enviado_mysql = 0
WHERE fornecedor IS NOT NULL
  AND TRIM(fornecedor) <> '';
```

Em seguida, execute `taxlink-nfse --config config.toml sync-mysql`. O UPSERT
preencherá `nf_fornecedor` nas notas existentes e o TxLink voltará a marcar os
registros como enviados.

O campo `taxlink_nfse.nf_detalhe` armazena a descrição do serviço. No leiaute
nacional, o valor é extraído de `xDescServ`; layouts alternativos também podem
usar `Discriminacao` ou `DescricaoServico`. O mesmo conteúdo é enviado para
`nf_importada.nf_detalhe`.

## Arquivos que não são enviados pelo Git

O clone transfere apenas o código da aplicação. Estes itens devem ser criados,
configurados ou copiados separadamente:

- `config.toml`;
- variável com a senha do MySQL;
- banco `data\taxlink-nfse.sqlite3`;
- diretório e arquivos XML;
- arquivos de log.

Em uma instalação nova, `init-db` cria um SQLite vazio. Para migrar o histórico
de outra máquina, pare o TxLink antes de copiar o arquivo SQLite existente.
