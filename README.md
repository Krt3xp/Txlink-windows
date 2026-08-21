# TxLink NFS-e — versão Windows local

O TxLink executa na mesma máquina Windows em que o SAAM armazena os XMLs de
NFS-e. Ele importa os arquivos para um banco SQLite local e envia as notas
pendentes para a tabela `nf_importada` do MySQL.

```text
C:\SAAM\XML\XML NFSE -> SQLite taxlink_nfse -> MySQL nf_importada
```

O fluxo antigo de consultas ao ADN, certificados digitais, SFTP e APIs externas
não faz parte desta versão.

## Como a aplicação funciona

1. Consulta recursivamente o diretório definido em `pipeline.xml_directory`.
2. Lê os XMLs e extrai fornecedor, CNPJ, descrição do serviço, número, chave de
   acesso, emissão, valor, evento e o conteúdo integral do arquivo.
3. Insere ou atualiza os dados na tabela SQLite `taxlink_nfse`.
4. Marca notas novas ou alteradas com `enviado_mysql = 0`.
5. Envia apenas registros pendentes que já possuam número da nota para
   `work7078_cont_app.nf_importada`.
6. Depois do `COMMIT` no MySQL, marca o registro com `enviado_mysql = 1`.

A duplicidade é controlada no SQLite pela combinação
`(chave_acesso, system_unit_id)` e no MySQL pela chave única de
`nf_chave_acesso`. Os XMLs de origem nunca são movidos ou excluídos.

## Mapa técnico do código

| Arquivo | Responsabilidade |
| --- | --- |
| `cli.py` | Recebe comandos e coordena cada ciclo da aplicação. |
| `config.py` | Carrega e valida `config.toml`, unidades e conexão MySQL. |
| `parser.py` | Interpreta XMLs de NFS-e e eventos sem depender do namespace. |
| `directory_importer.py` | Varre `CNPJ\Ano\Mês` e determina a unidade. |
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

Se o evento chegar antes do XML principal, a linha parcial permanece no SQLite
com `enviado_mysql = 0`, mas não é enviada. Quando a nota chegar e preencher
`numero_nota`, a linha consolidada se torna elegível para a próxima sincronização.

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

- Windows 10/11 ou Windows Server;
- acesso de leitura ao diretório de XMLs do SAAM;
- acesso ao MySQL e tabela `nf_importada`, quando o envio estiver habilitado;
- uma conta do Windows com permissão para executar a tarefa agendada.

Git e Python são necessários somente para desenvolvimento e geração de uma
nova versão do instalador. Eles não são necessários na máquina de destino.

## Instalação em outra máquina ou servidor

1. Copie somente `TxLink-NFSe-Setup.exe` para a máquina.
2. Abra o arquivo com dois cliques e autorize a elevação do Windows.
3. Informe a pasta do SAAM, o horário diário, o MySQL e a unidade.
4. Quando solicitado, informe a credencial da conta do Windows que executará
   a tarefa mesmo sem uma sessão aberta.

O assistente instala em `C:\TaxLink` por padrão, cria o `config.toml`, guarda a
senha do MySQL fora desse arquivo, valida o ambiente e registra a tarefa diária.
Se já existir uma configuração, ele pede confirmação e cria um backup antes de
substituí-la. Git e Python não são necessários nesse procedimento.

## Instalação manual para desenvolvimento

Este roteiro é necessário somente para alterar ou depurar o código-fonte.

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

Exemplo dos principais campos:

```toml
[pipeline]
database_path = "data/taxlink-nfse.sqlite3"
log_path = "logs/taxlink-nfse.log"
xml_directory = 'C:\SAAM\XML\XML NFSE'
scan_interval_seconds = 60
recursive = true

[mysql]
enabled = true
host = "127.0.0.1"
port = 3306
database = "work7078_cont_app"
username = "usuario_mysql"
password_env = "TAXLINK_MYSQL_PASSWORD"
table = "nf_importada"

[[units]]
code = "HUGOL"
system_unit_id = 1
tax_id = "05.029.600/0003-68"
```

Cada `system_unit_id` configurado deve existir na tabela `system_unit` do banco
de destino. É possível conferir os IDs disponíveis com:

```sql
SELECT id, name
FROM system_unit
ORDER BY id;
```

O diretório do SAAM pode conter quantas unidades e competências forem
necessárias:

```text
C:\SAAM\XML\XML NFSE\CNPJ DA UNIDADE\Ano\Mês\arquivo.xml
```

A busca é recursiva. A unidade é identificada primeiro pelo CNPJ do tomador no
XML. Em XMLs de evento sem tomador, o TxLink também reconhece o CNPJ, o `code`
ou o `system_unit_id` presente no caminho das subpastas.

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

O comando `once` executa uma rodada completa: importa os XMLs e envia os
registros pendentes ao MySQL.

Para testar as etapas separadamente:

```powershell
taxlink-nfse --config config.toml import-xml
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
    nf_chave_acesso,
    system_unit_id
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

## Gerar uma nova versão do instalador

Na máquina de desenvolvimento:

```powershell
python -m pip install -r requirements.txt
.\scripts\build-installer.ps1
```

O arquivo pronto será criado em `dist\TxLink-NFSe-Setup.exe`. Ele já incorpora os
executáveis da aplicação, os scripts de administração, o DDL e a documentação.
A tarefa usa `LogonType Password`: a credencial é solicitada durante a instalação
e a execução funciona sem uma sessão aberta e com acesso à rede.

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
| `sync-mysql` | Envia registros com `enviado_mysql = 0` e número da nota preenchido. |
| `resync-mysql` | Marca todas as notas como pendentes e as reenvia ao MySQL. |
| `once` | Executa uma importação e uma sincronização. |
| `run` | Mantém o fluxo em execução contínua. |
| `status` | Exibe a situação dos registros locais. |
| `doctor` | Verifica configuração, diretórios, SQLite e conexão MySQL. |

## Estrutura SQLite

```sql
CREATE TABLE IF NOT EXISTS taxlink_nfse (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    system_unit_id   INTEGER NOT NULL,
    fornecedor       TEXT,
    cnpj_fornecedor  TEXT,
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

CREATE UNIQUE INDEX uk_taxlink_chave_unit
    ON taxlink_nfse(chave_acesso, system_unit_id);
```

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

Os campos `nf_unidade_cnpj` e `nf_fornecedor_cnpj` são enviados ao MySQL no
formato `00.000.000/0000-00`. Internamente, a aplicação mantém somente os
dígitos para identificar e comparar unidades sem depender de pontuação.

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
