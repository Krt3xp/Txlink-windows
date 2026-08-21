"""Testes da leitura e normalização do arquivo de configuração."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from taxlink_nfse.config import AppConfig, format_cnpj
from tests.helpers import write_config


class ConfigTests(unittest.TestCase):
    """Confirma caminhos, unidades e destino MySQL definidos pelo TOML."""

    def test_loads_pipeline_mysql_and_unit(self) -> None:
        """Caminhos relativos e CNPJ pontuado devem ser normalizados."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)

            self.assertEqual(config.pipeline.database_path, root / "data" / "test.sqlite3")
            self.assertEqual(config.pipeline.xml_directory, root / "xml")
            self.assertEqual(config.units[0].tax_id, "05029600000368")
            self.assertEqual(config.units[0].system_unit_id, 7)
            self.assertEqual(config.mysql.database, "work7078_cont_app")

    def test_formats_cnpj_for_external_storage(self) -> None:
        """CNPJ deve sair pontuado sem afetar identificadores não reconhecidos."""
        self.assertEqual(format_cnpj("05029600000368"), "05.029.600/0003-68")
        self.assertEqual(format_cnpj("05.029.600/0003-68"), "05.029.600/0003-68")
        self.assertEqual(format_cnpj("ABC123"), "ABC123")

if __name__ == "__main__":
    unittest.main()
