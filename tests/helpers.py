"""XMLs mínimos e fábrica de configuração compartilhados pelos testes.

Os arquivos existem apenas em memória ou em diretórios temporários; a suíte não
usa os XMLs reais do SAAM nem os bancos de produção.
"""

from __future__ import annotations

from pathlib import Path

from taxlink_nfse.config import AppConfig


NFSE_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse">
  <infNFSe Id="NFS330455705029600000368000000000000000000000001">
    <nNFSe>12345</nNFSe>
    <DPS>
      <infDPS>
        <serie>90001</serie>
        <dhEmi>2026-07-20T10:30:00-03:00</dhEmi>
        <prest><CNPJ>28524508000108</CNPJ><xNome>Fornecedor Teste</xNome></prest>
        <toma><CNPJ>05029600000368</CNPJ><xNome>Unidade Teste</xNome></toma>
        <serv><cServ><xDescServ>Servi&#231;o mensal de impress&#227;o</xDescServ></cServ></serv>
        <valores><vServPrest><vServ>1500.45</vServ></vServPrest></valores>
      </infDPS>
    </DPS>
  </infNFSe>
</NFSe>
"""


CANCELLATION_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<evento xmlns="http://www.sped.fazenda.gov.br/nfse">
  <infEvento>
    <pedRegEvento><infPedReg>
      <dhEvento>2026-07-28T09:59:24-03:00</dhEvento>
      <chNFSe>330455705029600000368000000000000000000000001</chNFSe>
      <e101101><xDesc>Cancelamento de NFS-e</xDesc></e101101>
    </infPedReg></pedRegEvento>
  </infEvento>
</evento>
"""


def write_config(
    root: Path,
    *,
    mysql_enabled: bool = False,
    xml_enabled: bool = True,
    pdf_enabled: bool = False,
    unit_xml_enabled: bool | None = None,
    unit_pdf_enabled: bool | None = None,
    start_year: int | None = 2026,
    tax_id: str = "05.029.600/0003-68",
    pdf_destination_path: str = (
        "archive/AGIR/YYYY/Empresas/AGIR 03 - Unidade Teste/MM/"
        "02.01. SERVICOS CONTRATADOS"
    ),
) -> AppConfig:
    """Cria um TOML temporário válido e devolve sua configuração carregada."""
    config_path = root / "config.toml"
    unit_xml_enabled = xml_enabled if unit_xml_enabled is None else unit_xml_enabled
    unit_pdf_enabled = pdf_enabled if unit_pdf_enabled is None else unit_pdf_enabled
    start_year_line = f"start_year = {start_year}" if start_year is not None else ""
    config_path.write_text(
        f"""
[pipeline]
database_path = "data/test.sqlite3"
log_path = "logs/test.log"
scan_interval_seconds = 1
daily_run_time = "02:00"

[xml_router]
enabled = {str(xml_enabled).lower()}
source_directory = "xml"
recursive = true

[pdf_router]
enabled = {str(pdf_enabled).lower()}
source_directory = "pdf"
recursive = true

[mysql]
enabled = {str(mysql_enabled).lower()}
host = "mysql.local"
database = "work7078_cont_app"
username = "taxlink"
password_env = "TEST_MYSQL_PASSWORD"
table = "nf_importada"
batch_size = 2

[[units]]
system_unit_id = 7
tax_id = "{tax_id}"
name = "Unidade Teste"
xml_enabled = {str(unit_xml_enabled).lower()}
pdf_enabled = {str(unit_pdf_enabled).lower()}
pdf_destination_path = "{pdf_destination_path}"
{start_year_line}
""".strip(),
        encoding="utf-8",
    )
    return AppConfig.load(config_path)
