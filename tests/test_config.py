"""Testes da leitura e normalização do arquivo de configuração."""

from __future__ import annotations

import tempfile
import unittest
from datetime import time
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
            self.assertTrue(config.xml_router.enabled)
            self.assertEqual(config.xml_router.source_directory, root / "xml")
            self.assertTrue(config.xml_router.recursive)
            self.assertEqual(config.pipeline.daily_run_time, time(2, 0))
            self.assertEqual(config.units[0].tax_id, "05029600000368")
            self.assertEqual(config.units[0].system_unit_id, 7)
            self.assertEqual(config.units[0].start_year, 2026)
            self.assertTrue(config.units[0].xml_enabled)
            self.assertFalse(config.units[0].pdf_enabled)
            self.assertEqual(config.mysql.database, "work7078_cont_app")
            self.assertFalse(config.pdf_router.enabled)

    def test_loads_pdf_router_paths_and_company_mapping(self) -> None:
        """Origem, destino e pasta empresarial devem ser resolvidos pelo config."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root, pdf_enabled=True)

            self.assertEqual(config.pdf_router.source_directory, root / "pdf")
            self.assertEqual(
                config.units[0].pdf_destination_path,
                root
                / "archive"
                / "AGIR"
                / "YYYY"
                / "Empresas"
                / "AGIR 03 - Unidade Teste"
                / "MM"
                / "02.01. SERVICOS CONTRATADOS",
            )

    def test_loads_an_arbitrary_complete_destination_path(self) -> None:
        """Cada unidade pode definir sua própria árvore sem perfil especial."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(
                root,
                pdf_enabled=True,
                pdf_destination_path=(
                    "archive/WorkCenter/YYYY/Fis-Contábil/Empresas/"
                    "FUNEV UBS I - 130/MM/02.01. SERVICOS CONTRATADOS"
                ),
            )

            self.assertEqual(
                config.units[0].pdf_destination_path,
                root
                / "archive"
                / "WorkCenter"
                / "YYYY"
                / "Fis-Contábil"
                / "Empresas"
                / "FUNEV UBS I - 130"
                / "MM"
                / "02.01. SERVICOS CONTRATADOS",
            )

    def test_rejects_destination_without_year_marker(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            text = config.source_path.read_text(encoding="utf-8")
            config.source_path.write_text(
                text.replace("/YYYY/", "/Ano/"),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "YYYY"):
                AppConfig.load(config.source_path)

    def test_rejects_destination_not_ending_in_fixed_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            text = config.source_path.read_text(encoding="utf-8")
            config.source_path.write_text(
                text.replace(
                    "02.01. SERVICOS CONTRATADOS",
                    "OUTRA PASTA",
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "deve terminar"):
                AppConfig.load(config.source_path)

    def test_formats_cnpj_for_external_storage(self) -> None:
        """CNPJ deve sair pontuado sem afetar identificadores não reconhecidos."""
        self.assertEqual(format_cnpj("05029600000368"), "05.029.600/0003-68")
        self.assertEqual(format_cnpj("05.029.600/0003-68"), "05.029.600/0003-68")
        self.assertEqual(format_cnpj("ABC123"), "ABC123")

    def test_loads_pdf_routing_alias_with_destination_template(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_path = root / "config.toml"
            config_path.write_text(
                """
[pipeline]
xml_directory = "xml"
daily_run_time = "23:59"

[pdf_routing]
enabled = true
source_directory = "sam"

[mysql]
enabled = false

[[units]]
tax_id = "05.029.600/0003-68"
name = "HUGOL"
pdf_destination_path = "archive/AGIR/YYYY/Empresas/AGIR 03 - HUGOL 05.029.600 0003-68 - 333/MM/02.01. SERVICOS CONTRATADOS"
start_year = 2026
""".strip(),
                encoding="utf-8",
            )

            config = AppConfig.load(config_path)

            self.assertEqual(config.pipeline.daily_run_time, time(23, 59))
            self.assertTrue(config.xml_router.enabled)
            self.assertEqual(config.xml_router.source_directory, root / "xml")
            self.assertEqual(config.pdf_router.source_directory, root / "sam")
            self.assertEqual(
                config.units[0].pdf_destination_path,
                root
                / "archive"
                / "AGIR"
                / "YYYY"
                / "Empresas"
                / "AGIR 03 - HUGOL 05.029.600 0003-68 - 333"
                / "MM"
                / "02.01. SERVICOS CONTRATADOS",
            )
            self.assertIsNone(config.units[0].system_unit_id)
            self.assertTrue(config.units[0].xml_enabled)
            self.assertTrue(config.units[0].pdf_enabled)

    def test_pdf_router_requires_a_destination_path_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.toml"
            config_path.write_text(
                """
[pipeline]
xml_directory = "xml"
[pdf_routing]
enabled = true
source_directory = "sam"
[mysql]
enabled = false
[[units]]
tax_id = "05.029.600/0003-68"
name = "HUGOL"
""".strip(),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "pdf_destination_path"):
                AppConfig.load(config_path)

    def test_legacy_unit_without_start_year_remains_valid(self) -> None:
        """Instalações anteriores não deixam de importar XML após a atualização."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir), start_year=None)

            self.assertIsNone(config.units[0].start_year)

    def test_xml_router_can_be_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(
                Path(temp_dir),
                xml_enabled=False,
                pdf_enabled=True,
                unit_xml_enabled=True,
                unit_pdf_enabled=False,
            )

            self.assertFalse(config.xml_router.enabled)
            self.assertTrue(config.pdf_router.enabled)
            self.assertEqual(config.xml_router.source_directory, Path(temp_dir) / "xml")
            self.assertTrue(config.units[0].xml_enabled)
            self.assertFalse(config.units[0].pdf_enabled)

    def test_rejects_when_xml_and_pdf_routers_are_both_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(ValueError, "xml_router ou pdf_router"):
                write_config(
                    Path(temp_dir),
                    xml_enabled=False,
                    pdf_enabled=False,
                    unit_xml_enabled=True,
                    unit_pdf_enabled=False,
                )

    def test_unit_can_enable_only_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(
                Path(temp_dir),
                xml_enabled=False,
                pdf_enabled=True,
                unit_xml_enabled=False,
                unit_pdf_enabled=True,
            )

            self.assertFalse(config.units[0].xml_enabled)
            self.assertTrue(config.units[0].pdf_enabled)

    def test_accepts_pdf_router_when_a_unit_is_enabled_only_for_xml(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(
                Path(temp_dir),
                xml_enabled=True,
                pdf_enabled=True,
                unit_xml_enabled=True,
                unit_pdf_enabled=False,
            )

            self.assertTrue(config.pdf_router.enabled)
            self.assertTrue(config.units[0].xml_enabled)
            self.assertFalse(config.units[0].pdf_enabled)

    def test_accepts_xml_router_when_a_unit_is_enabled_only_for_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(
                Path(temp_dir),
                xml_enabled=True,
                pdf_enabled=True,
                unit_xml_enabled=False,
                unit_pdf_enabled=True,
            )

            self.assertTrue(config.xml_router.enabled)
            self.assertFalse(config.units[0].xml_enabled)
            self.assertTrue(config.units[0].pdf_enabled)

    def test_rejects_when_all_units_disable_both_flows(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(ValueError, "xml_enabled ou pdf_enabled"):
                write_config(
                    Path(temp_dir),
                    xml_enabled=True,
                    pdf_enabled=True,
                    unit_xml_enabled=False,
                    unit_pdf_enabled=False,
                )

    def test_validates_daily_run_time(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            text = config.source_path.read_text(encoding="utf-8")
            config.source_path.write_text(
                text.replace('daily_run_time = "02:00"', 'daily_run_time = "24:00"'),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "daily_run_time.*HH:MM"):
                AppConfig.load(config.source_path)

if __name__ == "__main__":
    unittest.main()
