from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable

from taxlink_nfse.config import MysqlConfig, UnitConfig
from taxlink_nfse.storage import SqliteRepository


@dataclass(frozen=True, slots=True)
class MysqlDeliveryResult:
    enabled: bool
    sent: int
    pending: int

    def as_dict(self) -> dict[str, object]:
        return {"enabled": self.enabled, "sent": self.sent, "pending": self.pending}


class MysqlDeliveryService:
    """Upsert pending SQLite rows into ``work7078_cont_app.nf_importada``."""

    def __init__(
        self,
        config: MysqlConfig,
        units: tuple[UnitConfig, ...],
        repository: SqliteRepository,
        connector: Callable[[], Any] | None = None,
    ):
        self.config = config
        self.repository = repository
        self.units_by_id = {unit.system_unit_id: unit for unit in units}
        self._connector = connector or self._connect
        self._execution_lock = threading.Lock()
        self.logger = logging.getLogger(__name__)

    def send_pending(self) -> MysqlDeliveryResult:
        with self._execution_lock:
            return self._send_pending_locked()

    def _send_pending_locked(self) -> MysqlDeliveryResult:
        status = self.repository.status()
        if not self.config.enabled:
            return MysqlDeliveryResult(False, 0, int(status["pendentes"]))

        rows = self.repository.pending_mysql(self.config.batch_size)
        if not rows:
            return MysqlDeliveryResult(True, 0, 0)

        connection = self._connector()
        sent = 0
        try:
            while rows:
                ids = [int(row["id"]) for row in rows]
                try:
                    with connection.cursor() as cursor:
                        cursor.executemany(
                            self._upsert_sql(),
                            [self._mysql_values(row) for row in rows],
                        )
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise
                # If the process stops after the MySQL commit, retrying is safe:
                # nf_importada has a unique key and this statement is an upsert.
                self.repository.mark_mysql_sent(ids)
                sent += len(ids)
                rows = self.repository.pending_mysql(self.config.batch_size)
        finally:
            connection.close()

        pending = int(self.repository.status()["pendentes"])
        return MysqlDeliveryResult(True, sent, pending)

    def _connect(self) -> Any:
        try:
            import pymysql
        except ImportError as exc:
            raise RuntimeError(
                "Instale PyMySQL para habilitar o envio direto ao MySQL."
            ) from exc
        password = os.environ.get(self.config.password_env)
        if password is None:
            raise RuntimeError(
                f"Variavel de senha MySQL nao configurada: {self.config.password_env}"
            )
        return pymysql.connect(
            host=self.config.host,
            port=self.config.port,
            user=self.config.username,
            password=password,
            database=self.config.database,
            charset="utf8mb4",
            connect_timeout=self.config.connect_timeout_seconds,
            read_timeout=self.config.connect_timeout_seconds,
            write_timeout=self.config.connect_timeout_seconds,
            autocommit=False,
        )

    def _upsert_sql(self) -> str:
        table = self.config.table
        return f"""
            INSERT INTO `{table}` (
                nf_unidade_cnpj,
                nf_fornecedor_cnpj,
                nf_fornecedor,
                nf_numero,
                nf_emissao,
                nf_valor,
                nf_chave_acesso,
                nf_cod_evento,
                nf_xml,
                nota_fiscal_id,
                system_unit_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                nf_unidade_cnpj = VALUES(nf_unidade_cnpj),
                nf_fornecedor_cnpj = VALUES(nf_fornecedor_cnpj),
                nf_fornecedor = VALUES(nf_fornecedor),
                nf_numero = VALUES(nf_numero),
                nf_emissao = VALUES(nf_emissao),
                nf_valor = VALUES(nf_valor),
                nf_cod_evento = VALUES(nf_cod_evento),
                nf_xml = VALUES(nf_xml),
                nota_fiscal_id = COALESCE(VALUES(nota_fiscal_id), nota_fiscal_id),
                system_unit_id = VALUES(system_unit_id)
        """

    def _mysql_values(self, row: dict[str, Any]) -> tuple[Any, ...]:
        system_unit_id = int(row["system_unit_id"])
        unit = self.units_by_id.get(system_unit_id)
        xml = row["arquivo_xml"]
        if isinstance(xml, memoryview):
            xml = xml.tobytes()
        return (
            unit.tax_id if unit is not None else None,
            row["cnpj_fornecedor"],
            row["fornecedor"],
            row["numero_nota"],
            _mysql_datetime(row["emissao"]),
            Decimal(str(row["valor_nfs"])) if row["valor_nfs"] is not None else None,
            row["chave_acesso"],
            row["codigo_evento"],
            _xml_text(bytes(xml)) if xml is not None else None,
            row["nota_fiscal_id"],
            system_unit_id,
        )


def _mysql_datetime(value: Any) -> str | None:
    if value in (None, ""):
        return None
    # MySQL DATETIME has no timezone component. The XML wall-clock value is kept.
    return str(value).replace("T", " ")[:19]


def _xml_text(xml: bytes) -> str:
    declaration = re.search(
        br"<\?xml[^>]*encoding=[\"']([A-Za-z0-9._-]+)[\"']", xml[:200], re.I
    )
    encoding = declaration.group(1).decode("ascii") if declaration else "utf-8"
    return xml.decode(encoding)
