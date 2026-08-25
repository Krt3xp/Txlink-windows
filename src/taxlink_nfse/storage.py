"""Persistência e migração automática da tabela consolidada no SQLite.

    O SQLite é a fila durável do TxLink. Cada chave ocupa uma única linha;
``enviado_mysql`` informa se o estado atual dessa linha já foi confirmado no
MySQL. O banco fica local na máquina Windows, separado dos XMLs do SAAM.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Iterator

from taxlink_nfse.parser import NfseXmlParser, ParsedXmlDocument, XmlParseError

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
                fornecedor       TEXT          DEFAULT NULL,
                cnpj_fornecedor  TEXT          DEFAULT NULL,
                cnpj_unidade     TEXT          DEFAULT NULL,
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
        # Registro leve dos arquivos que já foram consolidados. Ele evita abrir
        # e interpretar novamente XMLs imutáveis a cada ciclo, sem misturar esse
        # controle com a fila de entrega ao MySQL.
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS taxlink_xml_processado (
                caminho_relativo TEXT    PRIMARY KEY COLLATE NOCASE,
                tamanho_bytes    INTEGER NOT NULL CHECK(tamanho_bytes >= 0),
                modificado_ns    INTEGER NOT NULL CHECK(modificado_ns >= 0),
                processado_em    TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        # Uma linha por data local reserva a tentativa diária antes que o ciclo
        # comece. A chave primária torna a proteção durável entre reinicializações.
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS taxlink_execucao_diaria (
                data_execucao TEXT PRIMARY KEY,
                iniciada_em   TEXT NOT NULL,
                concluida_em  TEXT DEFAULT NULL,
                status        TEXT NOT NULL
                    CHECK(status IN ('EXECUTANDO', 'SUCESSO', 'FALHA')),
                detalhes      TEXT DEFAULT NULL
            )
            """
        )
        indexes = {
            "uk_taxlink_chave": "chave_acesso",
            "idx_taxlink_situacao": "situacao",
            "idx_taxlink_emissao": "emissao",
            "idx_taxlink_nsu": "nsu",
            "idx_taxlink_envio": "enviado_mysql, id",
        }
        columns = {
            str(row[1])
            for row in connection.execute("PRAGMA table_info(taxlink_nfse)")
        }
        # O CNPJ da unidade substitui o identificador numérico antigo. Primeiro
        # criamos e preenchemos as colunas novas; só depois removemos a antiga,
        # evitando perder o vínculo de registros históricos durante a migração.
        if "cnpj_unidade" not in columns:
            connection.execute(
                "ALTER TABLE taxlink_nfse ADD COLUMN cnpj_unidade TEXT DEFAULT NULL"
            )
            columns.add("cnpj_unidade")
        if "system_unit_id" in columns:
            if "legacy_system_unit_id" not in columns:
                connection.execute(
                    "ALTER TABLE taxlink_nfse "
                    "ADD COLUMN legacy_system_unit_id INTEGER DEFAULT NULL"
                )
                columns.add("legacy_system_unit_id")
            connection.execute(
                "UPDATE taxlink_nfse SET legacy_system_unit_id = system_unit_id "
                "WHERE legacy_system_unit_id IS NULL"
            )
            SqliteRepository._backfill_unit_cnpj_from_xml(connection)
            connection.execute("DROP INDEX IF EXISTS uk_taxlink_chave_unit")
            connection.execute("DROP INDEX IF EXISTS idx_taxlink_unit")
            connection.execute("ALTER TABLE taxlink_nfse DROP COLUMN system_unit_id")
            columns.discard("system_unit_id")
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
            unique = "UNIQUE " if name == "uk_taxlink_chave" else ""
            connection.execute(
                f"CREATE {unique}INDEX IF NOT EXISTS {name} "
                f"ON taxlink_nfse({indexed_columns})"
            )

    @staticmethod
    def _backfill_unit_cnpj_from_xml(connection: sqlite3.Connection) -> None:
        """Recupera o CNPJ de linhas antigas antes de retirar o ID numérico."""
        columns = {
            str(row[1])
            for row in connection.execute("PRAGMA table_info(taxlink_nfse)")
        }
        if "arquivo_xml" not in columns:
            return
        parser = NfseXmlParser()
        rows = connection.execute(
            "SELECT id, arquivo_xml FROM taxlink_nfse "
            "WHERE cnpj_unidade IS NULL AND arquivo_xml IS NOT NULL"
        ).fetchall()
        for row in rows:
            try:
                document = parser.parse(bytes(row["arquivo_xml"]))
            except (TypeError, ValueError, XmlParseError):
                continue
            if document.unidade_cnpj:
                connection.execute(
                    "UPDATE taxlink_nfse SET cnpj_unidade = ? WHERE id = ?",
                    (document.unidade_cnpj, int(row["id"])),
                )

    def upsert_document(self, document: ParsedXmlDocument) -> str:
        """Direciona uma nota ou evento à regra de consolidação correspondente."""
        if document.is_event:
            return self._apply_event(document)
        return self._upsert_invoice(document)

    def upsert_document_for_file(
        self,
        document: ParsedXmlDocument,
        relative_path: str,
        size_bytes: int,
        modified_ns: int,
    ) -> str:
        """Consolida o XML e registra sua assinatura no mesmo COMMIT SQLite."""
        processed_file = (relative_path, int(size_bytes), int(modified_ns))
        if document.is_event:
            return self._apply_event(document, processed_file)
        return self._upsert_invoice(document, processed_file)

    def processed_xml_signatures(self) -> dict[str, tuple[int, int]]:
        """Carrega as assinaturas usadas para ignorar XMLs já processados."""
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT caminho_relativo, tamanho_bytes, modificado_ns
                  FROM taxlink_xml_processado
                """
            ).fetchall()
        return {
            str(row["caminho_relativo"]).casefold(): (
                int(row["tamanho_bytes"]),
                int(row["modificado_ns"]),
            )
            for row in rows
        }

    def _upsert_invoice(
        self,
        document: ParsedXmlDocument,
        processed_file: tuple[str, int, int] | None = None,
    ) -> str:
        """Insere nota nova ou atualiza somente quando seu conteúdo mudou."""
        now = utc_timestamp()
        with self.transaction(immediate=True) as connection:
            current = connection.execute(
                "SELECT * FROM taxlink_nfse WHERE chave_acesso = ?",
                (document.chave_acesso,),
            ).fetchone()
            if current is None:
                # Toda nota nova nasce pendente para o primeiro envio ao MySQL.
                connection.execute(
                    """
                    INSERT INTO taxlink_nfse (
                        fornecedor, cnpj_fornecedor, cnpj_unidade, nf_detalhe,
                        chave_acesso, codigo_evento, numero_nota, emissao,
                        valor_nfs, arquivo_xml, nsu, situacao, enviado_mysql,
                        importado_em, atualizado_em
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    self._invoice_values(document, now, now),
                )
                self._record_processed_xml(connection, processed_file, now)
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
                "cnpj_unidade": document.unidade_cnpj or None,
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
                self._record_processed_xml(connection, processed_file, now)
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
                SET fornecedor = ?, cnpj_fornecedor = ?, cnpj_unidade = ?,
                    nf_detalhe = ?, codigo_evento = ?, numero_nota = ?,
                    emissao = ?, valor_nfs = ?, arquivo_xml = ?, nsu = ?,
                    situacao = ?, enviado_mysql = 0, atualizado_em = ?
                WHERE id = ?
                """,
                (*values.values(), now, int(current["id"])),
            )
            self._record_processed_xml(connection, processed_file, now)
            return "updated"

    def _apply_event(
        self,
        document: ParsedXmlDocument,
        processed_file: tuple[str, int, int] | None = None,
    ) -> str:
        """Aplica um evento à mesma linha da nota e reabre sua sincronização."""
        now = utc_timestamp()
        with self.transaction(immediate=True) as connection:
            current = connection.execute(
                "SELECT * FROM taxlink_nfse WHERE chave_acesso = ?",
                (document.chave_acesso,),
            ).fetchone()
            if current is None:
                # Um evento pode chegar antes da nota. Criamos uma linha parcial
                # que será completada quando o XML principal for encontrado.
                connection.execute(
                    """
                    INSERT INTO taxlink_nfse (
                        cnpj_unidade, chave_acesso, codigo_evento, emissao,
                        arquivo_xml, nsu, situacao, enviado_mysql,
                        importado_em, atualizado_em
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (
                        document.unidade_cnpj or None,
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
                self._record_processed_xml(connection, processed_file, now)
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
                self._record_processed_xml(connection, processed_file, now)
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
            self._record_processed_xml(connection, processed_file, now)
            return "updated"

    @staticmethod
    def _record_processed_xml(
        connection: sqlite3.Connection,
        processed_file: tuple[str, int, int] | None,
        processed_at: str,
    ) -> None:
        """Grava a assinatura somente dentro da transação bem-sucedida da nota."""
        if processed_file is None:
            return
        relative_path, size_bytes, modified_ns = processed_file
        connection.execute(
            """
            INSERT INTO taxlink_xml_processado (
                caminho_relativo, tamanho_bytes, modificado_ns, processado_em
            ) VALUES (?, ?, ?, ?)
            ON CONFLICT(caminho_relativo) DO UPDATE SET
                tamanho_bytes = excluded.tamanho_bytes,
                modificado_ns = excluded.modificado_ns,
                processado_em = excluded.processado_em
            """,
            (relative_path, size_bytes, modified_ns, processed_at),
        )

    @staticmethod
    def _invoice_values(
        document: ParsedXmlDocument,
        imported_at: str,
        updated_at: str,
    ) -> tuple[Any, ...]:
        """Mantém centralizada a ordem dos valores usados pelo INSERT SQLite."""
        return (
            document.fornecedor or None,
            document.cnpj_fornecedor or None,
            document.unidade_cnpj or None,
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
                 AND numero_nota is not null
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

    def claim_daily_run(self, run_date: date) -> bool:
        """Reserva atomicamente a única tentativa permitida para a data local."""
        with self.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO taxlink_execucao_diaria (
                    data_execucao, iniciada_em, status
                ) VALUES (?, ?, 'EXECUTANDO')
                """,
                (run_date.isoformat(), utc_timestamp()),
            )
            return cursor.rowcount == 1

    def finish_daily_run(
        self, run_date: date, *, succeeded: bool, details: str | None = None
    ) -> None:
        """Finaliza a tentativa reservada, preservando sucesso, falha e detalhes."""
        status = "SUCESSO" if succeeded else "FALHA"
        with self.transaction(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE taxlink_execucao_diaria
                   SET concluida_em = ?, status = ?, detalhes = ?
                 WHERE data_execucao = ? AND status = 'EXECUTANDO'
                """,
                (utc_timestamp(), status, details, run_date.isoformat()),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(
                    f"Execucao diaria de {run_date.isoformat()} nao esta reservada."
                )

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
            daily_run = connection.execute(
                """
                SELECT data_execucao, iniciada_em, concluida_em, status
                  FROM taxlink_execucao_diaria
              ORDER BY data_execucao DESC
                 LIMIT 1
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
                "ultima_execucao_diaria": dict(daily_run) if daily_run else None,
            }

    def integrity_check(self) -> str:
        """Executa a verificação nativa de integridade do SQLite."""
        with self.connection() as connection:
            return str(connection.execute("PRAGMA integrity_check").fetchone()[0])

    def dump_status_json(self) -> str:
        """Serializa os indicadores para consumo humano e pelo PowerShell."""
        return json.dumps(self.status(), ensure_ascii=False, indent=2)
