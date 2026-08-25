"""Testes do esquema, migrações, eventos e fila durável do SQLite."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path

from taxlink_nfse.parser import NfseXmlParser
from taxlink_nfse.storage import SqliteRepository
from tests.helpers import CANCELLATION_XML, NFSE_XML, write_config


class StorageTests(unittest.TestCase):
    """Protege a consolidação e os estados pendente/enviado."""

    def test_initialization_adds_mysql_timestamp_to_existing_database(self) -> None:
        """Banco anterior recebe a coluna do monitor sem perder dados."""
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "legacy.sqlite3"
            with closing(sqlite3.connect(database_path)) as connection:
                connection.execute(
                    """
                    CREATE TABLE taxlink_nfse (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        system_unit_id INTEGER NOT NULL,
                        chave_acesso TEXT NOT NULL,
                        situacao TEXT NOT NULL DEFAULT 'NORMAL',
                        emissao TEXT,
                        nsu INTEGER,
                        enviado_mysql INTEGER NOT NULL DEFAULT 1,
                        atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )

            repository = SqliteRepository(database_path)
            repository.initialize()

            with closing(sqlite3.connect(database_path)) as connection:
                columns = {
                    row[1]
                    for row in connection.execute("PRAGMA table_info(taxlink_nfse)")
                }
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
            self.assertIn("mysql_enviado_em", columns)
            self.assertIn("nf_detalhe", columns)
            self.assertIn("cnpj_unidade", columns)
            self.assertNotIn("system_unit_id", columns)
            self.assertIn("taxlink_xml_processado", tables)
            self.assertIn("taxlink_execucao_diaria", tables)

    def test_daily_run_can_be_claimed_only_once_per_date(self) -> None:
        """A reserva persiste no SQLite e bloqueia reinícios no mesmo dia."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            run_date = date(2026, 8, 21)

            self.assertTrue(repository.claim_daily_run(run_date))
            self.assertFalse(repository.claim_daily_run(run_date))
            repository.finish_daily_run(run_date, succeeded=True, details="{}")

            daily = repository.status()["ultima_execucao_diaria"]
            self.assertEqual(daily["data_execucao"], "2026-08-21")
            self.assertEqual(daily["status"], "SUCESSO")

    def test_legacy_unit_id_and_xml_cnpj_survive_schema_migration(self) -> None:
        """A troca do ID pelo CNPJ preserva o vínculo fiscal e o ID de auditoria."""
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "legacy-with-data.sqlite3"
            with closing(sqlite3.connect(database_path)) as connection:
                connection.execute(
                    """
                    CREATE TABLE taxlink_nfse (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        system_unit_id INTEGER NOT NULL,
                        chave_acesso TEXT NOT NULL,
                        situacao TEXT NOT NULL DEFAULT 'NORMAL',
                        emissao TEXT,
                        arquivo_xml BLOB,
                        nsu INTEGER,
                        enviado_mysql INTEGER NOT NULL DEFAULT 1,
                        atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO taxlink_nfse (
                        system_unit_id, chave_acesso, arquivo_xml
                    ) VALUES (?, ?, ?)
                    """,
                    (7, "chave-legada", NFSE_XML),
                )
                connection.commit()

            repository = SqliteRepository(database_path)
            repository.initialize()

            with repository.connection() as connection:
                row = connection.execute(
                    "SELECT cnpj_unidade, legacy_system_unit_id FROM taxlink_nfse"
                ).fetchone()
            self.assertEqual(row["cnpj_unidade"], "05029600000368")
            self.assertEqual(row["legacy_system_unit_id"], 7)

    def test_file_signature_is_atomic_with_document_upsert(self) -> None:
        """Falha ao registrar arquivo também deve desfazer a inclusão da nota."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            document = NfseXmlParser().parse(NFSE_XML)

            with self.assertRaises(sqlite3.IntegrityError):
                repository.upsert_document_for_file(
                    document,
                    "05029600000368/nota.xml",
                    -1,
                    123,
                )

            self.assertEqual(repository.status()["total"], 0)
            self.assertEqual(repository.processed_xml_signatures(), {})

    def test_schema_and_upsert_are_idempotent(self) -> None:
        """Repetição igual não duplica; alteração reabre a sincronização."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            document = NfseXmlParser().parse(NFSE_XML)

            self.assertEqual(repository.upsert_document(document), "inserted")
            self.assertEqual(repository.upsert_document(document), "unchanged")
            self.assertEqual(repository.status()["total"], 1)
            self.assertEqual(repository.status()["pendentes"], 1)
            self.assertIsNone(repository.status()["ultimo_envio_mysql"])

            row_id = repository.pending_mysql()[0]["id"]
            repository.mark_mysql_sent([row_id])
            self.assertIsNotNone(repository.status()["ultimo_envio_mysql"])
            changed = replace(document, fornecedor="Fornecedor Atualizado")
            self.assertEqual(repository.upsert_document(changed), "updated")
            self.assertEqual(repository.status()["pendentes"], 1)

            with closing(sqlite3.connect(config.pipeline.database_path)) as connection:
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(taxlink_nfse)")
                }
                xml = connection.execute(
                    "SELECT arquivo_xml FROM taxlink_nfse"
                ).fetchone()[0]
                cnpj_unidade = connection.execute(
                    "SELECT cnpj_unidade FROM taxlink_nfse"
                ).fetchone()[0]
            self.assertIn("enviado_mysql", columns)
            self.assertIn("mysql_enviado_em", columns)
            self.assertIn("nf_detalhe", columns)
            self.assertIn("cnpj_unidade", columns)
            self.assertIn("nota_fiscal_id", columns)
            self.assertEqual(xml, NFSE_XML)
            self.assertEqual(cnpj_unidade, "05029600000368")

    def test_invoice_change_updates_even_when_event_code_is_unchanged(self) -> None:
        """Alterações de negócio nunca podem cair sem retorno ou sem UPDATE."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            document = replace(
                NfseXmlParser().parse(NFSE_XML),
                codigo_evento="101101",
            )
            repository.upsert_document(document)
            repository.mark_mysql_sent([repository.pending_mysql()[0]["id"]])

            outcome = repository.upsert_document(
                replace(document, fornecedor="Fornecedor corrigido")
            )

            self.assertEqual(outcome, "updated")
            self.assertEqual(repository.pending_mysql()[0]["fornecedor"], "Fornecedor corrigido")

    def test_event_change_updates_even_when_event_code_is_unchanged(self) -> None:
        """Reaplicação do código com situação nova reabre a entrega ao MySQL."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            invoice = NfseXmlParser().parse(NFSE_XML)
            event = NfseXmlParser().parse(CANCELLATION_XML)
            repository.upsert_document(invoice)
            repository.upsert_document(event)
            repository.mark_mysql_sent([repository.pending_mysql()[0]["id"]])

            outcome = repository.upsert_document(
                replace(event, situacao="SUBSTITUIDA")
            )

            self.assertEqual(outcome, "updated")
            self.assertEqual(repository.pending_mysql()[0]["situacao"], "SUBSTITUIDA")

    def test_event_updates_existing_note_and_reopens_delivery(self) -> None:
        """Evento altera situação/código e preserva o XML original da nota."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            invoice = NfseXmlParser().parse(NFSE_XML)
            event = NfseXmlParser().parse(CANCELLATION_XML)
            repository.upsert_document(invoice)
            repository.mark_mysql_sent([repository.pending_mysql()[0]["id"]])

            self.assertEqual(repository.upsert_document(event), "updated")

            pending = repository.pending_mysql()
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["codigo_evento"], "101101")
            self.assertEqual(pending[0]["situacao"], "CANCELADA")
            self.assertEqual(pending[0]["nf_detalhe"], "Serviço mensal de impressão")
            self.assertEqual(pending[0]["arquivo_xml"], NFSE_XML)

    def test_rereading_invoice_with_cstat_does_not_erase_event(self) -> None:
        """cStat 100 da nota não pode apagar cancelamento já consolidado."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            invoice = replace(NfseXmlParser().parse(NFSE_XML), situacao="100")
            event = NfseXmlParser().parse(CANCELLATION_XML)
            repository.upsert_document(invoice)
            repository.upsert_document(event)
            repository.mark_mysql_sent([repository.pending_mysql()[0]["id"]])

            self.assertEqual(repository.upsert_document(invoice), "unchanged")

            self.assertEqual(repository.status()["pendentes"], 0)
            with repository.connection() as connection:
                row = connection.execute(
                    "SELECT situacao, codigo_evento FROM taxlink_nfse"
                ).fetchone()
            self.assertEqual(row["situacao"], "CANCELADA")
            self.assertEqual(row["codigo_evento"], "101101")

    def test_marks_all_sent_rows_pending_for_full_resync(self) -> None:
        """Reenvio total limpa a confirmação anterior sem remover as notas."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir))
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            repository.upsert_document(NfseXmlParser().parse(NFSE_XML))
            row_id = repository.pending_mysql()[0]["id"]
            repository.mark_mysql_sent([row_id])

            requeued = repository.mark_all_mysql_pending()

            self.assertEqual(requeued, 1)
            self.assertEqual(repository.status()["total"], 1)
            self.assertEqual(repository.status()["pendentes"], 1)
            self.assertIsNone(repository.status()["ultimo_envio_mysql"])


if __name__ == "__main__":
    unittest.main()
