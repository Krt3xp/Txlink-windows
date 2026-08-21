"""Testes da leitura e normalização do arquivo de configuração."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from taxlink_nfse.config import AppConfig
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
            self.assertEqual(config.units[0].start_year, 2026)
            self.assertEqual(config.units[0].destination_name, "Unidade Teste")
            self.assertFalse(config.pdf_routing.enabled)
            self.assertEqual(config.mysql.database, "work7078_cont_app")

    def test_loads_pdf_routing_and_destination_name(self) -> None:
        """A raiz e o nome da pasta de empresa devem vir do TOML."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            config_path = config.source_path
            text = config_path.read_text(encoding="utf-8")
            text = text.replace(
                "[mysql]",
                """[pdf_routing]
enabled = true
source_directory = "sam"
destination_root = "destino"
errors_directory = "sam/erros"
duplicate_strategy = "skip"

[mysql]""",
            ).replace(
                'name = "Unidade Teste"',
                'name = "Unidade Teste"\ndestination_name = "Pasta Oficial"',
            )
            config_path.write_text(text, encoding="utf-8")

            loaded = AppConfig.load(config_path)

            self.assertTrue(loaded.pdf_routing.enabled)
            self.assertEqual(loaded.pdf_routing.source_directory, root / "sam")
            self.assertEqual(loaded.pdf_routing.destination_root, root / "destino")
            self.assertEqual(loaded.pdf_routing.duplicate_strategy, "skip")
            self.assertEqual(loaded.units[0].destination_name, "Pasta Oficial")

    def test_validates_optional_unit_start_year(self) -> None:
        """Ausência parcial é aceita; ano inválido ou ausência total não."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            config_path = config.source_path
            valid_text = config_path.read_text(encoding="utf-8")

            config_path.write_text(
                valid_text.replace("start_year = 2026", ""),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "Nenhuma unidade.*start_year"):
                AppConfig.load(config_path)

            config_path.write_text(
                valid_text
                + """

[[units]]
code = "sem-ano"
tax_id = "00.000.000/0001-91"
name = "Unidade sem ano"
enabled = true
""",
                encoding="utf-8",
            )
            loaded = AppConfig.load(config_path)
            self.assertIsNone(loaded.units[1].start_year)

            config_path.write_text(
                valid_text.replace("start_year = 2026", 'start_year = "26"'),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "start_year.*4 digitos"):
                AppConfig.load(config_path)

            config_path.write_text(
                valid_text.replace("start_year = 2026", 'start_year = "0000"'),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "start_year.*4 digitos"):
                AppConfig.load(config_path)

if __name__ == "__main__":
    unittest.main()
