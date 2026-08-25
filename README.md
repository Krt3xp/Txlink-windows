# TxLink NFS-e para Windows

O TxLink processa documentos fiscais gerados pelo SAAM. A aplicação importa
XMLs para um SQLite local, envia pendências ao MySQL e copia PDFs para a
estrutura contábil oficial por empresa e competência.

## Fluxo principal

O comando `once` executa uma rodada nesta ordem:

1. importar os XMLs do SAAM;
2. inserir ou atualizar os dados no SQLite;
3. enviar as pendências ao MySQL;
4. processar e copiar os PDFs.

Uma falha de conexão com o MySQL mantém os registros pendentes no SQLite e não
impede a etapa de PDFs. O código de saída sinaliza a falha para permitir novas
tentativas pelo Agendador do Windows.

XMLs já processados são identificados por caminho, tamanho e data de alteração.
Arquivos inalterados são ignorados nas varreduras seguintes. Quando
`start_year` é configurado, a busca de XML considera os dois anos mais recentes
disponíveis a partir dele.

## Roteamento dos PDFs

Estrutura esperada na origem:

```text
C:\SAAM\PDF\CNPJ\ANO\MÊS\arquivo.pdf
```

Exemplo estrutural:

```text
C:\SAAM\PDF\00000000000100\2026\Agosto\arquivo.pdf
```

O primeiro diretório abaixo de `C:\SAAM\PDF` é comparado com o CNPJ e o código
das unidades configuradas. Quando essa pasta não identifica a unidade, o
roteador procura um CNPJ correspondente no texto do PDF.

A data de emissão extraída do documento determina o ano e o mês de destino:

```text
X:\AGIR\Ano YYYY\Empresas\EMPRESA\MM\02.01. SERVICOS CONTRATADOS\arquivo.pdf
```

Regras de segurança:

- o PDF original permanece na origem;
- CNPJ sem mapeamento é ignorado;
- falhas de leitura são registradas no log;
- um arquivo existente com conteúdo idêntico é considerado inalterado;
- um arquivo de mesmo nome com conteúdo diferente não é sobrescrito;
- a cópia só é autorizada quando a pasta final, inclusive após resolver links
  ou junctions, chama-se exatamente `02.01. SERVICOS CONTRATADOS`.

Cada cópia concluída registra origem, destino, CNPJ, razão social e data de
emissão.

## Configuração

Crie a configuração a partir do modelo:

```powershell
Copy-Item config.example.toml config.toml
```


## Instalação

O instalador `TxLink-NFSe-Setup.exe` copia os arquivos necessários, cria a
configuração, valida o ambiente e pode registrar a tarefa diária no Windows.

Para desenvolvimento:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .
```

Inicialização e diagnóstico:

```powershell
taxlink-nfse --config config.toml init-db
taxlink-nfse --config config.toml doctor
taxlink-nfse --config config.toml once
taxlink-nfse --config config.toml status
```

## Comandos

| Comando | Finalidade |
| --- | --- |
| `init-db` | Cria ou atualiza o SQLite. |
| `import-xml` | Importa somente os XMLs. |
| `sync-mysql` | Envia as pendências ao MySQL. |
| `resync-mysql` | Reabre e reenvia todos os registros. |
| `route-pdf` | Processa somente os PDFs. |
| `once` | Executa XML → SQLite → MySQL → PDF uma vez. |
| `run` | Repete o fluxo pelo intervalo configurado. |
| `run-daily` | Mantém uma tentativa por data local. |
| `status` | Exibe os indicadores do SQLite. |
| `doctor` | Verifica configuração, diretórios, SQLite e MySQL. |

## Agendamento e monitoramento

A tarefa diária pode ser registrada pelo instalador ou pelo script:

```powershell
.\scripts\install-task.ps1 -DailyAt "02:00"
```

O monitor é iniciado por `Abrir-Monitor.cmd` ou:

```powershell
.\scripts\monitor.ps1
```

Os logs são gravados no caminho definido por `pipeline.log_path`.

## Build

Para gerar os executáveis e o instalador:

```powershell
python -m pip install -r requirements.txt
.\scripts\build-installer.ps1
```

Os artefatos são gerados em `dist`.
