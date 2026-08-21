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
class PdfRoutingConfig:
    """Origem e regras para copiar PDFs do SAM à árvore contábil oficial."""
    enabled: bool
    source_directory: Path
    destination_root: Path
    errors_directory: Path
    recursive: bool
    duplicate_strategy: str
    target_subdirectory: str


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
    """Relaciona o CNPJ do XML ou da pasta PDF à unidade configurada."""
    code: str
    tax_id: str
    name: str
    enabled: bool
    start_year: int | None = None
    destination_name: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "UnitConfig":
        """Converte e valida uma entrada ``[[units]]`` do TOML."""
        code = str(data.get("code", "")).strip()
        name = str(data.get("name", code)).strip()
        unit = cls(
            code=code,
            tax_id=normalize_tax_id(data.get("tax_id")),
            name=name,
            enabled=bool(data.get("enabled", True)),
            start_year=_optional_four_digit_year(data, "start_year", code),
            destination_name=str(data.get("destination_name", name)).strip(),
        )
        if not unit.code:
            raise ValueError("Toda unidade requer um code estavel.")
        if not unit.tax_id:
            raise ValueError(f"Unidade {unit.code} requer tax_id (CNPJ/CPF do tomador).")
        _validate_directory_name(
            unit.destination_name,
            f"Unidade {unit.code}: destination_name",
        )
        return unit


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Configuração completa e imutável utilizada durante a execução."""
    source_path: Path
    pipeline: PipelineConfig
    pdf_routing: PdfRoutingConfig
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
        pdf_raw = dict(raw.get("pdf_routing") or {})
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
        pdf_source = _resolve_path(
            base_dir, str(pdf_raw.get("source_directory", "sam"))
        )
        duplicate_strategy = str(
            pdf_raw.get("duplicate_strategy", "rename")
        ).strip().lower()
        if duplicate_strategy not in {"rename", "overwrite", "skip"}:
            raise ValueError(
                "pdf_routing.duplicate_strategy deve ser rename, overwrite ou skip."
            )
        target_subdirectory = str(
            pdf_raw.get(
                "target_subdirectory", "02.01. SERVICOS CONTRATADOS"
            )
        ).strip()
        _validate_directory_name(
            target_subdirectory, "pdf_routing.target_subdirectory"
        )
        pdf_routing = PdfRoutingConfig(
            enabled=bool(pdf_raw.get("enabled", False)),
            source_directory=pdf_source,
            destination_root=_resolve_path(
                base_dir, str(pdf_raw.get("destination_root", "."))
            ),
            errors_directory=_resolve_path(
                base_dir,
                str(pdf_raw.get("errors_directory", pdf_source / "erros")),
            ),
            recursive=bool(pdf_raw.get("recursive", False)),
            duplicate_strategy=duplicate_strategy,
            target_subdirectory=target_subdirectory,
        )
        if pdf_routing.enabled and not str(
            pdf_raw.get("destination_root", "")
        ).strip():
            raise ValueError(
                "pdf_routing habilitado requer destination_root configurado."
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
        tax_ids = [unit.tax_id for unit in units if unit.enabled]
        if len(codes) != len(set(codes)):
            raise ValueError("Os codes das unidades devem ser unicos.")
        if len(tax_ids) != len(set(tax_ids)):
            raise ValueError("Os tax_id das unidades habilitadas devem ser unicos.")
        if not any(unit.enabled for unit in units):
            raise ValueError("Ao menos uma unidade deve estar habilitada.")
        if not any(unit.enabled and unit.start_year is not None for unit in units):
            raise ValueError(
                "Nenhuma unidade habilitada possui start_year configurado."
            )
        return cls(
            source_path=source_path,
            pipeline=pipeline,
            pdf_routing=pdf_routing,
            mysql=mysql,
            units=units,
        )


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


def _optional_four_digit_year(
    data: dict[str, Any], key: str, unit_code: str
) -> int | None:
    """Valida o ano inicial quando ele estiver presente na unidade."""
    if key not in data:
        return None
    text = str(data[key]).strip()
    if not re.fullmatch(r"[1-9]\d{3}", text):
        raise ValueError(
            f"Unidade {unit_code}: {key} deve conter um ano com exatamente 4 digitos."
        )
    return int(text)


def _port(value: object, key: str) -> int:
    """Valida uma porta TCP dentro do intervalo permitido."""
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError(f"{key} deve estar entre 1 e 65535.")
    return port


def _validate_directory_name(value: str, key: str) -> None:
    """Rejeita componentes que poderiam escapar da árvore de destino."""
    if not value:
        raise ValueError(f"{key} nao pode ficar vazio.")
    if value in {".", ".."} or any(char in value for char in '<>:"/\\|?*'):
        raise ValueError(f"{key} deve ser apenas um nome de pasta valido.")
