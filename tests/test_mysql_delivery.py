"""Testes transacionais do envio MySQL sem acessar um servidor real."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from taxlink_nfse.mysql_delivery import MysqlDeliveryService, _format_cnpj
from taxlink_nfse.parser import NfseXmlParser
from taxlink_nfse.storage import SqliteRepository
from tests.helpers import CANCELLATION_XML, NFSE_XML, write_config


class FakeCursor:
    """Cursor mínimo que registra SQL/valores e pode simular uma falha."""
    def __init__(self, connection: "FakeConnection"):
        """Mantém referência à conexão falsa que acumula as observações."""
        self.connection = connection

    def __enter__(self) -> "FakeCursor":
        """Imita o protocolo de contexto oferecido pelo cursor PyMySQL."""
        return self

    def __exit__(self, *_: object) -> None:
        """Não suprime exceções produzidas dentro do bloco de teste."""
        return None

    def executemany(self, sql: str, values: list[tuple[object, ...]]) -> None:
        """Registra o lote ou produz a indisponibilidade solicitada pelo teste."""
        if self.connection.fail:
            raise RuntimeError("mysql indisponivel")
        self.connection.sql = sql
        self.connection.values.extend(values)


class FakeConnection:
    """Conexão falsa usada para observar COMMIT, ROLLBACK e fechamento."""
    def __init__(self, *, fail: bool = False):
        """Inicializa contadores e permite ativar uma falha determinística."""
        self.fail = fail
        self.sql = ""
        self.values: list[tuple[object, ...]] = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self) -> FakeCursor:
        """Fornece cursor compatível com a interface usada pelo serviço."""
        return FakeCursor(self)

    def commit(self) -> None:
        """Conta confirmações sem acessar o MySQL real."""
        self.commits += 1

    def rollback(self) -> None:
        """Conta reversões sem acessar o MySQL real."""
        self.rollbacks += 1

    def close(self) -> None:
        """Registra que o serviço sempre liberou a conexão."""
        self.closed = True


class MysqlDeliveryTests(unittest.TestCase):
    """Protege UPSERT, mapeamento de campos e recuperação de falhas."""

    def test_formats_cnpj_cpf_and_preserves_other_values(self) -> None:
        """Aplica máscara somente a documentos com 14 ou 11 dígitos."""
        self.assertEqual(_format_cnpj("05029600000368"), "05.029.600/0003-68")
        self.assertEqual(_format_cnpj("12345678901"), "123.456.789-01")
        self.assertEqual(_format_cnpj("12345"), "12345")

    def test_upserts_nf_importada_and_marks_sqlite_after_commit(self) -> None:
        """A linha só pode ser marcada como enviada depois do COMMIT."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir), mysql_enabled=True)
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            repository.upsert_document(NfseXmlParser().parse(NFSE_XML))
            fake = FakeConnection()

            result = MysqlDeliveryService(
                config.mysql, repository, connector=lambda: fake
            ).send_pending()

            self.assertEqual(result.sent, 1)
            self.assertEqual(result.pending, 0)
            self.assertIn("INSERT INTO `nf_importada`", fake.sql)
            self.assertIn("ON DUPLICATE KEY UPDATE", fake.sql)
            self.assertIn("nf_fornecedor = VALUES(nf_fornecedor)", fake.sql)
            self.assertIn("nf_detalhe = VALUES(nf_detalhe)", fake.sql)
            self.assertEqual(fake.values[0][0], "05.029.600/0003-68")
            self.assertEqual(fake.values[0][1], "28.524.508/0001-08")
            self.assertEqual(fake.values[0][2], "Fornecedor Teste")
            self.assertEqual(fake.values[0][3], "Serviço mensal de impressão")
            self.assertEqual(
                fake.values[0][7],
                "330455705029600000368000000000000000000000001",
            )
            self.assertEqual(len(fake.values[0]), 11)
            self.assertEqual(fake.commits, 1)
            self.assertEqual(repository.status()["pendentes"], 0)

    def test_mysql_failure_keeps_row_pending(self) -> None:
        """Falha no destino executa ROLLBACK e preserva a pendência local."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir), mysql_enabled=True)
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            repository.upsert_document(NfseXmlParser().parse(NFSE_XML))
            fake = FakeConnection(fail=True)

            with self.assertRaisesRegex(RuntimeError, "indisponivel"):
                MysqlDeliveryService(
                    config.mysql, repository, connector=lambda: fake
                ).send_pending()

            self.assertEqual(fake.rollbacks, 1)
            self.assertTrue(fake.closed)
            self.assertEqual(repository.status()["pendentes"], 1)

    def test_waits_for_invoice_before_sending_an_early_event(self) -> None:
        """Evento parcial só é enviado depois que a nota preencher seu número."""
        with tempfile.TemporaryDirectory() as temp_dir:
            config = write_config(Path(temp_dir), mysql_enabled=True)
            repository = SqliteRepository(config.pipeline.database_path)
            repository.initialize()
            parser = NfseXmlParser()
            repository.upsert_document(parser.parse(CANCELLATION_XML))

            waiting = MysqlDeliveryService(
                config.mysql,
                repository,
                connector=lambda: self.fail("MySQL não deveria ser acessado"),
            ).send_pending()

            self.assertEqual(waiting.sent, 0)
            self.assertEqual(waiting.pending, 1)
            self.assertEqual(repository.status()["pendentes"], 1)
            with repository.connection() as connection:
                numero_nota = connection.execute(
                    "SELECT numero_nota FROM taxlink_nfse"
                ).fetchone()[0]
            self.assertIsNone(numero_nota)

            repository.upsert_document(parser.parse(NFSE_XML))
            fake = FakeConnection()
            delivered = MysqlDeliveryService(
                config.mysql, repository, connector=lambda: fake
            ).send_pending()

            self.assertEqual(delivered.sent, 1)
            self.assertEqual(delivered.pending, 0)
            self.assertEqual(fake.values[0][4], "12345")
            self.assertEqual(fake.values[0][8], "101101")
            self.assertEqual(repository.status()["pendentes"], 0)


if __name__ == "__main__":
    unittest.main()
