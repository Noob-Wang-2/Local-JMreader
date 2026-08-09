from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from backend.services.titles_xlsx import build_titles_workbook, read_titles_workbook


class TitlesWorkbookTests(unittest.TestCase):
    def test_import_accepts_absolute_worksheet_relationship_path(self) -> None:
        raw = build_titles_workbook([{
            "id": "comic:789",
            "external_id": "789",
            "root_relpath": "789 原始目录",
            "source_title": "原始标题",
            "display_title": "",
        }])
        with zipfile.ZipFile(io.BytesIO(raw), "r") as source:
            files = {name: source.read(name) for name in source.namelist()}
        rels_path = "xl/_rels/workbook.xml.rels"
        files[rels_path] = files[rels_path].replace(
            b'Target="worksheets/sheet1.xml"',
            b'Target="/xl/worksheets/sheet1.xml"',
        )
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
            for name, content in files.items():
                target.writestr(name, content)
        records = read_titles_workbook(output.getvalue())
        self.assertEqual(records[0]["item_id"], "comic:789")

    def test_export_roundtrip_keeps_reference_columns_and_formula_safe_text(self) -> None:
        raw = build_titles_workbook([{
            "id": "comic:123",
            "external_id": "123",
            "root_relpath": "123 - 原始目录",
            "source_title": "- 原始标题",
            "display_title": "中文显示名",
        }])
        records = read_titles_workbook(raw)
        self.assertEqual(records[0]["item_id"], "comic:123")
        self.assertEqual(records[0]["原始标题"], "'- 原始标题")
        self.assertEqual(records[0]["当前显示名"], "中文显示名")
        self.assertEqual(records[0]["新显示名"], "")

    def test_import_reads_editable_title_and_preserves_row_number(self) -> None:
        raw = build_titles_workbook([{
            "id": "comic:456",
            "external_id": "456",
            "root_relpath": "456 原始目录",
            "source_title": "原始标题",
            "display_title": "",
        }])
        with zipfile.ZipFile(io.BytesIO(raw), "r") as source:
            files = {name: source.read(name) for name in source.namelist()}
        sheet_path = "xl/worksheets/sheet1.xml"
        sheet = ET.fromstring(files[sheet_path])
        namespace = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        sheet_data = sheet.find("main:sheetData", namespace)
        assert sheet_data is not None
        row = ET.SubElement(sheet_data, "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}row", {"r": "3"})
        for column, value in enumerate(["comic:456", "JM456", "456 原始目录", "原始标题", "原始标题", "翻译后的名称", "人工翻译"], start=1):
            reference = chr(64 + column) + "3"
            cell = ET.SubElement(row, "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}c", {"r": reference, "t": "inlineStr"})
            inline = ET.SubElement(cell, "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}is")
            text = ET.SubElement(inline, "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t")
            text.text = value
        files[sheet_path] = ET.tostring(sheet, encoding="utf-8", xml_declaration=True)
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
            for name, content in files.items():
                target.writestr(name, content)
        records = read_titles_workbook(output.getvalue())
        edited = [record for record in records if record["row_number"] == 3][0]
        self.assertEqual(edited["item_id"], "comic:456")
        self.assertEqual(edited["新显示名"], "翻译后的名称")
        self.assertEqual(edited["处理备注"], "人工翻译")
