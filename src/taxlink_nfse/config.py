"""Leitura e validação do arquivo ``config.toml``.

Os caminhos relativos são resolvidos a partir da pasta do próprio arquivo. A
senha MySQL não é aceita no TOML: somente o nome da variável de ambiente que a
contém é persistido.

Cada unidade informa um modelo completo de destino PDF. Os componentes ``YYYY``
e ``MM`` são resolvidos pelo roteador conforme a data de emissão.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from datetime import time as clock_time
from pathlib import Path
from typing import Any


PDF_TARGET_DIRECTORY = "02.01. SERVICOS CONTRATADOS"


def normalize_tax_id(value: object) -> str:
    """Retorna CPF/CNPJ sem pontuação e preserva zeros à esquerda."""
    cleaned = re.sub(r"[^0-9A-Za-z]", "", str(value or "")).upper()
    if cleaned.isdigit():
        if 11 < len(cleaned) <= 14:
            return cleaned.zfill(14)
        if 0 < len(cleaned) <= 11:
            return cleaned.zfill(11)
    return cleaned


def format_cnpj(value: object) -> str:
    """Formata um CNPJ normalizado sem alterar identificadores desconhecidos."""
    normalized = normalize_tax_id(value)
    if normalized.isdigit() and len(normalized) == 14:
        return (
            f"{normalized[:2]}.{normalized[2:5]}.{normalized[5:8]}/"
            f"{normalized[8:12]}-{normalized[12:]}"
        )
    return normalized


@dataclass(frozen=True, slots=True)
class PipelineConfig:
    """Persistência, logs e periodicidade da execução."""

    database_path: Path
    log_path: Path
    scan_interval_seconds: int
    daily_run_time: clock_time = clock_time(hour=2)


@dataclass(frozen=True, slots=True)
class XmlRouterConfig:
    """Origem e modo de varredura dos XMLs produzidos pelo SAAM."""

    enabled: bool
    source_directory: Path
    recursive: bool

    def validate(self) -> None:
        """Valida a origem somente quando a importação estiver habilitada."""
        if self.enabled and not self.source_directory.is_absolute():
            raise ValueError("xml_router.source_directory deve ser um caminho absoluto.")


@dataclass(frozen=True, slots=True)
class PdfRouterConfig:
    """Origem e modo de varredura dos PDFs produzidos pelo SAAM."""

    enabled: bool
    source_directory: Path
    recursive: bool

    def validate(self) -> None:
        """Valida a origem quando o roteamento estiver habilitado."""
        if not self.enabled:
            return
        if not self.source_directory.is_absolute():
            raise ValueError("pdf_router.source_directory deve ser um caminho absoluto.")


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
    """Mapeia uma unidade fiscal e seus identificadores de pastas."""

    tax_id: str
    name: str
    xml_enabled: bool
    pdf_enabled: bool
    system_unit_id: int | None = None
    start_year: int | None = None
    pdf_destination_path: Path | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any], base_dir: Path) -> "UnitConfig":
        """Converte e valida uma entrada ``[[units]]`` do TOML."""
        tax_id = normalize_tax_id(data.get("tax_id"))
        name = str(data.get("name", tax_id)).strip()
        pdf_destination_value = str(data.get("pdf_destination_path", "")).strip()
        pdf_destination_path = (
            _resolve_path(base_dir, pdf_destination_value)
            if pdf_destination_value
            else None
        )
        unit_identifier = tax_id or "?"
        system_unit_id = _optional_positive_int(
            data, "system_unit_id", unit_identifier
        )
        legacy_enabled = bool(data.get("enabled", True))

        unit = cls(
            tax_id=tax_id,
            name=name,
            xml_enabled=bool(data.get("xml_enabled", legacy_enabled)),
            pdf_enabled=bool(data.get("pdf_enabled", legacy_enabled)),
            system_unit_id=system_unit_id,
            start_year=_optional_four_digit_year(
                data, "start_year", unit_identifier
            ),
            pdf_destination_path=pdf_destination_path,
        )
        if not unit.tax_id:
            raise ValueError("Toda unidade requer tax_id (CNPJ/CPF do tomador).")
        if unit.pdf_destination_path is not None:
            _validate_pdf_destination_path(unit.pdf_destination_path, unit.tax_id)
        return unit


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Configuração completa e imutável utilizada durante a execução."""

    source_path: Path
    pipeline: PipelineConfig
    xml_router: XmlRouterConfig
    pdf_router: PdfRouterConfig
    mysql: MysqlConfig
    units: tuple[UnitConfig, ...]

    @property
    def pdf_routing(self) -> PdfRouterConfig:
        """Alias de compatibilidade para configurações da versão da rede."""
        return self.pdf_router

    @classmethod
    def load(cls, path: str | Path) -> "AppConfig":
        """Carrega o TOML, aplica padrões e rejeita ambiguidades."""
        source_path = Path(path).expanduser().resolve()
        if not source_path.is_file():
            raise FileNotFoundError(f"Arquivo de configuracao nao encontrado: {source_path}")
        with source_path.open("rb") as config_file:
            raw = tomllib.load(config_file)

        base_dir = source_path.parent
        pipeline_raw = dict(raw.get("pipeline") or {})
        xml_raw = dict(raw.get("xml_router") or {})
        pdf_raw = dict(raw.get("pdf_router") or raw.get("pdf_routing") or {})
        mysql_raw = dict(raw.get("mysql") or {})
        units_raw = raw.get("units") or []
        if not isinstance(units_raw, list) or not units_raw:
            raise ValueError("A configuracao deve conter ao menos uma [[units]].")

        pipeline = PipelineConfig(
            database_path=_resolve_path(
                base_dir,
                str(pipeline_raw.get("database_path", "data/taxlink-nfse.sqlite3")),
            ),
            log_path=_resolve_path(
                base_dir, str(pipeline_raw.get("log_path", "logs/taxlink-nfse.log"))
            ),
            scan_interval_seconds=_positive_int(
                pipeline_raw, "scan_interval_seconds", 60
            ),
            daily_run_time=_daily_time(pipeline_raw, "daily_run_time", "02:00"),
        )

        # Compatibilidade: instalações anteriores mantinham estas duas chaves
        # em [pipeline]. A nova seção tem precedência quando estiver presente.
        legacy_xml = "xml_router" not in raw
        xml_router = XmlRouterConfig(
            enabled=bool(xml_raw.get("enabled", True)),
            source_directory=_resolve_path(
                base_dir,
                str(
                    xml_raw.get(
                        "source_directory",
                        pipeline_raw.get("xml_directory", "xml")
                        if legacy_xml
                        else "xml",
                    )
                ),
            ),
            recursive=bool(
                xml_raw.get(
                    "recursive",
                    pipeline_raw.get("recursive", True) if legacy_xml else True,
                )
            ),
        )
        xml_router.validate()

        default_source = r"C:\SAAM\PDF"
        pdf_router = PdfRouterConfig(
            enabled=bool(pdf_raw.get("enabled", False)),
            source_directory=_resolve_path(
                base_dir, str(pdf_raw.get("source_directory", default_source))
            ),
            recursive=bool(pdf_raw.get("recursive", True)),
        )
        pdf_router.validate()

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

        if not xml_router.enabled and not pdf_router.enabled:
            raise ValueError(
                "Ao menos um serviço deve estar habilitado: xml_router ou pdf_router."
            )

        units = tuple(UnitConfig.from_dict(dict(item), base_dir) for item in units_raw)
        ids = [unit.system_unit_id for unit in units if unit.system_unit_id is not None]
        xml_tax_ids = [unit.tax_id for unit in units if unit.xml_enabled]
        pdf_tax_ids = [unit.tax_id for unit in units if unit.pdf_enabled]
        if len(ids) != len(set(ids)):
            raise ValueError("Os system_unit_id informados devem ser unicos.")
        if len(xml_tax_ids) != len(set(xml_tax_ids)):
            raise ValueError(
                "Os tax_id das unidades habilitadas para XML devem ser unicos."
            )
        if len(pdf_tax_ids) != len(set(pdf_tax_ids)):
            raise ValueError(
                "Os tax_id das unidades habilitadas para PDF devem ser unicos."
            )
        pdf_units = [unit for unit in units if unit.pdf_enabled]
        for unit in pdf_units:
            if unit.pdf_destination_path is None:
                raise ValueError(
                    f"Unidade {unit.tax_id}: pdf_enabled requer pdf_destination_path."
                )
        if not any(unit.xml_enabled or unit.pdf_enabled for unit in units):
            raise ValueError(
                "Ao menos uma unidade deve ter xml_enabled ou pdf_enabled habilitado."
            )
        if pdf_router.enabled:
            for unit in pdf_units:
                destination = unit.pdf_destination_path
                assert destination is not None
                if destination == pdf_router.source_directory or destination.is_relative_to(
                    pdf_router.source_directory
                ):
                    raise ValueError(
                        f"Unidade {unit.tax_id}: pdf_destination_path não pode ficar "
                        "dentro de source_directory."
                    )
        return cls(
            source_path=source_path,
            pipeline=pipeline,
            xml_router=xml_router,
            pdf_router=pdf_router,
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
    """Lê uma configuração inteira obrigatoriamente positiva."""
    value = int(data.get(key, default))
    if value <= 0:
        raise ValueError(f"{key} deve ser maior que zero.")
    return value


def _optional_positive_int(
    data: dict[str, Any], key: str, unit_tax_id: str
) -> int | None:
    """Lê um inteiro positivo opcional, mantendo configs antigas compatíveis."""
    if key not in data or str(data[key]).strip() == "":
        return None
    try:
        value = int(data[key])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Unidade {unit_tax_id}: {key} deve ser inteiro.") from exc
    if value <= 0:
        raise ValueError(f"Unidade {unit_tax_id}: {key} deve ser maior que zero.")
    return value


def _daily_time(data: dict[str, Any], key: str, default: str) -> clock_time:
    """Lê um horário local estrito no formato ``HH:MM``."""
    value = str(data.get(key, default)).strip()
    match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", value)
    if match is None:
        raise ValueError(f"{key} deve estar no formato HH:MM entre 00:00 e 23:59.")
    return clock_time(hour=int(match.group(1)), minute=int(match.group(2)))


def _optional_four_digit_year(
    data: dict[str, Any], key: str, unit_tax_id: str
) -> int | None:
    """Valida o ano inicial quando ele estiver presente na unidade."""
    if key not in data or str(data[key]).strip() == "":
        return None
    text = str(data[key]).strip()
    if not re.fullmatch(r"[1-9]\d{3}", text):
        raise ValueError(
            f"Unidade {unit_tax_id}: {key} deve conter um ano com exatamente 4 digitos."
        )
    return int(text)


def _port(value: object, key: str) -> int:
    """Valida uma porta TCP dentro do intervalo permitido."""
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError(f"{key} deve estar entre 1 e 65535.")
    return port


def _validate_pdf_destination_path(path: Path, unit_tax_id: str) -> None:
    """Exige um modelo absoluto, inequívoco e terminado na pasta contábil fixa."""
    if not path.is_absolute():
        raise ValueError(
            f"Unidade {unit_tax_id}: pdf_destination_path deve ser absoluto."
        )
    parts = path.parts
    if parts.count("YYYY") != 1 or parts.count("MM") != 1:
        raise ValueError(
            f"Unidade {unit_tax_id}: pdf_destination_path requer exatamente um "
            "componente YYYY e um componente MM."
        )
    if parts.index("YYYY") >= parts.index("MM"):
        raise ValueError(
            f"Unidade {unit_tax_id}: YYYY deve aparecer antes de MM em "
            "pdf_destination_path."
        )
    if path.name != PDF_TARGET_DIRECTORY:
        raise ValueError(
            f"Unidade {unit_tax_id}: pdf_destination_path deve terminar em "
            f"'{PDF_TARGET_DIRECTORY}'."
        )
