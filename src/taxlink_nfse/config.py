"""Leitura e validação do arquivo ``config.toml``.

Os caminhos relativos são resolvidos a partir da pasta do próprio arquivo de
configuração. A senha MySQL não é aceita no TOML: apenas o nome da variável de
ambiente que contém a senha é armazenado no arquivo.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def normalize_tax_id(value: object) -> str:
    """Return a CPF/CNPJ without punctuation, preserving leading zeroes."""
    cleaned = re.sub(r"[^0-9A-Za-z]", "", str(value or "")).upper()
    if cleaned.isdigit():
        if 11 < len(cleaned) <= 14:
            return cleaned.zfill(14)
        if 0 < len(cleaned) <= 11:
            return cleaned.zfill(11)
    return cleaned


def format_cnpj(value: object) -> str:
    """Formata um CNPJ normalizado sem alterar identificadores não reconhecidos."""
    normalized = normalize_tax_id(value)
    if normalized.isdigit() and len(normalized) == 14:
        return (
            f"{normalized[:2]}.{normalized[2:5]}.{normalized[5:8]}/"
            f"{normalized[8:12]}-{normalized[12:]}"
        )
    return normalized


@dataclass(frozen=True, slots=True)
class PipelineConfig:
    """Parâmetros do diretório de entrada, SQLite, log e periodicidade."""
    database_path: Path
    xml_directory: Path
    log_path: Path
    scan_interval_seconds: int
    recursive: bool


@dataclass(frozen=True, slots=True)
class MysqlConfig:
    """Dados não secretos necessários para conectar e enviar ao MySQL."""
    enabled: bool
    host: str
    port: int
    database: str
    username: str
    password_env: str
    table: str
    connect_timeout_seconds: int
    batch_size: int

    def validate(self) -> None:
        """Impede nomes de tabela inseguros e conexões habilitadas incompletas."""
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.table):
            raise ValueError("mysql.table deve conter apenas letras, numeros e underscore.")
        if not self.enabled:
            return
        if not self.host or not self.database or not self.username:
            raise ValueError("MySQL habilitado requer host, database e username.")
        if not self.password_env:
            raise ValueError("MySQL habilitado requer password_env.")


@dataclass(frozen=True, slots=True)
class UnitConfig:
    """Relaciona o CNPJ encontrado no XML ao ID da unidade no sistema destino."""
    code: str
    system_unit_id: int
    tax_id: str
    name: str
    enabled: bool

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "UnitConfig":
        """Converte e valida uma entrada ``[[units]]`` do TOML."""
        code = str(data.get("code", "")).strip()
        system_unit_id = int(data.get("system_unit_id", 0))
        unit = cls(
            code=code,
            system_unit_id=system_unit_id,
            tax_id=normalize_tax_id(data.get("tax_id")),
            name=str(data.get("name", code)).strip(),
            enabled=bool(data.get("enabled", True)),
        )
        if not unit.code:
            raise ValueError("Toda unidade requer um code estavel.")
        if unit.system_unit_id <= 0:
            raise ValueError(f"Unidade {unit.code} requer system_unit_id maior que zero.")
        if not unit.tax_id:
            raise ValueError(f"Unidade {unit.code} requer tax_id (CNPJ/CPF do tomador).")
        return unit


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Configuração completa e imutável utilizada durante a execução."""
    source_path: Path
    pipeline: PipelineConfig
    mysql: MysqlConfig
    units: tuple[UnitConfig, ...]

    @classmethod
    def load(cls, path: str | Path) -> "AppConfig":
        """Carrega o TOML, aplica padrões e rejeita ambiguidades entre unidades."""
        source_path = Path(path).expanduser().resolve()
        if not source_path.is_file():
            raise FileNotFoundError(f"Arquivo de configuracao nao encontrado: {source_path}")
        with source_path.open("rb") as config_file:
            raw = tomllib.load(config_file)

        # Manter caminhos relativos ao config permite mover a pasta completa da
        # aplicação sem reescrever database_path e log_path.
        base_dir = source_path.parent
        pipeline_raw = dict(raw.get("pipeline") or {})
        mysql_raw = dict(raw.get("mysql") or {})
        units_raw = raw.get("units") or []
        if not isinstance(units_raw, list) or not units_raw:
            raise ValueError("A configuracao deve conter ao menos uma [[units]].")

        pipeline = PipelineConfig(
            database_path=_resolve_path(
                base_dir,
                str(pipeline_raw.get("database_path", "data/taxlink-nfse.sqlite3")),
            ),
            xml_directory=_resolve_path(
                base_dir, str(pipeline_raw.get("xml_directory", "xml"))
            ),
            log_path=_resolve_path(
                base_dir, str(pipeline_raw.get("log_path", "logs/taxlink-nfse.log"))
            ),
            scan_interval_seconds=_positive_int(
                pipeline_raw, "scan_interval_seconds", 60
            ),
            recursive=bool(pipeline_raw.get("recursive", True)),
        )
        mysql = MysqlConfig(
            enabled=bool(mysql_raw.get("enabled", False)),
            host=str(mysql_raw.get("host", "127.0.0.1")).strip(),
            port=_port(mysql_raw.get("port", 3306), "mysql.port"),
            database=str(mysql_raw.get("database", "work7078_cont_app")).strip(),
            username=str(mysql_raw.get("username", "")).strip(),
            password_env=str(
                mysql_raw.get("password_env", "TAXLINK_MYSQL_PASSWORD")
            ).strip(),
            table=str(mysql_raw.get("table", "nf_importada")).strip(),
            connect_timeout_seconds=_positive_int(
                mysql_raw, "connect_timeout_seconds", 15
            ),
            batch_size=_positive_int(mysql_raw, "batch_size", 100),
        )
        mysql.validate()

        units = tuple(UnitConfig.from_dict(dict(item)) for item in units_raw)
        codes = [unit.code.lower() for unit in units]
        ids = [unit.system_unit_id for unit in units]
        tax_ids = [unit.tax_id for unit in units if unit.enabled]
        if len(codes) != len(set(codes)):
            raise ValueError("Os codes das unidades devem ser unicos.")
        if len(ids) != len(set(ids)):
            raise ValueError("Os system_unit_id das unidades devem ser unicos.")
        if len(tax_ids) != len(set(tax_ids)):
            raise ValueError("Os tax_id das unidades habilitadas devem ser unicos.")
        if not any(unit.enabled for unit in units):
            raise ValueError("Ao menos uma unidade deve estar habilitada.")
        return cls(source_path=source_path, pipeline=pipeline, mysql=mysql, units=units)


def _resolve_path(base_dir: Path, value: str) -> Path:
    """Transforma um caminho do TOML em caminho absoluto normalizado."""
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path.resolve()


def _positive_int(data: dict[str, Any], key: str, default: int) -> int:
    """Lê uma configuração inteira que obrigatoriamente deve ser positiva."""
    value = int(data.get(key, default))
    if value <= 0:
        raise ValueError(f"{key} deve ser maior que zero.")
    return value


def _port(value: object, key: str) -> int:
    """Valida uma porta TCP dentro do intervalo permitido."""
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError(f"{key} deve estar entre 1 e 65535.")
    return port
