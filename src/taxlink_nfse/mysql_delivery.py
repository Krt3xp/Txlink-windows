"""Sincronização das pendências do SQLite com ``nf_importada`` no MySQL.

O envio usa UPSERT em vez de escolher manualmente entre INSERT e UPDATE. Assim,
uma repetição causada por queda após o COMMIT continua segura e não duplica a
nota, desde que ``nf_chave_acesso`` permaneça única no MySQL.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable

from taxlink_nfse.config import MysqlConfig
from taxlink_nfse.storage import SqliteRepository


@dataclass(frozen=True, slots=True)
class MysqlDeliveryResult:
    """Resumo de uma sincronização apresentado como JSON e nos logs."""
    enabled: bool
    sent: int
    pending: int

    def as_dict(self) -> dict[str, object]:
        """Converte o resultado imutável em uma estrutura serializável."""
        return {"enabled": self.enabled, "sent": self.sent, "pending": self.pending}


class MysqlDeliveryService:
    """Envia linhas pendentes para ``work7078_cont_app.nf_importada``."""

    def __init__(
        self,
        config: MysqlConfig,
        repository: SqliteRepository,
        connector: Callable[[], Any] | None = None,
    ):
        """Prepara o serviço e permite injetar uma conexão falsa nos testes."""
        self.config = config
        self.repository = repository
        self._connector = connector or self._connect
        self._execution_lock = threading.Lock()
        self.logger = logging.getLogger(__name__)

    def send_pending(self) -> MysqlDeliveryResult:
        """Garante que somente uma sincronização ocorra por objeto de serviço."""
        with self._execution_lock:
            return self._send_pending_locked()

    def _send_pending_locked(self) -> MysqlDeliveryResult:
        """Entrega lotes até não restar nenhuma linha com ``enviado_mysql=0``."""
        status = self.repository.status()
        if not self.config.enabled:
            return MysqlDeliveryResult(False, 0, int(status["pendentes"]))

        # Lotes limitam memória, tamanho da transação e tempo de retenção de lock.
        rows = self.repository.pending_mysql(self.config.batch_size)
        if not rows:
            # Pode haver eventos pendentes ainda sem os dados completos da nota.
            return MysqlDeliveryResult(True, 0, int(status["pendentes"]))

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
                    # O SQLite só será marcado após este COMMIT confirmar que o
                    # lote foi persistido no banco de destino.
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise
                # Se o processo parar entre o COMMIT e esta marcação, a linha
                # continuará pendente. O reenvio é seguro graças ao UPSERT.
                self.repository.mark_mysql_sent(ids)
                sent += len(ids)
                rows = self.repository.pending_mysql(self.config.batch_size)
        finally:
            connection.close()

        pending = int(self.repository.status()["pendentes"])
        return MysqlDeliveryResult(True, sent, pending)

    def _connect(self) -> Any:
        """Abre conexão transacional usando senha obtida do ambiente Windows."""
        try:
            import pymysql
        except ImportError as exc:
            raise RuntimeError(
                "Instale PyMySQL para habilitar o envio direto ao MySQL."
            ) from exc
        # A senha não é lida do TOML para evitar credencial versionada no Git.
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
        """Monta o contrato de inserção/atualização da tabela de destino.

        A chave única de ``nf_chave_acesso`` decide se o MySQL insere uma nota
        nova ou atualiza a já existente. Eventos usam o mesmo caminho.
        """
        table = self.config.table
        return f"""
            INSERT INTO `{table}` (
                nf_unidade_cnpj,
                nf_fornecedor_cnpj,
                nf_fornecedor,
                nf_detalhe,
                nf_numero,
                nf_emissao,
                nf_valor,
                nf_chave_acesso,
                nf_cod_evento,
                nf_xml,
                nota_fiscal_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                nf_unidade_cnpj = VALUES(nf_unidade_cnpj),
                nf_fornecedor_cnpj = VALUES(nf_fornecedor_cnpj),
                nf_fornecedor = VALUES(nf_fornecedor),
                nf_detalhe = VALUES(nf_detalhe),
                nf_numero = VALUES(nf_numero),
                nf_emissao = VALUES(nf_emissao),
                nf_valor = VALUES(nf_valor),
                nf_cod_evento = VALUES(nf_cod_evento),
                nf_xml = VALUES(nf_xml),
                nota_fiscal_id = COALESCE(VALUES(nota_fiscal_id), nota_fiscal_id)
        """

    def _mysql_values(self, row: dict[str, Any]) -> tuple[Any, ...]:
        """Converte uma linha SQLite para a mesma ordem das colunas do UPSERT."""
        xml = row["arquivo_xml"]
        if isinstance(xml, memoryview):
            xml = xml.tobytes()

        return (
            _format_cnpj(row["cnpj_unidade"]),
            _format_cnpj(row["cnpj_fornecedor"]),
            # Nome/razão social extraído de xNome no XML.
            row["fornecedor"],
            # Descrição do serviço extraída principalmente de xDescServ.
            row["nf_detalhe"],
            row["numero_nota"],
            _mysql_datetime(row["emissao"]),
            Decimal(str(row["valor_nfs"])) if row["valor_nfs"] is not None else None,
            row["chave_acesso"],
            row["codigo_evento"],
            _xml_text(bytes(xml)) if xml is not None else None,
            row["nota_fiscal_id"],
        )


def _format_cnpj(value: Any) -> str | None:
    """Formata CNPJ/CPF conhecidos e preserva outros valores como recebidos."""
    if value in (None, ""):
        return None
    digits = re.sub(r"\D", "", str(value))
    if len(digits) == 14:
        return (
            f"{digits[:2]}.{digits[2:5]}.{digits[5:8]}/"
            f"{digits[8:12]}-{digits[12:]}"
        )
    if len(digits) == 11:
        return f"{digits[:3]}.{digits[3:6]}.{digits[6:9]}-{digits[9:]}"
    return str(value)


def _mysql_datetime(value: Any) -> str | None:
    """Adapta data ISO do XML ao tipo DATETIME, que não armazena fuso."""
    if value in (None, ""):
        return None
    # MySQL DATETIME has no timezone component. The XML wall-clock value is kept.
    return str(value).replace("T", " ")[:19]


def _xml_text(xml: bytes) -> str:
    """Decodifica o BLOB respeitando o encoding declarado pelo próprio XML."""
    declaration = re.search(
        br"<\?xml[^>]*encoding=[\"']([A-Za-z0-9._-]+)[\"']", xml[:200], re.I
    )
    encoding = declaration.group(1).decode("ascii") if declaration else "utf-8"
    return xml.decode(encoding)
