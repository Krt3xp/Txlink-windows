"""Testes da varredura recursiva e identificação de unidades."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from taxlink_nfse.config import UnitConfig
from taxlink_nfse.directory_importer import XmlDirectoryImporter
from taxlink_nfse.storage import SqliteRepository
from tests.helpers import CANCELLATION_XML, NFSE_XML, write_config


class DirectoryImporterTests(unittest.TestCase):
    """Valida notas, eventos, idempotência e indisponibilidade da pasta."""

    def test_scans_xmls_and_updates_note_with_event(self) -> None:
        """Nota seguida de evento deve resultar em uma linha cancelada."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            config.pipeline.xml_directory.mkdir()
            (config.pipeline.xml_directory / "01-nota.XML").write_bytes(NFSE_XML)
            # Evento sem tomador vai em subpasta com o code da unidade para
            # que _resolve_unit o identifique pelo caminho.
            event_dir = config.pipeline.xml_directory / "u1"
            event_dir.mkdir()
            (event_dir / "02-evento.xml").write_bytes(
                CANCELLATION_XML
            )
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            importer = XmlDirectoryImporter(config.pipeline, config.units, repository)

            first = importer.import_all()
            second = importer.import_all()

            self.assertEqual(first.scanned, 2)
            self.assertEqual(first.inserted, 1)
            self.assertEqual(first.updated, 1)
            self.assertEqual(first.failed, 0)
            self.assertEqual(second.unchanged, 2)
            self.assertEqual(repository.pending_mysql()[0]["situacao"], "CANCELADA")

    def test_missing_directory_counts_as_failure(self) -> None:
        """Pasta ausente é contabilizada como falha para sinalizar o task scheduler."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()

            result = XmlDirectoryImporter(
                config.pipeline, config.units, repository
            ).import_all()

            self.assertFalse(result.directory_available)
            self.assertEqual(result.failed, 1)
            self.assertTrue(len(result.errors) > 0)

    def test_resolves_event_unit_from_cnpj_year_month_path(self) -> None:
        """Evento sem tomador usa o CNPJ da hierarquia CNPJ/Ano/Mês."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            event_directory = (
                config.pipeline.xml_directory
                / "05.029.600-0003-68"
                / "2026"
                / "08"
            )
            event_directory.mkdir(parents=True)
            (event_directory / "evento.xml").write_bytes(CANCELLATION_XML)
            units = config.units + (
                UnitConfig(
                    code="outra",
                    system_unit_id=8,
                    tax_id="00000000000191",
                    name="Outra Unidade",
                    enabled=True,
                ),
            )
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()

            result = XmlDirectoryImporter(
                config.pipeline, units, repository
            ).import_all()

            self.assertEqual(result.inserted, 1)
            self.assertEqual(result.events, 1)
            self.assertEqual(repository.pending_mysql()[0]["system_unit_id"], 7)

    def test_rejects_unknown_cnpj_even_with_single_unit(self) -> None:
        """CNPJ de tomador que não pertence à unidade deve ir para erros."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            config.pipeline.xml_directory.mkdir()
            # XML com CNPJ diferente do configurado (99999999999999 vs 05029600000368)
            wrong_cnpj_xml = NFSE_XML.replace(
                b"05029600000368", b"99999999999999"
            )
            (config.pipeline.xml_directory / "nota.xml").write_bytes(wrong_cnpj_xml)
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()

            result = XmlDirectoryImporter(
                config.pipeline, config.units, repository
            ).import_all()

            self.assertEqual(result.failed, 1)
            self.assertEqual(result.inserted, 0)


if __name__ == "__main__":
    unittest.main()
