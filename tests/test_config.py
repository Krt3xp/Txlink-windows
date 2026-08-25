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
            self.assertEqual(config.pipeline.xml_directory, root / "xml")
            self.assertEqual(config.pipeline.daily_run_time, time(2, 0))
            self.assertEqual(config.units[0].tax_id, "05029600000368")
            self.assertEqual(config.units[0].system_unit_id, 7)
            self.assertEqual(config.units[0].start_year, 2026)
            self.assertEqual(config.mysql.database, "work7078_cont_app")
            self.assertFalse(config.pdf_router.enabled)
            self.assertEqual(config.units[0].pdf_source_aliases, ("PASTA U1",))

    def test_loads_pdf_router_paths_and_company_mapping(self) -> None:
        """Origem, destino e pasta empresarial devem ser resolvidos pelo config."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root, pdf_enabled=True)

            self.assertEqual(config.pdf_router.source_directory, root / "pdf")
            self.assertEqual(config.pdf_router.destination_root, root / "archive" / "AGIR")
            self.assertEqual(
                config.units[0].pdf_destination_folder,
                "AGIR 03 - Unidade Teste",
            )

    def test_loads_workcenter_destination_profile(self) -> None:
        """Uma unidade pode selecionar raiz e layout diferentes do padrão AGIR."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(
                root,
                pdf_enabled=True,
                pdf_destination_profile="workcenter",
            )

            profile = config.pdf_router.profile_for("workcenter")
            self.assertEqual(profile.root, root / "archive" / "WorkCenter")
            self.assertEqual(profile.layout, "workcenter")
            self.assertEqual(
                config.units[0].pdf_destination_profile,
                "workcenter",
            )
            self.assertEqual(config.pdf_router.destination_root, root / "archive" / "AGIR")

    def test_rejects_unit_with_unknown_pdf_destination_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            text = config.source_path.read_text(encoding="utf-8")
            config.source_path.write_text(
                text.replace(
                    'pdf_destination_folder = "AGIR 03 - Unidade Teste"',
                    'pdf_destination_folder = "AGIR 03 - Unidade Teste"\n'
                    'pdf_destination_profile = "inexistente"',
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "Perfil.*não configurado"):
                AppConfig.load(config.source_path)

    def test_rejects_unknown_pdf_destination_layout(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(
                root,
                pdf_destination_profile="workcenter",
            )
            text = config.source_path.read_text(encoding="utf-8")
            config.source_path.write_text(
                text.replace('layout = "workcenter"', 'layout = "arbitrario"'),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "layout deve ser"):
                AppConfig.load(config.source_path)

    def test_formats_cnpj_for_external_storage(self) -> None:
        """CNPJ deve sair pontuado sem afetar identificadores não reconhecidos."""
        self.assertEqual(format_cnpj("05029600000368"), "05.029.600/0003-68")
        self.assertEqual(format_cnpj("05.029.600/0003-68"), "05.029.600/0003-68")
        self.assertEqual(format_cnpj("ABC123"), "ABC123")

    def test_loads_network_style_pdf_config_with_preserved_router_contract(self) -> None:
        """A seção nova é adaptada à raiz AGIR e ao mapeamento local do PDF."""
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
destination_root = "archive"
target_subdirectory = "02.01. SERVICOS CONTRATADOS"

[mysql]
enabled = false

[[units]]
code = "u1"
tax_id = "05.029.600/0003-68"
name = "HUGOL"
destination_name = "AGIR 03 - HUGOL 05.029.600 0003-68 - 333"
start_year = 2026
""".strip(),
                encoding="utf-8",
            )

            config = AppConfig.load(config_path)

            self.assertEqual(config.pipeline.daily_run_time, time(23, 59))
            self.assertEqual(config.pdf_router.source_directory, root / "sam")
            self.assertEqual(
                config.pdf_router.destination_root,
                root / "archive" / "AGIR",
            )
            self.assertEqual(
                config.units[0].pdf_destination_folder,
                "AGIR 03 - HUGOL 05.029.600 0003-68 - 333",
            )
            self.assertIsNone(config.units[0].system_unit_id)

    def test_rejects_any_other_final_pdf_directory(self) -> None:
        """A configuração não pode enfraquecer a proteção da pasta contábil."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.toml"
            config_path.write_text(
                """
[pipeline]
xml_directory = "xml"
[pdf_routing]
enabled = true
source_directory = "sam"
destination_root = "archive"
target_subdirectory = "OUTRA PASTA"
[mysql]
enabled = false
[[units]]
code = "u1"
tax_id = "05.029.600/0003-68"
name = "HUGOL"
destination_name = "Pasta Oficial"
""".strip(),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "exatamente"):
                AppConfig.load(config_path)

    def test_legacy_unit_without_start_year_remains_valid(self) -> None:
        """Instalações anteriores não deixam de importar XML após a atualização."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir), start_year=None)

            self.assertIsNone(config.units[0].start_year)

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
