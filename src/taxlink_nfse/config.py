"""Leitura e validação do arquivo ``config.toml``.

Os caminhos relativos são resolvidos a partir da pasta do próprio arquivo. A
senha MySQL não é aceita no TOML: somente o nome da variável de ambiente que a
contém é persistido.

O carregador aceita as chaves legadas do projeto e as chaves introduzidas na
versão multiunidade. Isso permite atualizar uma instalação sem interromper o
roteador PDF já implantado.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from datetime import time as clock_time
from pathlib import Path
from typing import Any


PDF_TARGET_DIRECTORY = "02.01. SERVICOS CONTRATADOS"
PDF_DESTINATION_LAYOUTS = frozenset({"agir", "workcenter"})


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
    """Diretórios, periodicidade contínua e horário da execução diária."""

    database_path: Path
    xml_directory: Path
    log_path: Path
    scan_interval_seconds: int
    recursive: bool
    daily_run_time: clock_time = clock_time(hour=2)


@dataclass(frozen=True, slots=True)
class PdfDestinationProfile:
    """Raiz e formato de diretórios usados por um grupo de empresas."""

    code: str
    root: Path
    layout: str

    @classmethod
    def from_dict(
        cls, data: dict[str, Any], base_dir: Path
    ) -> "PdfDestinationProfile":
        """Converte um ``[[pdf_router.destinations]]`` em perfil validado."""
        code = str(data.get("code", "")).strip()
        root_value = str(data.get("root", "")).strip()
        layout = str(data.get("layout", "")).strip().casefold()
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", code):
            raise ValueError(
                "pdf_router.destinations.code deve começar com letra e conter "
                "apenas letras, números, hífen ou underscore."
            )
        if not root_value:
            raise ValueError(f"Perfil PDF {code}: root não pode ficar vazio.")
        if layout not in PDF_DESTINATION_LAYOUTS:
            allowed = ", ".join(sorted(PDF_DESTINATION_LAYOUTS))
            raise ValueError(
                f"Perfil PDF {code}: layout deve ser um destes: {allowed}."
            )
        return cls(code=code, root=_resolve_path(base_dir, root_value), layout=layout)


@dataclass(frozen=True, slots=True)
class PdfRouterConfig:
    """Origem dos PDFs e perfis possíveis de destino contábil."""

    enabled: bool
    source_directory: Path
    recursive: bool
    default_destination_profile: str
    destination_profiles: tuple[PdfDestinationProfile, ...]

    @property
    def destination_root(self) -> Path:
        """Mantém compatibilidade com consumidores do antigo destino único."""
        return self.profile_for().root

    @property
    def destination_roots(self) -> tuple[Path, ...]:
        """Retorna raízes únicas para diagnóstico de todos os perfis."""
        roots: list[Path] = []
        for profile in self.destination_profiles:
            if profile.root not in roots:
                roots.append(profile.root)
        return tuple(roots)

    def profile_for(self, code: str = "") -> PdfDestinationProfile:
        """Resolve o perfil solicitado ou o perfil padrão da instalação."""
        requested = (code or self.default_destination_profile).casefold()
        matches = [
            profile
            for profile in self.destination_profiles
            if profile.code.casefold() == requested
        ]
        if len(matches) != 1:
            raise ValueError(f"Perfil de destino PDF não configurado: {code or requested}.")
        return matches[0]

    def validate(self) -> None:
        """Valida perfis e impede que um destino fique dentro da origem."""
        profile_codes = [profile.code.casefold() for profile in self.destination_profiles]
        if not profile_codes:
            raise ValueError("pdf_router requer ao menos um perfil de destino.")
        if len(profile_codes) != len(set(profile_codes)):
            raise ValueError("Os codes dos perfis de destino PDF devem ser únicos.")
        self.profile_for()
        if not self.enabled:
            return
        if not self.source_directory.is_absolute():
            raise ValueError("pdf_router.source_directory deve ser um caminho absoluto.")
        for profile in self.destination_profiles:
            if not profile.root.is_absolute():
                raise ValueError(f"Perfil PDF {profile.code}: root deve ser absoluto.")
            if profile.root == self.source_directory or profile.root.is_relative_to(
                self.source_directory
            ):
                raise ValueError(
                    f"Perfil PDF {profile.code}: root não pode ficar dentro de "
                    "source_directory."
                )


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

    code: str
    tax_id: str
    name: str
    enabled: bool
    system_unit_id: int | None = None
    start_year: int | None = None
    destination_name: str = ""
    pdf_source_aliases: tuple[str, ...] = ()
    pdf_destination_folder: str = ""
    pdf_destination_profile: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "UnitConfig":
        """Converte e valida uma entrada ``[[units]]`` do TOML."""
        code = str(data.get("code", "")).strip()
        name = str(data.get("name", code)).strip()
        aliases_raw = data.get("pdf_source_aliases") or []
        if not isinstance(aliases_raw, list):
            raise ValueError(
                f"Unidade {code or '?'} requer pdf_source_aliases como uma lista."
            )
        aliases = tuple(str(item).strip() for item in aliases_raw if str(item).strip())

        legacy_destination = str(data.get("pdf_destination_folder", "")).strip()
        destination_name = str(
            data.get("destination_name", legacy_destination or name)
        ).strip()
        pdf_destination = legacy_destination or destination_name
        system_unit_id = _optional_positive_int(data, "system_unit_id", code)

        unit = cls(
            code=code,
            tax_id=normalize_tax_id(data.get("tax_id")),
            name=name,
            enabled=bool(data.get("enabled", True)),
            system_unit_id=system_unit_id,
            start_year=_optional_four_digit_year(data, "start_year", code),
            destination_name=destination_name,
            pdf_source_aliases=aliases,
            pdf_destination_folder=pdf_destination,
            pdf_destination_profile=str(
                data.get("pdf_destination_profile", "")
            ).strip(),
        )
        if not unit.code:
            raise ValueError("Toda unidade requer um code estavel.")
        if not unit.tax_id:
            raise ValueError(f"Unidade {unit.code} requer tax_id (CNPJ/CPF do tomador).")
        _validate_directory_name(
            unit.destination_name, f"Unidade {unit.code}: destination_name"
        )
        _validate_directory_name(
            unit.pdf_destination_folder,
            f"Unidade {unit.code}: pdf_destination_folder",
        )
        return unit


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Configuração completa e imutável utilizada durante a execução."""

    source_path: Path
    pipeline: PipelineConfig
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
        uses_network_pdf_section = "pdf_router" not in raw and "pdf_routing" in raw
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
            daily_run_time=_daily_time(pipeline_raw, "daily_run_time", "02:00"),
        )

        target_subdirectory = str(
            pdf_raw.get("target_subdirectory", PDF_TARGET_DIRECTORY)
        ).strip()
        if target_subdirectory != PDF_TARGET_DIRECTORY:
            raise ValueError(
                "A pasta final dos PDFs deve ser exatamente "
                f"'{PDF_TARGET_DIRECTORY}'."
            )
        default_source = r"C:\SAAM\PDF"
        default_destination = "." if uses_network_pdf_section else r"X:\AGIR"
        destination_root = _resolve_path(
            base_dir, str(pdf_raw.get("destination_root", default_destination))
        )
        # A configuração nova tratava destination_root como drive (por exemplo,
        # X:\). O roteador preservado recebe diretamente a raiz X:\AGIR.
        if uses_network_pdf_section and destination_root.name.casefold() != "agir":
            destination_root = destination_root / "AGIR"
        profiles_raw = pdf_raw.get("destinations") or []
        if not isinstance(profiles_raw, list):
            raise ValueError(
                "pdf_router.destinations deve ser uma lista de perfis [[...]]."
            )
        destination_profiles = tuple(
            PdfDestinationProfile.from_dict(dict(item), base_dir)
            for item in profiles_raw
        )
        # ``destination_root`` continua representando implicitamente o perfil
        # AGIR para que instalações anteriores não precisem alterar o TOML.
        if not any(
            profile.code.casefold() == "agir" for profile in destination_profiles
        ):
            destination_profiles = (
                PdfDestinationProfile("agir", destination_root, "agir"),
                *destination_profiles,
            )
        pdf_router = PdfRouterConfig(
            enabled=bool(pdf_raw.get("enabled", False)),
            source_directory=_resolve_path(
                base_dir, str(pdf_raw.get("source_directory", default_source))
            ),
            recursive=bool(pdf_raw.get("recursive", True)),
            default_destination_profile=str(
                pdf_raw.get("default_destination_profile", "agir")
            ).strip(),
            destination_profiles=destination_profiles,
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

        units = tuple(UnitConfig.from_dict(dict(item)) for item in units_raw)
        codes = [unit.code.casefold() for unit in units]
        ids = [unit.system_unit_id for unit in units if unit.system_unit_id is not None]
        tax_ids = [unit.tax_id for unit in units if unit.enabled]
        if len(codes) != len(set(codes)):
            raise ValueError("Os codes das unidades devem ser unicos.")
        if len(ids) != len(set(ids)):
            raise ValueError("Os system_unit_id informados devem ser unicos.")
        if len(tax_ids) != len(set(tax_ids)):
            raise ValueError("Os tax_id das unidades habilitadas devem ser unicos.")
        for unit in units:
            if unit.pdf_destination_profile:
                try:
                    pdf_router.profile_for(unit.pdf_destination_profile)
                except ValueError as exc:
                    raise ValueError(
                        f"Unidade {unit.code}: {exc}"
                    ) from exc
        if not any(unit.enabled for unit in units):
            raise ValueError("Ao menos uma unidade deve estar habilitada.")
        if pdf_router.enabled and not any(
            unit.enabled and unit.pdf_destination_folder for unit in units
        ):
            raise ValueError(
                "PDF router habilitado requer uma pasta de destino em ao menos uma unidade."
            )
        return cls(
            source_path=source_path,
            pipeline=pipeline,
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
    data: dict[str, Any], key: str, unit_code: str
) -> int | None:
    """Lê um inteiro positivo opcional, mantendo configs antigas compatíveis."""
    if key not in data or str(data[key]).strip() == "":
        return None
    try:
        value = int(data[key])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Unidade {unit_code}: {key} deve ser inteiro.") from exc
    if value <= 0:
        raise ValueError(f"Unidade {unit_code}: {key} deve ser maior que zero.")
    return value


def _daily_time(data: dict[str, Any], key: str, default: str) -> clock_time:
    """Lê um horário local estrito no formato ``HH:MM``."""
    value = str(data.get(key, default)).strip()
    match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", value)
    if match is None:
        raise ValueError(f"{key} deve estar no formato HH:MM entre 00:00 e 23:59.")
    return clock_time(hour=int(match.group(1)), minute=int(match.group(2)))


def _optional_four_digit_year(
    data: dict[str, Any], key: str, unit_code: str
) -> int | None:
    """Valida o ano inicial quando ele estiver presente na unidade."""
    if key not in data or str(data[key]).strip() == "":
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
    if (
        value in {".", ".."}
        or Path(value).name != value
        or any(char in value for char in '<>:"/\\|?*')
        or value.endswith((" ", "."))
    ):
        raise ValueError(f"{key} deve ser apenas um nome de pasta valido.")
