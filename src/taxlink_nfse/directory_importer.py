from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from taxlink_nfse.config import PipelineConfig, UnitConfig, normalize_tax_id
from taxlink_nfse.parser import NfseXmlParser, XmlParseError
from taxlink_nfse.storage import SqliteRepository


@dataclass(slots=True)
class ImportResult:
    directory: str
    directory_available: bool = True
    scanned: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    events: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "directory": self.directory,
            "directory_available": self.directory_available,
            "scanned": self.scanned,
            "inserted": self.inserted,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "events": self.events,
            "failed": self.failed,
            "errors": self.errors,
        }


class XmlDirectoryImporter:
    def __init__(
        self,
        config: PipelineConfig,
        units: tuple[UnitConfig, ...],
        repository: SqliteRepository,
        parser: NfseXmlParser | None = None,
    ):
        self.config = config
        self.units = tuple(unit for unit in units if unit.enabled)
        self.repository = repository
        self.parser = parser or NfseXmlParser()
        self.logger = logging.getLogger(__name__)

    def import_all(self) -> ImportResult:
        directory = self.config.xml_directory
        result = ImportResult(directory=str(directory))
        if not directory.is_dir():
            result.directory_available = False
            self.logger.warning("Diretorio de XML ainda nao esta disponivel: %s", directory)
            return result

        candidates = directory.rglob("*") if self.config.recursive else directory.iterdir()
        paths = sorted(
            path
            for path in candidates
            if path.is_file() and path.suffix.lower() == ".xml"
        )
        for path in paths:
            result.scanned += 1
            try:
                document = self.parser.parse_file(path)
                unit = self._resolve_unit(document.unidade_cnpj, path)
                outcome = self.repository.upsert_document(unit.system_unit_id, document)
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

    def _resolve_unit(self, taker_tax_id: str, path: Path) -> UnitConfig:
        if taker_tax_id:
            matches = [unit for unit in self.units if unit.tax_id == taker_tax_id]
            if len(matches) == 1:
                return matches[0]

        # Event XMLs commonly omit the taker. Subdirectories named after the
        # unit code or system_unit_id are therefore supported for multiple units.
        path_parts = {part.lower() for part in path.parts}
        path_tax_ids = {normalize_tax_id(part) for part in path.parts}
        path_matches = [
            unit
            for unit in self.units
            if unit.code.lower() in path_parts
            or str(unit.system_unit_id) in path_parts
            or unit.tax_id in path_tax_ids
        ]
        if len(path_matches) == 1:
            return path_matches[0]
        if len(self.units) == 1:
            return self.units[0]
        if taker_tax_id:
            raise ValueError(f"Nenhuma unidade configurada para o tomador {taker_tax_id}.")
        raise ValueError(
            "XML sem CNPJ do tomador; coloque-o em uma subpasta com o code da unidade."
        )
