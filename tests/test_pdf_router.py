"""Testes do roteamento seguro de PDFs por unidade e competência."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import patch

from taxlink_nfse.pdf_router import (
    PdfInvoiceRouter,
    PdfReadError,
    PdfRoutingError,
    PdfTextExtractor,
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
    """Simula uma regressão futura que tente mover para outra pasta final."""

    def destination_for(self, unit, issued_on, filename):
        return unit.pdf_destination_path.parent / "PASTA INCORRETA" / filename


class PdfRouterTests(unittest.TestCase):
    """Garante identificação exclusiva pela pasta e movimentação segura."""

    def test_ignores_unit_disabled_only_for_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "05029600000368" / "nota.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"nao-deve-ser-lido")
            config = write_config(
                root,
                pdf_enabled=True,
                tax_id="05029600000368",
            )
            extractor = FakePdfTextExtractor(error=PdfReadError("leitura indevida"))
            router = PdfInvoiceRouter(
                config.pdf_router,
                (replace(config.units[0], xml_enabled=True, pdf_enabled=False),),
                extractor,
            )

            self.assertEqual(router.units, ())
            with self.assertLogs("taxlink_nfse.pdf_router", level="INFO") as logs:
                result = router.route_all()

            self.assertEqual(result.ignored, 1)
            self.assertEqual(result.failed, 0)
            self.assertEqual(extractor.paths, [])
            self.assertTrue(source_file.is_file())
            self.assertFalse((root / "archive").exists())
            operation_log = "\n".join(logs.output)
            self.assertIn(
                f"[05029600000368] PDF ignorado: {source_file}", operation_log
            )
            self.assertIn("motivo=roteamento de PDF desabilitado", operation_log)

    def test_routes_by_first_directory_without_cnpj_in_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "05029600000368" / "nota.pdf"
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
            self.assertEqual(first.moved, 1)
            self.assertEqual(second.moved, 0)
            self.assertEqual(second.scanned, 0)
            self.assertFalse(source_file.exists())
            operation_log = "\n".join(logs.output)
            self.assertIn(
                f"[05029600000368] Origem do PDF: {source_file}", operation_log
            )
            self.assertIn(
                f"[05029600000368] Destino do PDF: {destination}", operation_log
            )
            self.assertIn(
                f"[05029600000368] Pasta criada com sucesso: {destination.parent}",
                operation_log,
            )
            self.assertIn("status=SUCESSO", operation_log)
            self.assertIn("data_emissao=2026-01-15", operation_log)

    def test_ignores_pdf_at_source_root_without_reading_its_cnpj(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "nota-raiz.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"pdf-original")
            config = write_config(root, pdf_enabled=True)
            extractor = FakePdfTextExtractor(
                error=PdfReadError("o conteúdo não deveria ser lido")
            )

            with self.assertLogs("taxlink_nfse.pdf_router", level="INFO") as logs:
                result = PdfInvoiceRouter(
                    config.pdf_router, config.units, extractor
                ).route_all()

            self.assertEqual(result.ignored, 1)
            self.assertEqual(result.failed, 0)
            self.assertEqual(extractor.paths, [])
            self.assertTrue(source_file.is_file())
            self.assertFalse((root / "archive").exists())
            self.assertIn("[ausente] PDF ignorado", "\n".join(logs.output))

    def test_matches_masked_and_unmasked_tax_id_in_source_directory(self) -> None:
        combinations = (
            ("05029600000368", "05.029.600 0003-68"),
            ("05.029.600/0003-68", "05029600000368"),
        )
        for configured_tax_id, directory_tax_id in combinations:
            with self.subTest(
                configured_tax_id=configured_tax_id,
                directory_tax_id=directory_tax_id,
            ):
                with tempfile.TemporaryDirectory() as temp_dir:
                    root = Path(temp_dir)
                    source_file = root / "pdf" / directory_tax_id / "nota.pdf"
                    source_file.parent.mkdir(parents=True)
                    source_file.write_bytes(b"pdf-original")
                    config = write_config(
                        root,
                        pdf_enabled=True,
                        tax_id=configured_tax_id,
                    )
                    extractor = FakePdfTextExtractor(
                        "Data de Emissão: 15/01/2026"
                    )

                    result = PdfInvoiceRouter(
                        config.pdf_router,
                        config.units,
                        extractor,
                    ).route_all()

                    self.assertEqual(result.moved, 1)
                    self.assertEqual(result.failed, 0)
                    self.assertFalse(source_file.exists())

    def test_reuses_directories_that_contain_year_and_month_numbers(self) -> None:
        """O modelo aceita textos livres ao redor do ano e do mês esperados."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "05029600000368" / "nota.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"pdf-workcenter")
            config = write_config(
                root,
                pdf_enabled=True,
                pdf_destination_path=(
                    "archive/WorkCenter/YYYY/Fis-Contábil/Empresas/"
                    "AGIR 03 - Unidade Teste/MM/02.01. SERVICOS CONTRATADOS"
                ),
            )
            company_directory = (
                root
                / "archive"
                / "WorkCenter"
                / "Exercício fiscal 2026"
                / "Fis-Contábil"
                / "Empresas"
                / "AGIR 03 - Unidade Teste"
            )
            existing_month = company_directory / "JUNHO - mês 06"
            existing_month.mkdir(parents=True)
            extractor = FakePdfTextExtractor("Data de Emissão: 15/06/2026")
            router = PdfInvoiceRouter(config.pdf_router, config.units, extractor)

            canonical = router.destination_for(
                config.units[0], date(2026, 7, 15), "futura.pdf"
            )
            self.assertEqual(canonical.parents[1].name, "07")

            result = router.route_all()

            destination = (
                existing_month
                / "02.01. SERVICOS CONTRATADOS"
                / "nota.pdf"
            )
            self.assertEqual(result.moved, 1)
            self.assertEqual(destination.read_bytes(), b"pdf-workcenter")
            self.assertFalse(source_file.exists())

    def test_removes_source_when_identical_file_already_exists_at_destination(self) -> None:
        """Uma tentativa posterior conclui uma movimentação interrompida."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "05029600000368" / "nota.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"mesmo-conteudo")
            config = write_config(
                root,
                pdf_enabled=True,
                tax_id="05029600000368",
            )
            extractor = FakePdfTextExtractor("Data de Emissão: 15/01/2026")
            router = PdfInvoiceRouter(config.pdf_router, config.units, extractor)
            destination = router.destination_for(
                config.units[0], date(2026, 1, 15), source_file.name
            )
            destination.parent.mkdir(parents=True)
            destination.write_bytes(b"mesmo-conteudo")

            result = router.route_all()

            self.assertEqual(result.moved, 1)
            self.assertFalse(source_file.exists())
            self.assertEqual(destination.read_bytes(), b"mesmo-conteudo")

    def test_rejects_ambiguous_year_directories(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = write_config(root, pdf_enabled=True)
            year_parent = root / "archive" / "AGIR"
            (year_parent / "Ano 2026").mkdir(parents=True)
            (year_parent / "Exercício 2026").mkdir()
            router = PdfInvoiceRouter(config.pdf_router, config.units)

            with self.assertRaisesRegex(PdfRoutingError, "Mais de uma pasta.*ano"):
                router.destination_for(config.units[0], date(2026, 1, 15), "nota.pdf")

    def test_ignores_unknown_folder_without_reading_cnpj_from_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "99999999999999" / "nota.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"pdf-original")
            config = write_config(root, pdf_enabled=True)
            extractor = FakePdfTextExtractor(
                error=PdfReadError("o CNPJ do PDF não deve ser analisado")
            )

            with self.assertLogs("taxlink_nfse.pdf_router", level="INFO") as logs:
                result = PdfInvoiceRouter(
                    config.pdf_router, config.units, extractor
                ).route_all()

            self.assertEqual(result.ignored, 1)
            self.assertEqual(result.failed, 0)
            self.assertEqual(extractor.paths, [])
            self.assertTrue(source_file.is_file())
            self.assertFalse((root / "archive").exists())
            operation_log = "\n".join(logs.output)
            self.assertIn(
                f"[99999999999999] PDF ignorado: {source_file}", operation_log
            )
            self.assertIn("motivo=CNPJ da primeira pasta", operation_log)

    def test_logs_pdf_read_failure_and_continues(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "05029600000368" / "corrompido.pdf"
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
            source_file = root / "pdf" / "05029600000368" / "nota.pdf"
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
            self.assertTrue(source_file.is_file())

    def test_preserves_source_when_move_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "05029600000368" / "nota.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"pdf-original")
            config = write_config(root, pdf_enabled=True)
            extractor = FakePdfTextExtractor("Data de Emissão: 15/01/2026")
            router = PdfInvoiceRouter(config.pdf_router, config.units, extractor)

            with patch(
                "taxlink_nfse.pdf_router.shutil.move",
                side_effect=OSError("destino indisponível"),
            ):
                result = router.route_all()

            self.assertEqual(result.failed, 1)
            self.assertEqual(result.moved, 0)
            self.assertTrue(source_file.is_file())
            self.assertIn("etapa=movimentacao_destino", result.errors[0])

    def test_blocks_move_when_final_directory_has_any_other_name(self) -> None:
        """Nenhuma regressão pode contornar a pasta contábil fixa do destino."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_file = root / "pdf" / "05029600000368" / "nota.pdf"
            source_file.parent.mkdir(parents=True)
            source_file.write_bytes(b"pdf-original")
            config = write_config(root, pdf_enabled=True)
            extractor = FakePdfTextExtractor("Data de Emissão: 15/08/2026")
            router = WrongTargetPdfRouter(config.pdf_router, config.units, extractor)

            with self.assertLogs("taxlink_nfse.pdf_router", level="ERROR") as logs:
                result = router.route_all()

            wrong_destination = (
                config.units[0].pdf_destination_path.parent
                / "PASTA INCORRETA"
                / "nota.pdf"
            )
            self.assertEqual(result.failed, 1)
            self.assertFalse(wrong_destination.exists())
            self.assertTrue(source_file.is_file())
            self.assertIn("pasta final deve ser exatamente", "\n".join(logs.output))

    def test_extracts_fields_from_common_pdf_text(self) -> None:
        text = (
            "Razão Social: Empresa Ágil Ltda\n"
            "CNPJ do Destinatário: 05.029.600 0003-68\n"
            "Data de Emissão: 31-12-2025"
        )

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
