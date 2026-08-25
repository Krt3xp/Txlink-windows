"""Varredura do diretório SAAM e importação dos arquivos XML para o SQLite."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field, replace
from pathlib import Path

from taxlink_nfse.config import PipelineConfig, UnitConfig, normalize_tax_id
from taxlink_nfse.parser import NfseXmlParser, XmlParseError
from taxlink_nfse.storage import SqliteRepository


@dataclass(slots=True)
class ImportResult:
    """Contadores de uma varredura, exibidos no terminal e gravados no log."""
    directory: str
    directory_available: bool = True
    scanned: int = 0
    skipped: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    events: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        """Retorna uma estrutura serializável como JSON."""
        return {
            "directory": self.directory,
            "directory_available": self.directory_available,
            "scanned": self.scanned,
            "skipped": self.skipped,
            "inserted": self.inserted,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "events": self.events,
            "failed": self.failed,
            "errors": self.errors,
        }


class XmlDirectoryImporter:
    """Processa todos os XMLs e associa cada documento à unidade correta."""
    def __init__(
        self,
        config: PipelineConfig,
        units: tuple[UnitConfig, ...],
        repository: SqliteRepository,
        parser: NfseXmlParser | None = None,
    ):
        """Recebe dependências prontas para facilitar testes sem acesso externo."""
        self.config = config
        # ``start_year`` foi adicionado depois das primeiras instalações. Uma
        # unidade sem esse campo continua ativa e é varrida sem corte por ano;
        # quando informado, o filtro otimizado é aplicado.
        self.units = tuple(unit for unit in units if unit.enabled)
        self.repository = repository
        self.parser = parser or NfseXmlParser()
        self.logger = logging.getLogger(__name__)

    def import_all(self) -> ImportResult:
        """Varre a árvore configurada e consolida cada XML no SQLite.

        Arquivos cuja assinatura já foi registrada são ignorados sem leitura.
        Um XML novo ou substituído é consolidado de forma idempotente.
        """
        directory = self.config.xml_directory
        result = ImportResult(directory=str(directory))
        if not directory.is_dir():
            result.directory_available = False
            result.failed = 1
            result.errors.append(f"Diretório de XML indisponível: {directory}")
            self.logger.debug("Diretorio de XML indisponivel: %s", directory)
            return result

        processed_signatures = self.repository.processed_xml_signatures()
        paths = self._xml_paths(directory)
        for path in paths:
            result.scanned += 1
            try:
                relative_path = path.relative_to(directory).as_posix().casefold()
                file_stat = path.stat()
                signature = (int(file_stat.st_size), int(file_stat.st_mtime_ns))
                if processed_signatures.get(relative_path) == signature:
                    result.skipped += 1
                    continue

                document = self.parser.parse_file(path)
                unit = self._resolve_unit(document.unidade_cnpj, path)
                if not document.unidade_cnpj:
                    document = replace(document, unidade_cnpj=unit.tax_id)
                outcome = self.repository.upsert_document_for_file(
                    document,
                    relative_path,
                    signature[0],
                    signature[1],
                )
                processed_signatures[relative_path] = signature
                if outcome == "inserted":
                    result.inserted += 1
                elif outcome == "updated":
                    result.updated += 1
                else:
                    result.unchanged += 1
                if document.is_event:
                    result.events += 1
            except (OSError, ValueError, XmlParseError) as exc:
                result.failed += 1
                message = f"{path}: {exc}"
                result.errors.append(message)
                self.logger.error("Falha ao importar XML: %s", message)
        return result

    def _xml_paths(self, directory: Path) -> list[Path]:
        """Lista XMLs sem entrar nas pastas de CNPJs não configurados.

        O SAAM organiza os arquivos como ``CNPJ/Ano/Mês``. A poda acontece
        durante a caminhada dos diretórios, antes de abrir qualquer XML da
        unidade. Os ``tax_id`` já chegam normalizados pelo carregador do TOML,
        portanto tanto ``05.029...`` quanto ``05029...`` na configuração
        correspondem ao nome de pasta sem pontuação.
        """
        if not self.config.recursive:
            return sorted(
                path
                for path in directory.iterdir()
                if path.is_file() and path.suffix.lower() == ".xml"
            )

        configured_tax_ids = {unit.tax_id for unit in self.units}
        configured_unit_start_years: dict[str, int] = {}
        for unit in self.units:
            if unit.start_year is None:
                continue
            start_year = int(unit.start_year)
            configured_unit_start_years[unit.code.casefold()] = start_year
            configured_unit_start_years[unit.tax_id] = start_year
        paths: list[Path] = []
        for current_directory, child_directories, filenames in os.walk(directory):
            # Alterar child_directories in-place impede o os.walk de visitar a
            # árvore inteira de uma unidade ausente ou desabilitada no TOML.
            child_directories[:] = [
                name
                for name in child_directories
                if not _is_unconfigured_tax_id_directory(name, configured_tax_ids)
            ]
            current_path = Path(current_directory)
            unit_start_year = configured_unit_start_years.get(
                _unit_directory_key(current_path.name)
            )
            if current_path.parent == directory and unit_start_year is not None:
                eligible_years = sorted(
                    (
                        name
                        for name in child_directories
                        if _is_year_directory(name)
                        and int(name) >= unit_start_year
                    ),
                    key=int,
                    reverse=True,
                )[:2]
                selected_years = set(eligible_years)
                # Pastas que não representam ano são preservadas para manter
                # compatibilidade com eventos organizados pelo code da unidade.
                child_directories[:] = [
                    name
                    for name in child_directories
                    if not _is_year_directory(name) or name in selected_years
                ]
            paths.extend(
                current_path / filename
                for filename in filenames
                if Path(filename).suffix.lower() == ".xml"
            )
        return sorted(paths)

    def _resolve_unit(self, taker_tax_id: str, path: Path) -> UnitConfig:
        """Determina a unidade pelo CNPJ do XML ou pelas pastas do SAAM."""
        # O CNPJ do tomador presente no XML é a fonte de maior confiança.
        if taker_tax_id:
            matches = [unit for unit in self.units if unit.tax_id == taker_tax_id]
            if len(matches) == 1:
                return matches[0]

        # Eventos frequentemente não informam o tomador. Nesses casos aceitamos
        # CNPJ (com ou sem pontuação) ou code em uma subpasta.
        path_parts = {part.lower() for part in path.parts}
        path_tax_ids = {normalize_tax_id(part) for part in path.parts}
        path_matches = [
            unit
            for unit in self.units
            if unit.code.lower() in path_parts
            or unit.tax_id in path_tax_ids
        ]
        if len(path_matches) == 1:
            return path_matches[0]
        if taker_tax_id:
            raise ValueError(f"Nenhuma unidade configurada para o tomador {taker_tax_id}.")
        raise ValueError(
            "XML sem CNPJ do tomador; coloque-o em uma subpasta com o code da unidade."
        )


def _is_unconfigured_tax_id_directory(
    directory_name: str, configured_tax_ids: set[str]
) -> bool:
    """Reconhece uma pasta de CNPJ sem formatação que deve ser ignorada."""
    return (
        len(directory_name) == 14
        and directory_name.isdigit()
        and normalize_tax_id(directory_name) not in configured_tax_ids
    )


def _is_year_directory(directory_name: str) -> bool:
    """Reconhece somente pastas cujo nome seja um ano com quatro dígitos."""
    return len(directory_name) == 4 and directory_name.isdigit()


def _unit_directory_key(directory_name: str) -> str:
    """Normaliza o nome de pasta para comparar CNPJ sem máscara ou code."""
    if len(directory_name) == 14 and directory_name.isdigit():
        return normalize_tax_id(directory_name)
    return directory_name.casefold()
