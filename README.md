# TxLink NFS-e para Windows

O TxLink processa documentos fiscais gerados pelo SAAM. A aplicação importa
XMLs para um SQLite local, envia pendências ao portal Contratos.net e move PDFs para a
estrutura contábil oficial por empresa e competência.

## Fluxo principal

O comando `once` executa uma rodada nesta ordem:

1. importar os XMLs do SAAM;
2. inserir ou atualizar os dados no SQLite;
3. enviar as pendências ao portal Contratos.net;
4. processar e mover os PDFs.

Cada integração respeita sua própria opção `enabled`. Para executar somente os
PDFs, use `xml_router.enabled = false`, `mysql.enabled = false` e
`pdf_router.enabled = true`.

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

O primeiro diretório abaixo de `C:\SAAM\PDF` deve ser exclusivamente o CNPJ da
unidade, com ou sem pontuação. O CNPJ presente no conteúdo do PDF não é analisado
para identificar o tomador. PDFs na raiz ou em uma pasta sem CNPJ configurado são
ignorados e permanecem na origem.

A data de emissão extraída do documento determina o ano e o mês de destino:

```text
X:\AGIR\Ano 2026\Empresas\EMPRESA\08\02.01. SERVICOS CONTRATADOS\arquivo.pdf
```

Cada unidade define o caminho completo usando os marcadores `YYYY` e `MM`:

```toml
pdf_destination_path = 'X:\AGIR\YYYY\Empresas\EMPRESA\MM\02.01. SERVICOS CONTRATADOS'
```

No nível de `YYYY`, o roteador reutiliza uma pasta que contenha o ano isolado,
como `Ano 2026` ou `Exercício 2026`. No nível de `MM`, reutiliza uma pasta que
contenha o mês com dois dígitos, como `08`, `08 - AGOSTO` ou `Mês 08`. Se não
encontrar uma pasta, cria `Ano YYYY` ou `MM`; se encontrar mais de uma, registra
uma ambiguidade e não move o arquivo.

Regras de segurança:

- o PDF original é removido da origem somente após chegar ao destino;
- CNPJ sem mapeamento é ignorado;
- falhas de leitura ou movimentação são registradas no log e preservam a origem;
- um destino com conteúdo idêntico conclui a movimentação removendo a origem;
- um arquivo de mesmo nome com conteúdo diferente não é sobrescrito;
- a movimentação só é autorizada quando a pasta final, inclusive após resolver links
  ou junctions, chama-se exatamente `02.01. SERVICOS CONTRATADOS`.

Cada movimentação concluída registra origem, destino, CNPJ, razão social e data de
emissão.

## Configuração

Crie a configuração a partir do modelo:

```powershell
Copy-Item config.example.toml config.toml
```

A origem dos XMLs fica em uma seção independente:

```toml
[xml_router]
enabled = true
source_directory = 'C:\SAAM\XML\XML NFSE'
recursive = true
```

Quando `enabled = false`, a pasta não é acessada e sua ausência não causa falha
no ciclo nem no comando `doctor`.

Cada unidade escolhe separadamente de quais fluxos participa:

```toml
[[units]]
tax_id = "05.029.600/0003-68"
name = "HUGOL"
xml_enabled = true
pdf_enabled = false
```

O `tax_id` aceita CNPJ com ou sem máscara, por exemplo
`05.029.600/0003-68` ou `05029600000368`. Os dois formatos são equivalentes
nas buscas de XML e PDF.

- `xml_enabled = true` inclui a unidade na leitura e importação de XMLs.
- `pdf_enabled = true` inclui a unidade no roteamento de PDFs e exige
  `pdf_destination_path`.
- unidades com `pdf_enabled = false` têm seus PDFs ignorados, com o motivo
  identificado no log pelo CNPJ da empresa.
- ambas podem ser `true`, somente uma pode ser `true`, ou ambas podem ser
  `false`.

As opções gerais de `[xml_router]` e `[pdf_router]` precisam estar habilitadas
para que as respectivas unidades sejam processadas.
Uma configuração é válida quando ao menos uma unidade habilita XML ou PDF;
não é necessário que cada roteador habilitado tenha uma unidade correspondente.
Ao menos um dos serviços globais, `[xml_router]` ou `[pdf_router]`, também deve
estar habilitado.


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
| `sync-mysql` | Envia as pendências ao portal Contratos.net. |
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

Os logs detalhados são gravados somente no caminho definido por
`pipeline.log_path`; o console exibe apenas os resumos das execuções.

## Build

Para gerar os executáveis e o instalador:

```powershell
python -m pip install -r requirements.txt
.\scripts\build-installer.ps1
```

Os artefatos são gerados em `dist`.
