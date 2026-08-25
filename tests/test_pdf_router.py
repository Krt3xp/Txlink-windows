"""Testes do roteamento seguro de PDFs por unidade e competência."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from taxlink_nfse.pdf_router import (
    PdfInvoiceRouter,
    PdfReadError,
    PdfTextExtractor,
    extract_cnpjs,
    extract_company_name,
    extract_emission_date,
)
from tests.helpers import write_config


class FakePdfTextExtractor:
    """Substitui somente a leitura binária; parsing e roteamento continuam reais."""

    def __init__(self, text: str = "", error: Exception | None = None):
        self.text = text
        self.error = error
        self.paths: list[Path] = []

    def read_text(self, path: Path) -> str:
        self.paths.append(path)
        if self.error:
            raise self.error
        return self.text


class WrongTargetPdfRouter(PdfInvoiceRouter):
    """Simula uma regressão futura que tente copiar para outra pasta final."""

    def destination_for(self, unit, issued_on, filename):
        return self.config.destination_root / "PASTA INCORRETA" / filename


class PdfRouterTests(unittest.TestCase):
    """Garante prioridade da pasta, fallback por CNPJ e cópia idempotente."""

    def test_routes_by_first_directory_without_cnpj_in_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "PASTA U1" / "nota.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"pdf-original")
            config = write_config(root, pdf_enabled=True)
            extractor = FakePdfTextExtractor(
                "Razão Social: Unidade Teste\nData de Emissão: 15/01/2026"
            )
            router = PdfInvoiceRouter(config.pdf_router, config.units, extractor)

            with self.assertLogs("taxlink_nfse.pdf_router", level="INFO") as logs:
                first = router.route_all()
                second = router.route_all()

            destination = (
                root
                / "archive"
                / "AGIR"
                / "Ano 2026"
                / "Empresas"
                / "AGIR 03 - Unidade Teste"
                / "01"
                / "02.01. SERVICOS CONTRATADOS"
                / "nota.pdf"
            )
            self.assertEqual(destination.read_bytes(), b"pdf-original")
            self.assertEqual(first.copied, 1)
            self.assertEqual(second.unchanged, 1)
            operation_log = "\n".join(logs.output)
            self.assertIn(f"origem={source_file}", operation_log)
            self.assertIn(f"destino={destination}", operation_log)
            self.assertIn("status=SUCESSO", operation_log)
            self.assertIn("status=IGNORADO motivo=arquivo_ja_existente", operation_log)
            self.assertIn("unidade=u1", operation_log)
            self.assertIn("cnpj=05029600000368", operation_log)
            self.assertIn("data_emissao=2026-01-15", operation_log)

    def test_falls_back_to_configured_cnpj_when_pdf_is_at_source_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "nota-raiz.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"pdf-original")
            config = write_config(root, pdf_enabled=True)
            extractor = FakePdfTextExtractor(
                "CNPJ Destinatário 05.029.600/0003-68\n"
                "Data/Hora da Emissão da NFS-e: 2026-07-20\n"
                "Nome Empresarial: Unidade Teste"
            )

            result = PdfInvoiceRouter(
                config.pdf_router, config.units, extractor
            ).route_all()

            self.assertEqual(result.copied, 1)
            expected = (
                root
                / "archive"
                / "AGIR"
                / "Ano 2026"
                / "Empresas"
                / "AGIR 03 - Unidade Teste"
                / "07"
                / "02.01. SERVICOS CONTRATADOS"
                / "nota-raiz.pdf"
            )
            self.assertTrue(expected.is_file())

    def test_routes_workcenter_profile_and_reuses_existing_month_name(self) -> None:
        """WorkCenter inclui Fis-Contábil e aceita mês existente sem espaço padrão."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "PASTA U1" / "nota.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"pdf-workcenter")
            config = write_config(
                root,
                pdf_enabled=True,
                pdf_destination_profile="workcenter",
            )
            company_directory = (
                root
                / "archive"
                / "WorkCenter"
                / "Ano 2026"
                / "Fis-Contábil"
                / "Empresas"
                / "AGIR 03 - Unidade Teste"
            )
            existing_month = company_directory / "06- JUNHO"
            existing_month.mkdir(parents=True)
            extractor = FakePdfTextExtractor("Data de Emissão: 15/06/2026")
            router = PdfInvoiceRouter(config.pdf_router, config.units, extractor)

            canonical = router.destination_for(
                config.units[0], date(2026, 7, 15), "futura.pdf"
            )
            self.assertEqual(canonical.parents[1].name, "07 - JULHO")

            result = router.route_all()

            destination = (
                existing_month
                / "02.01. SERVICOS CONTRATADOS"
                / "nota.pdf"
            )
            self.assertEqual(result.copied, 1)
            self.assertEqual(destination.read_bytes(), b"pdf-workcenter")

    def test_ignores_pdf_when_no_cnpj_matches_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "DESCONHECIDA" / "nota.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"pdf-original")
            config = write_config(root, pdf_enabled=True)
            extractor = FakePdfTextExtractor("CNPJ 99.999.999/9999-99")

            with self.assertLogs("taxlink_nfse.pdf_router", level="INFO") as logs:
                result = PdfInvoiceRouter(
                    config.pdf_router, config.units, extractor
                ).route_all()

            self.assertEqual(result.ignored, 1)
            self.assertEqual(result.failed, 0)
            self.assertFalse((root / "archive").exists())
            self.assertIn(
                "status=IGNORADO motivo=unidade_nao_configurada",
                "\n".join(logs.output),
            )

    def test_logs_pdf_read_failure_and_continues(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "PASTA U1" / "corrompido.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"not-a-pdf")
            config = write_config(root, pdf_enabled=True)
            extractor = FakePdfTextExtractor(error=PdfReadError("arquivo corrompido"))

            with self.assertLogs("taxlink_nfse.pdf_router", level="ERROR") as logs:
                result = PdfInvoiceRouter(
                    config.pdf_router, config.units, extractor
                ).route_all()

            self.assertEqual(result.failed, 1)
            operation_log = "\n".join(logs.output)
            self.assertIn("arquivo corrompido", operation_log)
            self.assertIn("status=ERRO", operation_log)
            self.assertIn("etapa=leitura_pdf", operation_log)

    def test_refuses_to_overwrite_different_destination(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "PASTA U1" / "nota.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"novo-conteudo")
            config = write_config(root, pdf_enabled=True)
            extractor = FakePdfTextExtractor("Data de Emissão: 15/01/2026")
            router = PdfInvoiceRouter(config.pdf_router, config.units, extractor)
            destination = router.destination_for(
                config.units[0], extract_emission_date(extractor.text), source_file.name
            )
            destination.parent.mkdir(parents=True)
            destination.write_bytes(b"conteudo-oficial-existente")

            result = router.route_all()

            self.assertEqual(result.failed, 1)
            self.assertEqual(destination.read_bytes(), b"conteudo-oficial-existente")

    def test_blocks_copy_when_final_directory_has_any_other_name(self) -> None:
        """Nenhuma regressão pode contornar a pasta contábil fixa do destino."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "PASTA U1" / "nota.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"pdf-original")
            config = write_config(root, pdf_enabled=True)
            extractor = FakePdfTextExtractor("Data de Emissão: 15/08/2026")
            router = WrongTargetPdfRouter(config.pdf_router, config.units, extractor)

            with self.assertLogs("taxlink_nfse.pdf_router", level="ERROR") as logs:
                result = router.route_all()

            wrong_destination = (
                config.pdf_router.destination_root / "PASTA INCORRETA" / "nota.pdf"
            )
            self.assertEqual(result.failed, 1)
            self.assertFalse(wrong_destination.exists())
            self.assertIn("pasta final deve ser exatamente", "\n".join(logs.output))

    def test_extracts_fields_from_common_pdf_text(self) -> None:
        text = (
            "Razão Social: Empresa Ágil Ltda\n"
            "CNPJ do Destinatário: 05.029.600 0003-68\n"
            "Data de Emissão: 31-12-2025"
        )

        self.assertEqual(extract_cnpjs(text), ("05029600000368",))
        self.assertEqual(extract_company_name(text), "Empresa Ágil Ltda")
        self.assertEqual(extract_emission_date(text).isoformat(), "2025-12-31")

    def test_extracts_emission_date_separated_by_dots(self) -> None:
        self.assertEqual(
            extract_emission_date("Data de Emissão: 15.01.2026").isoformat(),
            "2026-01-15",
        )

    def test_reads_text_from_a_real_pdf(self) -> None:
        """A integração com pypdf deve entregar o texto usado pelas regras fiscais."""
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "nota.pdf"
            _write_minimal_text_pdf(
                path,
                ("Razao Social: Empresa Teste", "Data de Emissao: 15/01/2026"),
            )

            text = PdfTextExtractor().read_text(path)

            self.assertIn("Empresa Teste", text)
            self.assertEqual(extract_emission_date(text).isoformat(), "2026-01-15")


def _write_minimal_text_pdf(path: Path, lines: tuple[str, ...]) -> None:
    """Gera uma fixture PDF pequena sem adicionar um gerador à aplicação."""
    commands = ["BT /F1 12 Tf 50 750 Td"]
    for index, line in enumerate(lines):
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"{'0 -18 Td ' if index else ''}({escaped}) Tj")
    commands.append("ET")
    stream = "\n".join(commands).encode("ascii")
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n"
        + stream
        + b"\nendstream",
    )
    content = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(content))
        content.extend(f"{number} 0 obj\n".encode("ascii"))
        content.extend(body)
        content.extend(b"\nendobj\n")
    xref_offset = len(content)
    content.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    content.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        content.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    content.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    path.write_bytes(content)


if __name__ == "__main__":
    unittest.main()
