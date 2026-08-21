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
    root: Path, *, mysql_enabled: bool = False, start_year: int = 2026
) -> AppConfig:
    """Cria um TOML temporário válido e devolve sua configuração carregada."""
    config_path = root / "config.toml"
    config_path.write_text(
        f"""
[pipeline]
database_path = "data/test.sqlite3"
log_path = "logs/test.log"
xml_directory = "xml"
scan_interval_seconds = 1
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
code = "u1"
tax_id = "05.029.600/0003-68"
name = "Unidade Teste"
enabled = true
start_year = {start_year}
""".strip(),
        encoding="utf-8",
    )
    return AppConfig.load(config_path)
