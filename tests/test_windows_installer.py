"""Testes da validação e geração de configuração do instalador Windows."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from taxlink_nfse.config import AppConfig
from taxlink_nfse.windows_installer import (
    build_config,
    doctor_failed_only_mysql,
    validate_values,
)


class WindowsInstallerTests(unittest.TestCase):
    """Garante que o Setup produza um config.toml aceito pela aplicação."""

    def _raw(self, root: Path) -> dict[str, object]:
        xml_directory = root / "XML NFSE"
        xml_directory.mkdir()
        pdf_directory = root / "PDF"
        pdf_directory.mkdir()
        return {
            "install_directory": str(root / "TxLink"),
            "xml_enabled": True,
            "xml_directory": str(xml_directory),
            "daily_at": "02:30",
            "install_task": True,
            "pdf_enabled": True,
            "pdf_source_directory": str(pdf_directory),
            "pdf_destination_path": str(
                root
                / "AGIR"
                / "YYYY"
                / "Empresas"
                / "AGIR 03 - HUGOL 05.029.600 0003-68 - 333"
                / "MM"
                / "02.01. SERVICOS CONTRATADOS"
            ),
            "mysql_enabled": True,
            "mysql_host": "mysql.local",
            "mysql_port": "3306",
            "mysql_database": "work7078_cont_app",
            "mysql_username": "taxlink",
            "mysql_password": "segredo-nao-gravado",
            "mysql_table": "nf_importada",
            "system_unit_id": "7",
            "unit_tax_id": "05.029.600/0003-68",
            "unit_name": "HUGOL",
        }

    def test_builds_configuration_without_mysql_password(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw = self._raw(root)
            values = validate_values(raw)
            install_directory = values.install_directory
            install_directory.mkdir()
            config_path = install_directory / "config.toml"
            content = build_config(values)
            config_path.write_text(content, encoding="utf-8")

            loaded = AppConfig.load(config_path)

            self.assertTrue(loaded.mysql.enabled)
            self.assertEqual(loaded.mysql.host, "mysql.local")
            self.assertEqual(loaded.units[0].tax_id, "05029600000368")
            self.assertTrue(loaded.xml_router.enabled)
            self.assertEqual(loaded.xml_router.source_directory, root / "XML NFSE")
            self.assertEqual(loaded.pipeline.daily_run_time.strftime("%H:%M"), "02:30")
            self.assertEqual(loaded.units[0].start_year, datetime.now().year)
            self.assertTrue(loaded.pdf_router.enabled)
            self.assertTrue(loaded.units[0].xml_enabled)
            self.assertTrue(loaded.units[0].pdf_enabled)
            self.assertEqual(loaded.pdf_router.source_directory, root / "PDF")
            self.assertEqual(
                loaded.units[0].pdf_destination_path,
                Path(raw["pdf_destination_path"]),
            )
            self.assertNotIn("segredo-nao-gravado", content)

    def test_rejects_destination_without_period_markers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw = self._raw(root)
            raw["pdf_destination_path"] = str(root / "AGIR" / "Empresa")

            with self.assertRaisesRegex(ValueError, "YYYY.*MM"):
                validate_values(raw)

    def test_allows_missing_xml_directory_when_import_is_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw = self._raw(root)
            raw["xml_enabled"] = False
            raw["xml_directory"] = str(root / "XML INEXISTENTE")

            values = validate_values(raw)

            self.assertFalse(values.xml_enabled)
            self.assertIn("[xml_router]", build_config(values))
            self.assertIn("enabled = false", build_config(values))

    def test_system_unit_id_is_optional_for_cnpj_based_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw = self._raw(root)
            raw["system_unit_id"] = ""
            raw["start_year"] = "2026"

            content = build_config(validate_values(raw))

            self.assertNotIn("system_unit_id =", content)
            self.assertIn("start_year = 2026", content)

    def test_rejects_invalid_schedule(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw = self._raw(root)
            raw["daily_at"] = "25:00"

            with self.assertRaisesRegex(ValueError, "HH:mm"):
                validate_values(raw)

    def test_allows_scheduling_when_only_mysql_is_unavailable(self) -> None:
        output = "\n".join(
            (
                "OK banco SQLite: C:\\TaxLink\\data\\taxlink-nfse.sqlite3",
                "OK diretorio XML: C:\\SAAM\\XML",
                "FALHA conexao MySQL falhou: servidor indisponivel",
            )
        )

        self.assertTrue(doctor_failed_only_mysql(output))
        self.assertFalse(
            doctor_failed_only_mysql("FALHA diretorio XML indisponivel: Z:\\XML")
        )


if __name__ == "__main__":
    unittest.main()
