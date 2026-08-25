"""Extração e roteamento dos PDFs de NFS-e produzidos pelo SAAM.

O arquivo de origem nunca é movido, alterado ou excluído. O roteador preserva o
nome original e recusa sobrescrever um destino com conteúdo diferente, evitando
perda silenciosa quando duas notas chegam com o mesmo nome de arquivo.
"""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from pypdf import PdfReader

from taxlink_nfse.config import PdfRouterConfig, UnitConfig, normalize_tax_id


TARGET_DIRECTORY = "02.01. SERVICOS CONTRATADOS"
WORKCENTER_MONTH_NAMES = (
    "JANEIRO",
    "FEVEREIRO",
    "MARÇO",
    "ABRIL",
    "MAIO",
    "JUNHO",
    "JULHO",
    "AGOSTO",
    "SETEMBRO",
    "OUTUBRO",
    "NOVEMBRO",
    "DEZEMBRO",
)


class PdfReadError(ValueError):
    """Indica que o conteúdo textual necessário não pôde ser lido do PDF."""


class PdfRoutingError(ValueError):
    """Indica que um PDF identificado não pode ser roteado com segurança."""


class PdfProcessingError(RuntimeError):
    """Acrescenta a etapa operacional sem ocultar a causa original da falha."""

    def __init__(self, stage: str, cause: Exception):
        super().__init__(str(cause))
        self.stage = stage


@dataclass(frozen=True, slots=True)
class PdfDocumentData:
    """Campos do PDF usados para auditoria e composição da competência."""

    issued_on: date
    company_name: str


@dataclass(slots=True)
class PdfRouteResult:
    """Contadores e erros produzidos por uma varredura do diretório de PDFs."""

    enabled: bool
    directory: str
    directory_available: bool = True
    scanned: int = 0
    copied: int = 0
    unchanged: int = 0
    ignored: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        """Retorna uma estrutura simples para o JSON emitido pela CLI."""
        return {
            "enabled": self.enabled,
            "directory": self.directory,
            "directory_available": self.directory_available,
            "scanned": self.scanned,
            "copied": self.copied,
            "unchanged": self.unchanged,
            "ignored": self.ignored,
            "failed": self.failed,
            "errors": self.errors,
        }


class PdfTextExtractor:
    """Extrai texto de PDFs digitais sem modificar o documento original."""

    def read_text(self, path: Path) -> str:
        """Lê todas as páginas e rejeita PDFs corrompidos, protegidos ou sem texto."""
        try:
            reader = PdfReader(path)
            if reader.is_encrypted and reader.decrypt("") == 0:
                raise PdfReadError("PDF protegido por senha.")
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        except PdfReadError:
            raise
        except Exception as exc:
            raise PdfReadError(f"Não foi possível ler o PDF: {exc}") from exc
        if not text.strip():
            raise PdfReadError(
                "PDF sem texto pesquisável; documentos digitalizados exigem OCR."
            )
        return text


class PdfInvoiceRouter:
    """Identifica a unidade, extrai a competência e copia PDFs para o arquivo oficial."""

    def __init__(
        self,
        config: PdfRouterConfig,
        units: tuple[UnitConfig, ...],
        extractor: PdfTextExtractor | None = None,
    ):
        """Recebe configuração e extrator substituível para manter testes isolados."""
        self.config = config
        self.units = tuple(
            unit
            for unit in units
            if unit.enabled and unit.pdf_destination_folder
        )
        self.extractor = extractor or PdfTextExtractor()
        self.logger = logging.getLogger(__name__)

    def route_all(self) -> PdfRouteResult:
        """Processa todos os PDFs e continua a varredura após falhas individuais."""
        source = self.config.source_directory
        result = PdfRouteResult(enabled=self.config.enabled, directory=str(source))
        if not self.config.enabled:
            return result
        if not source.is_dir():
            result.directory_available = False
            result.failed = 1
            message = f"Diretório de PDF indisponível: {source}"
            result.errors.append(message)
            self.logger.error(message)
            return result

        try:
            candidates = source.rglob("*") if self.config.recursive else source.iterdir()
            paths = sorted(
                path
                for path in candidates
                if path.is_file() and path.suffix.lower() == ".pdf"
            )
        except OSError as exc:
            result.failed = 1
            message = f"Falha ao listar o diretório de PDFs {source}: {exc}"
            result.errors.append(message)
            self.logger.error(message)
            return result
        for path in paths:
            result.scanned += 1
            try:
                outcome = self._route_one(path)
                if outcome == "copied":
                    result.copied += 1
                elif outcome == "unchanged":
                    result.unchanged += 1
                else:
                    # Uma unidade não mapeada não é erro operacional: a regra
                    # solicitada é deixar o PDF totalmente intocado na origem.
                    result.ignored += 1
            except PdfProcessingError as exc:
                result.failed += 1
                message = f"arquivo={path} etapa={exc.stage} erro={exc}"
                result.errors.append(message)
                self.logger.error("status=ERRO %s", message)
            except Exception as exc:
                result.failed += 1
                message = f"arquivo={path} etapa=processamento erro={exc}"
                result.errors.append(message)
                self.logger.error("status=ERRO %s", message)
        return result

    def _route_one(self, source_path: Path) -> str:
        """Roteia um arquivo, priorizando a primeira pasta sobre o CNPJ do PDF."""
        try:
            text = self.extractor.read_text(source_path)
        except Exception as exc:
            raise PdfProcessingError("leitura_pdf", exc) from exc

        try:
            unit = self._unit_from_first_directory(source_path)
        except Exception as exc:
            raise PdfProcessingError("identificacao_unidade", exc) from exc
        if unit is None:
            try:
                unit = self._unit_from_tax_ids(extract_cnpjs(text))
            except Exception as exc:
                raise PdfProcessingError("identificacao_unidade", exc) from exc
            if unit is None:
                self.logger.info(
                    "status=IGNORADO motivo=unidade_nao_configurada arquivo=%s",
                    source_path,
                )
                return "ignored"

        try:
            document = PdfDocumentData(
                issued_on=extract_emission_date(text),
                company_name=extract_company_name(text),
            )
        except Exception as exc:
            raise PdfProcessingError("extracao_data_emissao", exc) from exc
        profile = self.config.profile_for(unit.pdf_destination_profile)
        destination = self.destination_for(unit, document.issued_on, source_path.name)
        try:
            _prepare_destination_directory(destination)
            if destination.exists():
                if _same_file_content(source_path, destination):
                    self.logger.info(
                        "status=IGNORADO motivo=arquivo_ja_existente arquivo=%s "
                        "origem=%s destino=%s unidade=%s cnpj=%s perfil=%s "
                        "data_emissao=%s",
                        source_path.name,
                        source_path,
                        destination,
                        unit.code,
                        unit.tax_id,
                        profile.code,
                        document.issued_on.isoformat(),
                    )
                    return "unchanged"
                raise PdfRoutingError(
                    f"Destino já existe com conteúdo diferente: {destination}"
                )
            shutil.copy2(source_path, destination)
        except Exception as exc:
            raise PdfProcessingError("copia_destino", exc) from exc
        self.logger.info(
            "status=SUCESSO arquivo=%s origem=%s destino=%s unidade=%s cnpj=%s "
            "perfil=%s razao_social=%s data_emissao=%s",
            source_path.name,
            source_path,
            destination,
            unit.code,
            unit.tax_id,
            profile.code,
            document.company_name or "não identificada",
            document.issued_on.isoformat(),
        )
        return "copied"

    def _unit_from_first_directory(self, path: Path) -> UnitConfig | None:
        """Usa somente a primeira pasta relativa à origem, conforme a regra do SAAM."""
        relative = path.relative_to(self.config.source_directory)
        if len(relative.parts) < 2:
            return None
        identifier = relative.parts[0]
        matches = [unit for unit in self.units if _unit_matches_alias(unit, identifier)]
        if len(matches) > 1:
            raise PdfRoutingError(
                f"Primeira pasta identifica mais de uma unidade: {identifier}"
            )
        return matches[0] if matches else None

    def _unit_from_tax_ids(self, tax_ids: tuple[str, ...]) -> UnitConfig | None:
        """Compara todos os CNPJs do documento somente quando a pasta não resolveu."""
        matches = [unit for unit in self.units if unit.tax_id in tax_ids]
        if len(matches) > 1:
            raise PdfRoutingError("PDF contém CNPJs de mais de uma unidade configurada.")
        return matches[0] if matches else None

    def destination_for(self, unit: UnitConfig, issued_on: date, filename: str) -> Path:
        """Monta o caminho conforme o perfil contábil escolhido pela unidade."""
        profile = self.config.profile_for(unit.pdf_destination_profile)
        year_directory = profile.root / f"Ano {issued_on.year:04d}"
        if profile.layout == "agir":
            company_directory = (
                year_directory / "Empresas" / unit.pdf_destination_folder
            )
            month_directory = company_directory / f"{issued_on.month:02d}"
        elif profile.layout == "workcenter":
            company_directory = (
                year_directory
                / "Fis-Contábil"
                / "Empresas"
                / unit.pdf_destination_folder
            )
            month_directory = _workcenter_month_directory(
                company_directory, issued_on.month
            )
        else:  # Proteção adicional caso um objeto seja construído sem o loader.
            raise PdfRoutingError(
                f"Layout de destino PDF não suportado: {profile.layout}"
            )
        return month_directory / TARGET_DIRECTORY / filename


_CNPJ_PATTERN = re.compile(
    r"(?<!\d)(\d{2}[.\s/-]*\d{3}[.\s/-]*\d{3}[.\s/-]*\d{4}[.\s/-]*\d{2})(?!\d)"
)
_EMISSION_PATTERN = re.compile(
    r"(?:data(?:\s*(?:e|/)\s*hora)?\s+(?:da|de)\s+emiss[aã]o"
    r"(?:\s+(?:da\s+NFS-?e|do\s+documento(?:\s+fiscal)?))?|"
    r"emiss[aã]o)\s*[:\-]?\s*"
    r"(?P<date>\d{2}[./-]\d{2}[./-]\d{4}|\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)
_COMPANY_PATTERN = re.compile(
    r"(?:raz[aã]o\s+social|nome\s*/\s*raz[aã]o\s+social|"
    r"nome\s*/\s*nome\s+empresarial|nome\s+empresarial)"
    r"\s*:?\s*(?P<value>.*)$",
    re.IGNORECASE,
)


def extract_cnpjs(text: str) -> tuple[str, ...]:
    """Devolve CNPJs únicos, normalizados e na ordem em que aparecem."""
    found: list[str] = []
    for match in _CNPJ_PATTERN.finditer(text):
        tax_id = normalize_tax_id(match.group(1))
        if len(tax_id) == 14 and tax_id not in found:
            found.append(tax_id)
    return tuple(found)


def extract_emission_date(text: str) -> date:
    """Extrai apenas uma data explicitamente rotulada como emissão."""
    match = _EMISSION_PATTERN.search(text)
    if match is None:
        raise PdfReadError("Data de emissão não encontrada no PDF.")
    raw_date = match.group("date")
    for date_format in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw_date, date_format).date()
        except ValueError:
            continue
    raise PdfReadError(f"Data de emissão inválida: {raw_date}")


def extract_company_name(text: str) -> str:
    """Extrai a razão social para conferência no log, sem usá-la como chave fiscal."""
    lines = [line.strip() for line in text.splitlines()]
    for index, line in enumerate(lines):
        match = _COMPANY_PATTERN.search(line)
        if match is None:
            continue
        value = match.group("value").strip(" :-")
        if value:
            return value
        for following in lines[index + 1 :]:
            if following:
                return following.strip()
    return ""


def _unit_matches_alias(unit: UnitConfig, identifier: str) -> bool:
    """Compara pasta com aliases explícitos e identificadores já existentes."""
    folder_tax_id = normalize_tax_id(identifier)
    if folder_tax_id.isdigit() and len(folder_tax_id) == 14:
        return folder_tax_id == unit.tax_id
    candidate = _identifier_key(identifier)
    aliases = (unit.code, unit.name, *unit.pdf_source_aliases)
    return candidate in {_identifier_key(alias) for alias in aliases if alias}


def _identifier_key(value: str) -> str:
    """Normaliza acentos, caixa e pontuação usados em nomes de pastas."""
    decomposed = unicodedata.normalize("NFKD", value)
    ascii_value = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(re.findall(r"[A-Za-z0-9]+", ascii_value.casefold()))


def _workcenter_month_directory(company_directory: Path, month: int) -> Path:
    """Reutiliza a pasta mensal existente apesar de variações de espaçamento."""
    month_name = WORKCENTER_MONTH_NAMES[month - 1]
    canonical_name = f"{month:02d} - {month_name}"
    if not company_directory.is_dir():
        return company_directory / canonical_name
    try:
        matches = [
            child
            for child in company_directory.iterdir()
            if child.is_dir()
            and _identifier_key(child.name) == _identifier_key(canonical_name)
        ]
    except OSError as exc:
        raise PdfRoutingError(
            f"Não foi possível consultar os meses de {company_directory}: {exc}"
        ) from exc
    if len(matches) > 1:
        names = ", ".join(sorted(path.name for path in matches))
        raise PdfRoutingError(
            f"Mais de uma pasta corresponde ao mês {month:02d} em "
            f"{company_directory}: {names}"
        )
    return matches[0] if matches else company_directory / canonical_name


def _same_file_content(left: Path, right: Path) -> bool:
    """Evita recalcular hashes quando os tamanhos já demonstram diferença."""
    if left.stat().st_size != right.stat().st_size:
        return False
    return _sha256(left) == _sha256(right)


def _prepare_destination_directory(destination: Path) -> None:
    """Autoriza a cópia somente na pasta final contábil definida pelo projeto.

    A primeira verificação ocorre antes de criar diretórios. A segunda usa o
    caminho real depois da criação e também bloqueia junctions ou links que
    redirecionem a pasta fixa para um diretório com outro nome.
    """
    target_directory = destination.parent
    if target_directory.name != TARGET_DIRECTORY:
        raise PdfRoutingError(
            "Cópia bloqueada: a pasta final deve ser exatamente "
            f"'{TARGET_DIRECTORY}', recebido '{target_directory.name}'."
        )
    target_directory.mkdir(parents=True, exist_ok=True)
    resolved_directory = target_directory.resolve(strict=True)
    if resolved_directory.name != TARGET_DIRECTORY:
        raise PdfRoutingError(
            "Cópia bloqueada: o caminho real da pasta final não termina em "
            f"'{TARGET_DIRECTORY}': {resolved_directory}"
        )


def _sha256(path: Path) -> str:
    """Calcula o hash em blocos para não carregar PDFs grandes na memória."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
