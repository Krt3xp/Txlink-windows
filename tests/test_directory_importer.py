"""Testes da varredura recursiva e identificação de unidades."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from taxlink_nfse.config import UnitConfig
from taxlink_nfse.directory_importer import XmlDirectoryImporter
from taxlink_nfse.storage import SqliteRepository
from tests.helpers import CANCELLATION_XML, NFSE_XML, write_config


class DirectoryImporterTests(unittest.TestCase):
    """Valida notas, eventos, idempotência e indisponibilidade da pasta."""

    def test_ignores_unit_disabled_only_for_xml(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            repository = SqliteRepository(config.pipeline.database_path)
            importer = XmlDirectoryImporter(
                config.xml_router,
                (replace(config.units[0], xml_enabled=False, pdf_enabled=True),),
                repository,
            )

            self.assertEqual(importer.units, ())

    def test_scans_xmls_and_updates_note_with_event(self) -> None:
        """Nota seguida de evento deve resultar em uma linha cancelada."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            config.xml_router.source_directory.mkdir()
            (config.xml_router.source_directory / "01-nota.XML").write_bytes(NFSE_XML)
            # Evento sem tomador vai em subpasta com o CNPJ da unidade para
            # que _resolve_unit o identifique pelo caminho.
            event_dir = config.xml_router.source_directory / "05029600000368"
            event_dir.mkdir()
            (event_dir / "02-evento.xml").write_bytes(
                CANCELLATION_XML
            )
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            importer = XmlDirectoryImporter(config.xml_router, config.units, repository)

            first = importer.import_all()
            second = importer.import_all()

            self.assertEqual(first.scanned, 2)
            self.assertEqual(first.inserted, 1)
            self.assertEqual(first.updated, 1)
            self.assertEqual(first.failed, 0)
            self.assertEqual(second.scanned, 2)
            self.assertEqual(second.skipped, 2)
            self.assertEqual(second.unchanged, 0)
            self.assertEqual(repository.pending_mysql()[0]["situacao"], "CANCELADA")

    def test_skips_processed_file_and_reprocesses_replacement(self) -> None:
        """XML igual não é aberto; assinatura alterada libera nova leitura."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            xml_directory = config.xml_router.source_directory / "05029600000368"
            xml_directory.mkdir(parents=True)
            xml_path = xml_directory / "nota.xml"
            xml_path.write_bytes(NFSE_XML)
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()

            first = XmlDirectoryImporter(
                config.xml_router, config.units, repository
            ).import_all()

            class ParserMustNotRun:
                def parse_file(self, _: Path) -> None:
                    raise AssertionError("XML ja processado foi aberto novamente")

            second = XmlDirectoryImporter(
                config.xml_router,
                config.units,
                repository,
                parser=ParserMustNotRun(),
            ).import_all()

            previous_stat = xml_path.stat()
            xml_path.write_bytes(
                NFSE_XML.replace(b"Fornecedor Teste", b"Fornecedor Novo!")
            )
            xml_path.touch()
            if xml_path.stat().st_mtime_ns == previous_stat.st_mtime_ns:
                # Protege o teste em sistemas de arquivos com baixa resolução.
                import os

                os.utime(
                    xml_path,
                    ns=(previous_stat.st_atime_ns, previous_stat.st_mtime_ns + 1_000_000_000),
                )
            third = XmlDirectoryImporter(
                config.xml_router, config.units, repository
            ).import_all()

            self.assertEqual(first.inserted, 1)
            self.assertEqual(first.skipped, 0)
            self.assertEqual(second.skipped, 1)
            self.assertEqual(second.failed, 0)
            self.assertEqual(third.updated, 1)
            self.assertEqual(third.skipped, 0)
            self.assertEqual(
                repository.pending_mysql()[0]["fornecedor"], "Fornecedor Novo!"
            )

    def test_failed_xml_is_not_marked_and_is_retried(self) -> None:
        """Arquivo inválido permanece elegível para uma tentativa futura."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            xml_directory = config.xml_router.source_directory / "05029600000368"
            xml_directory.mkdir(parents=True)
            (xml_directory / "invalido.xml").write_text(
                "isto nao e um XML", encoding="utf-8"
            )
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            importer = XmlDirectoryImporter(
                config.xml_router, config.units, repository
            )

            first = importer.import_all()
            second = importer.import_all()

            self.assertEqual(first.failed, 1)
            self.assertEqual(second.failed, 1)
            self.assertEqual(first.skipped, 0)
            self.assertEqual(second.skipped, 0)
            self.assertEqual(repository.processed_xml_signatures(), {})

    def test_scans_only_two_latest_years_at_or_after_start_year(self) -> None:
        """Cada unidade limita a busca aos dois maiores anos elegíveis."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root, start_year=2024)
            unit_directory = config.xml_router.source_directory / "05029600000368"
            for year in ("2024", "2025"):
                old_directory = unit_directory / year / "Agosto"
                old_directory.mkdir(parents=True)
                # Se um ano antigo fosse visitado, estes arquivos gerariam erro.
                (old_directory / "nao-deve-ler.xml").write_text(
                    "isto nao e um XML", encoding="utf-8"
                )
            for year in ("2026", "2027"):
                recent_directory = unit_directory / year / "Agosto"
                recent_directory.mkdir(parents=True)
                (recent_directory / "nota.xml").write_bytes(NFSE_XML)
            second_unit = UnitConfig(
                tax_id="00000000000191",
                name="Segunda Unidade",
                xml_enabled=True,
                pdf_enabled=False,
                start_year=2024,
            )
            second_unit_xml = NFSE_XML.replace(
                b"05029600000368", b"00000000000191"
            )
            # A seleção é independente: como esta unidade só possui 2024 e
            # 2025, ambos devem ser lidos mesmo existindo 2026/2027 na primeira.
            for year in ("2024", "2025"):
                recent_directory = (
                    config.xml_router.source_directory
                    / second_unit.tax_id
                    / year
                    / "Agosto"
                )
                recent_directory.mkdir(parents=True)
                (recent_directory / "nota.xml").write_bytes(second_unit_xml)
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()

            result = XmlDirectoryImporter(
                config.xml_router, config.units + (second_unit,), repository
            ).import_all()

            self.assertEqual(result.scanned, 4)
            self.assertEqual(result.failed, 0)
            self.assertEqual(
                set(repository.processed_xml_signatures()),
                {
                    "05029600000368/2026/agosto/nota.xml",
                    "05029600000368/2027/agosto/nota.xml",
                    "00000000000191/2024/agosto/nota.xml",
                    "00000000000191/2025/agosto/nota.xml",
                },
            )

    def test_unit_without_start_year_keeps_legacy_unrestricted_scan(self) -> None:
        """Config antiga sem ano continua ativa e não perde XMLs."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            valid_directory = (
                config.xml_router.source_directory / "05029600000368" / "2026"
            )
            valid_directory.mkdir(parents=True)
            (valid_directory / "nota.xml").write_bytes(NFSE_XML)
            unit_without_year = UnitConfig(
                tax_id="00000000000191",
                name="Unidade sem ano",
                xml_enabled=True,
                pdf_enabled=False,
            )
            ignored_directory = (
                config.xml_router.source_directory
                / unit_without_year.tax_id
                / "2026"
            )
            ignored_directory.mkdir(parents=True)
            (ignored_directory / "nota.xml").write_bytes(
                NFSE_XML.replace(b"05029600000368", b"00000000000191")
            )
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()

            result = XmlDirectoryImporter(
                config.xml_router,
                config.units + (unit_without_year,),
                repository,
            ).import_all()

            self.assertEqual(result.scanned, 2)
            self.assertEqual(result.inserted, 2)
            self.assertEqual(result.failed, 0)

    def test_missing_directory_counts_as_failure(self) -> None:
        """Pasta ausente é contabilizada como falha para sinalizar o task scheduler."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()

            result = XmlDirectoryImporter(
                config.xml_router, config.units, repository
            ).import_all()

            self.assertFalse(result.directory_available)
            self.assertEqual(result.failed, 1)
            self.assertTrue(len(result.errors) > 0)

    def test_resolves_event_unit_from_cnpj_year_month_path(self) -> None:
        """Pasta sem pontuação corresponde ao CNPJ formatado do TOML."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            event_directory = (
                config.xml_router.source_directory
                / "05029600000368"
                / "2026"
                / "08"
            )
            event_directory.mkdir(parents=True)
            (event_directory / "evento.xml").write_bytes(CANCELLATION_XML)
            units = config.units + (
                UnitConfig(
                    tax_id="00000000000191",
                    name="Outra Unidade",
                    xml_enabled=True,
                    pdf_enabled=False,
                ),
            )
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()

            result = XmlDirectoryImporter(
                config.xml_router, units, repository
            ).import_all()

            self.assertEqual(result.inserted, 1)
            self.assertEqual(result.events, 1)
            with repository.connection() as connection:
                row = connection.execute(
                    "SELECT cnpj_unidade FROM taxlink_nfse"
                ).fetchone()
            self.assertEqual(row["cnpj_unidade"], "05029600000368")

    def test_skips_xml_tree_for_unconfigured_unit_directory(self) -> None:
        """CNPJ ausente do TOML deve ser podado antes da leitura dos XMLs."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            unknown_directory = (
                config.xml_router.source_directory
                / "05029600000449"
                / "2026"
                / "Agosto"
            )
            unknown_directory.mkdir(parents=True)
            # O conteúdo inválido comprova que o parser nem chegou a abrir o
            # arquivo: se houvesse leitura, o resultado conteria uma falha.
            (unknown_directory / "nota.xml").write_text(
                "isto nao e um XML", encoding="utf-8"
            )
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()

            result = XmlDirectoryImporter(
                config.xml_router, config.units, repository
            ).import_all()

            self.assertEqual(result.scanned, 0)
            self.assertEqual(result.failed, 0)
            self.assertEqual(result.errors, [])
            self.assertEqual(repository.status()["total"], 0)

    def test_rejects_unknown_cnpj_even_with_single_unit(self) -> None:
        """CNPJ de tomador que não pertence à unidade deve ir para erros."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root)
            config.xml_router.source_directory.mkdir()
            # XML com CNPJ diferente do configurado (99999999999999 vs 05029600000368)
            wrong_cnpj_xml = NFSE_XML.replace(
                b"05029600000368", b"99999999999999"
            )
            (config.xml_router.source_directory / "nota.xml").write_bytes(wrong_cnpj_xml)
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()

            result = XmlDirectoryImporter(
                config.xml_router, config.units, repository
            ).import_all()

            self.assertEqual(result.failed, 1)
            self.assertEqual(result.inserted, 0)

    def test_disabled_xml_router_does_not_access_the_source_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(
                Path(temp_dir),
                xml_enabled=False,
                pdf_enabled=True,
                unit_xml_enabled=True,
                unit_pdf_enabled=False,
            )
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()

            result = XmlDirectoryImporter(
                config.xml_router, config.units, repository
            ).import_all()

            self.assertFalse(result.enabled)
            self.assertTrue(result.directory_available)
            self.assertEqual(result.scanned, 0)
            self.assertEqual(result.failed, 0)


if __name__ == "__main__":
    unittest.main()
