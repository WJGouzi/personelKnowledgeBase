import pytest
from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches
from pypdf import PdfWriter

from kb.parsing import parse


def test_docx_paragraph_and_table_locations(tmp_path):
    path = tmp_path / "manual.docx"
    document = Document()
    document.add_paragraph("设备滤网维护要求")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "维护动作"
    table.cell(0, 1).text = "定期检查"
    document.save(path)
    blocks = parse(path)
    assert any(location == "段落 1" and "滤网" in text for location, text in blocks)
    assert any(location == "表格 1" and "定期检查" in text for location, text in blocks)


def test_xlsx_formula_not_fabricated_as_calculated_number(tmp_path):
    path = tmp_path / "budget.xlsx"
    workbook = Workbook()
    workbook.active.title = "预算"
    workbook.active.append(["金额", "合计"])
    workbook.active.append([20, "=SUM(A2:A2)"])
    workbook.save(path)
    blocks = parse(path)
    assert any("预算 第 2 行" == location for location, _ in blocks)
    assert any("[公式，未计算] =SUM(A2:A2)" in text for _, text in blocks)


def test_csv_preserves_row_location(tmp_path):
    path = tmp_path / "items.csv"
    path.write_text("设备,周期\n滤网,按情况更换\n", encoding="utf-8")
    assert ("CSV 第 2 行", "滤网 | 按情况更换") in parse(path)


def test_pptx_slide_location(tmp_path):
    path = tmp_path / "slides.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    textbox = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(2))
    textbox.text = "滤网维护：检查与更换应区分"
    presentation.save(path)
    assert parse(path)[0][0] == "幻灯片 1"
    assert "检查与更换" in parse(path)[0][1]


def test_pdf_without_text_requires_ocr(tmp_path):
    path = tmp_path / "scanned.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    writer.write(path)
    with pytest.raises(ValueError, match="需要 OCR"):
        parse(path)


def test_html_extracts_text(tmp_path):
    path = tmp_path / "page.html"
    path.write_text(
        "<html><body><article><h1>滤网维护</h1><p>定期检查，按情况更换。</p></article></body></html>",
        encoding="utf-8",
    )
    assert "滤网维护" in parse(path)[0][1]


def test_gb18030_text(tmp_path):
    path = tmp_path / "legacy.txt"
    path.write_bytes("维护要求：检查滤网".encode("gb18030"))
    assert "检查滤网" in parse(path)[0][1]


def test_unsupported_format_is_not_fake_success(tmp_path):
    path = tmp_path / "video.mp4"
    path.write_bytes(b"unsupported test")
    with pytest.raises(ValueError, match="暂不支持"):
        parse(path)
