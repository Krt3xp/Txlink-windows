"""Persistência e migração automática da tabela consolidada no SQLite.

O SQLite é a fila durável do TxLink. Cada chave/unidade ocupa uma única linha;
``enviado_mysql`` informa se o estado atual dessa linha já foi confirmado no
MySQL. O banco fica local na máquina Windows, separado dos XMLs do SAAM.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Iterator

from taxlink_nfse.parser import ParsedXmlDocument

_logger = logging.getLogger(__name__)


def utc_timestamp() -> str:
    """Gera horário UTC comparável e independente do fuso da máquina."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class SqliteRepository:
    """Oferece operações transacionais sobre a tabela ``taxlink_nfse``."""

    def __init__(self, database_path: Path):
        """Associa o repositório a um arquivo SQLite específico."""
        self.database_path = database_path

    def initialize(self) -> None:
        """Cria a pasta, a tabela, índices e migrações compatíveis."""
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction(immediate=True) as connection:
            self._create_schema(connection)

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Abre uma conexão somente pelo período do bloco ``with``."""
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def transaction(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        """Executa COMMIT no sucesso e ROLLBACK automático em qualquer falha."""
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        """Configura conexão com espera de lock e journal WAL."""
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection

    @staticmethod
    def _create_schema(connection: sqlite3.Connection) -> None:
        """Cria a estrutura e aplica migrações leves em bancos existentes."""
        # SQLite não possui UNSIGNED, limite real de VARCHAR ou ON UPDATE. Os
        # tipos abaixo são os equivalentes práticos para armazenamento local.
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS taxlink_nfse (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                system_unit_id   INTEGER       NOT NULL CHECK(system_unit_id > 0),
                fornecedor       TEXT          DEFAULT NULL,
                cnpj_fornecedor  TEXT          DEFAULT NULL,
                nf_detalhe       TEXT          DEFAULT NULL,
                chave_acesso     TEXT          NOT NULL,
                codigo_evento    TEXT          DEFAULT NULL,
                numero_nota      TEXT          DEFAULT NULL,
                emissao          TEXT          DEFAULT NULL,
                valor_nfs        NUMERIC       DEFAULT NULL,
                arquivo_xml      BLOB          DEFAULT NULL,
                nsu              INTEGER       DEFAULT NULL CHECK(nsu IS NULL OR nsu >= 0),
                situacao         TEXT          NOT NULL DEFAULT 'NORMAL',
                enviado_mysql    INTEGER       NOT NULL DEFAULT 1
                    CHECK(enviado_mysql IN (0, 1)),
                mysql_enviado_em TEXT          DEFAULT NULL,
                nota_fiscal_id   INTEGER       DEFAULT NULL,
                importado_em     TEXT          NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em    TEXT          NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        indexes = {
            "uk_taxlink_chave_unit": "chave_acesso, system_unit_id",
            "idx_taxlink_situacao": "situacao",
            "idx_taxlink_emissao": "emissao",
            "idx_taxlink_unit": "system_unit_id",
            "idx_taxlink_nsu": "nsu",
            "idx_taxlink_envio": "enviado_mysql, id",
        }
        columns = {
            str(row[1])
            for row in connection.execute("PRAGMA table_info(taxlink_nfse)")
        }
        # A coluna foi introduzida na versão Windows para alimentar o monitor.
        # Bancos copiados de versões anteriores são migrados automaticamente.
        if "mysql_enviado_em" not in columns:
            connection.execute(
                "ALTER TABLE taxlink_nfse ADD COLUMN mysql_enviado_em TEXT DEFAULT NULL"
            )
            if "atualizado_em" in columns:
                connection.execute(
                    """
                    UPDATE taxlink_nfse
                       SET mysql_enviado_em = atualizado_em
                     WHERE enviado_mysql = 1
                    """
                )
        # Descrição do serviço extraída do XML e enviada à coluna homônima do
        # MySQL. A migração preserva todas as linhas do banco existente.
        if "nf_detalhe" not in columns:
            connection.execute(
                "ALTER TABLE taxlink_nfse ADD COLUMN nf_detalhe TEXT DEFAULT NULL"
            )
        for name, indexed_columns in indexes.items():
            unique = "UNIQUE " if name == "uk_taxlink_chave_unit" else ""
            connection.execute(
                f"CREATE {unique}INDEX IF NOT EXISTS {name} "
                f"ON taxlink_nfse({indexed_columns})"
            )

    def upsert_document(
        self, system_unit_id: int, document: ParsedXmlDocument
    ) -> str:
        """Direciona uma nota ou evento à regra de consolidação correspondente."""
        if system_unit_id <= 0:
            raise ValueError("system_unit_id deve ser maior que zero.")
        if document.is_event:
            return self._apply_event(system_unit_id, document)
        return self._upsert_invoice(system_unit_id, document)

    def _upsert_invoice(
        self, system_unit_id: int, document: ParsedXmlDocument
    ) -> str:
        """Insere nota nova ou atualiza somente quando seu conteúdo mudou."""
        now = utc_timestamp()
        with self.transaction(immediate=True) as connection:
            current = connection.execute(
                "SELECT * FROM taxlink_nfse WHERE chave_acesso = ? AND system_unit_id = ?",
                (document.chave_acesso, system_unit_id),
            ).fetchone()
            if current is None:
                # Toda nota nova nasce pendente para o primeiro envio ao MySQL.
                connection.execute(
                    """
                    INSERT INTO taxlink_nfse (
                        system_unit_id, fornecedor, cnpj_fornecedor, nf_detalhe,
                        chave_acesso, codigo_evento, numero_nota, emissao,
                        valor_nfs, arquivo_xml, nsu, situacao, enviado_mysql,
                        importado_em, atualizado_em
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    self._invoice_values(system_unit_id, document, now, now),
                )
                return "inserted"

            event_code = document.codigo_evento or str(current["codigo_evento"] or "")
            situation = document.situacao or "NORMAL"
            # Reler o XML original após um cancelamento não pode apagar o evento
            # já consolidado. O cStat normal da nota pode ser "100"/"101", por
            # isso a decisão usa os estados produzidos por eventos, não apenas
            # a palavra NORMAL recebida do parser.
            current_situation = str(current["situacao"] or "NORMAL")
            if current_situation in {"CANCELADA", "SUBSTITUIDA", "EVENTO"}:
                situation = current_situation
            values = {
                "fornecedor": document.fornecedor or None,
                "cnpj_fornecedor": document.cnpj_fornecedor or None,
                "nf_detalhe": document.nf_detalhe or None,
                "codigo_evento": event_code or None,
                "numero_nota": document.numero_nota or None,
                "emissao": document.emissao or None,
                "valor_nfs": str(document.valor_nfs) if document.valor_nfs is not None else None,
                "arquivo_xml": document.arquivo_xml,
                "nsu": document.nsu if document.nsu is not None else current["nsu"],
                "situacao": situation,
            }
            # Evita reenvio em cada varredura dos mesmos arquivos do SAAM.
            if self._same_document(current, values):
                return "unchanged"
            differing = [
                key for key, value in values.items()
                if not self._equal(current[key], value)
            ]
            _logger.debug(
                "Nota %s atualizada — campos alterados: %s",
                document.chave_acesso, differing,
            )
            connection.execute(
                """
                UPDATE taxlink_nfse
                   SET fornecedor = ?, cnpj_fornecedor = ?, nf_detalhe = ?,
                       codigo_evento = ?, numero_nota = ?, emissao = ?,
                       valor_nfs = ?, arquivo_xml = ?, nsu = ?, situacao = ?,
                       enviado_mysql = 0, atualizado_em = ?
                 WHERE id = ?
                """,
                (*values.values(), now, int(current["id"])),
            )
            return "updated"

    def _apply_event(
        self, system_unit_id: int, document: ParsedXmlDocument
    ) -> str:
        """Aplica um evento à mesma linha da nota e reabre sua sincronização."""
        now = utc_timestamp()
        with self.transaction(immediate=True) as connection:
            current = connection.execute(
                "SELECT * FROM taxlink_nfse WHERE chave_acesso = ? AND system_unit_id = ?",
                (document.chave_acesso, system_unit_id),
            ).fetchone()
            if current is None:
                # Um evento pode chegar antes da nota. Criamos uma linha parcial
                # que será completada quando o XML principal for encontrado.
                connection.execute(
                    """
                    INSERT INTO taxlink_nfse (
                        system_unit_id, chave_acesso, codigo_evento, emissao,
                        arquivo_xml, nsu, situacao, enviado_mysql,
                        importado_em, atualizado_em
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (
                        system_unit_id,
                        document.chave_acesso,
                        document.codigo_evento or None,
                        document.emissao or None,
                        document.arquivo_xml,
                        document.nsu,
                        document.situacao,
                        now,
                        now,
                    ),
                )
                return "inserted"

            code = document.codigo_evento or str(current["codigo_evento"] or "")
            nsu = document.nsu if document.nsu is not None else current["nsu"]
            # Quando a nota já existe, preservamos seu XML fiscal no BLOB. O
            # evento atualiza código/situação sem substituir o documento base.
            xml = current["arquivo_xml"] or document.arquivo_xml
            values = {
                "codigo_evento": code or None,
                "nsu": nsu,
                "situacao": document.situacao,
                "arquivo_xml": xml,
            }
            if all(self._equal(current[key], value) for key, value in values.items()):
                return "unchanged"
            differing = [
                key for key, value in values.items()
                if not self._equal(current[key], value)
            ]
            _logger.debug(
                "Evento %s reaplicado — campos alterados: %s",
                document.chave_acesso, differing,
            )
            connection.execute(
                """
                UPDATE taxlink_nfse
                   SET codigo_evento = ?, nsu = ?, situacao = ?, arquivo_xml = ?,
                       enviado_mysql = 0, atualizado_em = ?
                 WHERE id = ?
                """,
                (*values.values(), now, int(current["id"])),
            )
            return "updated"

    @staticmethod
    def _invoice_values(
        system_unit_id: int,
        document: ParsedXmlDocument,
        imported_at: str,
        updated_at: str,
    ) -> tuple[Any, ...]:
        """Mantém centralizada a ordem dos valores usados pelo INSERT SQLite."""
        return (
            system_unit_id,
            document.fornecedor or None,
            document.cnpj_fornecedor or None,
            document.nf_detalhe or None,
            document.chave_acesso,
            document.codigo_evento or None,
            document.numero_nota or None,
            document.emissao or None,
            str(document.valor_nfs) if document.valor_nfs is not None else None,
            document.arquivo_xml,
            document.nsu,
            document.situacao or "NORMAL",
            imported_at,
            updated_at,
        )

    def _same_document(self, current: sqlite3.Row, values: dict[str, Any]) -> bool:
        """Compara somente os campos de negócio que podem reabrir o envio."""
        return all(self._equal(current[key], value) for key, value in values.items())

    @staticmethod
    def _equal(left: Any, right: Any) -> bool:
        """Compara BLOBs e números apesar das representações do SQLite."""
        if isinstance(left, memoryview):
            left = left.tobytes()
        if isinstance(right, memoryview):
            right = right.tobytes()
        if left is None or right is None:
            return left is None and right is None
        if isinstance(left, (int, float)) and not isinstance(left, bool):
            try:
                return Decimal(str(left)) == Decimal(str(right))
            except Exception:
                pass
        return left == right

    def pending_mysql(self, limit: int = 100) -> list[dict[str, Any]]:
        """Retorna em ordem estável o próximo lote ainda não confirmado."""
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                  FROM taxlink_nfse
                 WHERE enviado_mysql = 0
                 ORDER BY id
                 LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(row) for row in rows]

    def deliverable_mysql(self, limit: int = 100) -> list[dict[str, Any]]:
        """Retorna pendências que já possuem a nota completa para envio.

        Eventos recebidos antes da nota permanecem no SQLite com
        ``enviado_mysql = 0``, mas não podem criar linhas incompletas no MySQL.
        Quando o XML principal chegar, ``numero_nota`` será preenchido e a linha
        passará a fazer parte deste lote automaticamente.
        """
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                  FROM taxlink_nfse
                 WHERE enviado_mysql = 0
                   AND numero_nota IS NOT NULL
                   AND TRIM(numero_nota) <> ''
                 ORDER BY id
                 LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(row) for row in rows]

    def mark_mysql_sent(self, ids: Iterable[int]) -> int:
        """Confirma localmente IDs enviados após o COMMIT do MySQL."""
        unique_ids = sorted({int(item) for item in ids})
        if not unique_ids:
            return 0
        now = utc_timestamp()
        placeholders = ",".join("?" for _ in unique_ids)
        with self.transaction(immediate=True) as connection:
            cursor = connection.execute(
                f"""
                UPDATE taxlink_nfse
                   SET enviado_mysql = 1, mysql_enviado_em = ?, atualizado_em = ?
                 WHERE enviado_mysql = 0 AND id IN ({placeholders})
                """,
                (now, now, *unique_ids),
            )
            return cursor.rowcount

    def mark_all_mysql_pending(self) -> int:
        """Reabre todas as linhas já enviadas para uma sincronização completa.

        O método existe para testes de recuperação, como após esvaziar
        ``nf_importada`` manualmente. Pendências que já estavam em zero são
        preservadas; o retorno informa quantas linhas passaram de 1 para 0.
        """
        with self.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE taxlink_nfse
                   SET enviado_mysql = 0,
                       mysql_enviado_em = NULL
                 WHERE enviado_mysql = 1
                """
            )
            return cursor.rowcount

    def status(self) -> dict[str, Any]:
        """Calcula os indicadores usados pelo comando status e pelo monitor."""
        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN enviado_mysql = 0 THEN 1 ELSE 0 END) AS pendentes,
                       SUM(CASE WHEN enviado_mysql = 1 THEN 1 ELSE 0 END) AS enviados,
                       SUM(CASE WHEN arquivo_xml IS NOT NULL THEN 1 ELSE 0 END) AS com_xml,
                       MAX(importado_em) AS ultima_importacao,
                       MAX(atualizado_em) AS ultima_atualizacao,
                       MAX(mysql_enviado_em) AS ultimo_envio_mysql
                  FROM taxlink_nfse
                """
            ).fetchone()
            return {
                "database_path": str(self.database_path),
                "total": int(row["total"] or 0),
                "pendentes": int(row["pendentes"] or 0),
                "enviados": int(row["enviados"] or 0),
                "com_xml": int(row["com_xml"] or 0),
                "ultima_importacao": row["ultima_importacao"],
                "ultima_atualizacao": row["ultima_atualizacao"],
                "ultimo_envio_mysql": row["ultimo_envio_mysql"],
            }

    def integrity_check(self) -> str:
        """Executa a verificação nativa de integridade do SQLite."""
        with self.connection() as connection:
            return str(connection.execute("PRAGMA integrity_check").fetchone()[0])

    def dump_status_json(self) -> str:
        """Serializa os indicadores para consumo humano e pelo PowerShell."""
        return json.dumps(self.status(), ensure_ascii=False, indent=2)
