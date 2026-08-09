from __future__ import annotations

import io
import posixpath
import re
import zipfile
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any, Iterable
from xml.etree import ElementTree as ET


TITLE_HEADERS = ["item_id", "JM编号", "原始文件夹名", "原始标题", "当前显示名", "新显示名", "处理备注"]
MAX_IMPORT_BYTES = 12 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 48 * 1024 * 1024
MAX_DISPLAY_TITLE_LENGTH = 200
XML_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


class TitlesWorkbookError(ValueError):
    pass


def _cell_text(value: Any) -> str:
    text = "" if value is None else str(value)
    # Leading formula characters are escaped so exported metadata stays text.
    if text.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _column_name(index: int) -> str:
    result = ""
    value = index
    while value:
        value, remainder = divmod(value - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _xml_cell(reference: str, value: Any, style: int = 0) -> str:
    text = _cell_text(value)
    return (
        f'<c r="{reference}" t="inlineStr" s="{style}"><is><t xml:space="preserve">'
        f"{escape(text)}"
        "</t></is></c>"
    )


def _sheet_xml(rows: Iterable[Iterable[Any]], widths: list[int] | None = None, header_rows: set[int] | None = None) -> str:
    rows_xml: list[str] = []
    header_rows = header_rows or set()
    for row_index, row in enumerate(rows, start=1):
        cells = [
            _xml_cell(f"{_column_name(column_index)}{row_index}", value, 1 if row_index in header_rows else 0)
            for column_index, value in enumerate(row, start=1)
        ]
        rows_xml.append(f'<row r="{row_index}">' + "".join(cells) + "</row>")
    cols_xml = ""
    if widths:
        cols_xml = "<cols>" + "".join(
            f'<col min="{index}" max="{index}" width="{width}" customWidth="1"/>'
            for index, width in enumerate(widths, start=1)
        ) + "</cols>"
    return (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{XML_NS}" xmlns:r="{REL_NS}">{cols_xml}<sheetData>'
        + "".join(rows_xml)
        + "</sheetData></worksheet>"
    )


def build_titles_workbook(items: Iterable[dict[str, Any]], created_at: str | None = None) -> bytes:
    created_at = created_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    data_rows = [TITLE_HEADERS]
    for item in items:
        source_title = item.get("source_title") or item.get("title") or ""
        display_title = item.get("display_title") or ""
        data_rows.append([
            item.get("id", ""),
            f"JM{item['external_id']}" if item.get("external_id") else "",
            item.get("root_relpath", ""),
            source_title,
            display_title or source_title,
            "",
            "",
        ])
    instructions = [
        ["JMComic 显示名称导入说明"],
        [f"导出时间：{created_at}"],
        ["只填写“新显示名”和“处理备注”两列；其他列用于核对，不要修改。"],
        ["导入通过 item_id 匹配，不依赖行号、JM 编号、标题或文件夹名。"],
        ["可以自由排序，但不能让同一个 item_id 出现多次；不确定的标题可以留空。"],
        ["导入不会重命名文件夹、章节目录或图片，也不会清除已有显示名。"],
        ["以 =、+、-、@ 开头的文本会按纯文本导出，避免被表格软件当作公式。"],
    ]
    content_types = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>'''
    root_rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>'''
    workbook = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="{XML_NS}" xmlns:r="{REL_NS}"><sheets>
<sheet name="名称数据" sheetId="1" r:id="rId1"/><sheet name="说明" sheetId="2" r:id="rId2"/>
</sheets></workbook>'''
    workbook_rels = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="{PACKAGE_REL_NS}">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>
<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>'''
    styles = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="{XML_NS}">
<numFmts count="0"/><fonts count="2"><font><sz val="11"/><name val="Arial"/></font><font><b/><sz val="11"/><name val="Arial"/></font></fonts>
<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FFF1D9D2"/><bgColor indexed="64"/></patternFill></fill></fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf><xf numFmtId="0" fontId="1" fillId="2" borderId="0" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf></cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>'''
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/styles.xml", styles)
        archive.writestr("xl/worksheets/sheet1.xml", _sheet_xml(data_rows, [22, 14, 42, 42, 42, 42, 44], {1}))
        archive.writestr("xl/worksheets/sheet2.xml", _sheet_xml(instructions, [110], {1}))
    return output.getvalue()


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _column_index(reference: str) -> int:
    letters = re.match(r"[A-Z]+", reference.upper())
    if not letters:
        raise TitlesWorkbookError("Excel 单元格地址无效")
    value = 0
    for char in letters.group(0):
        value = value * 26 + ord(char) - 64
    return value - 1


def _text_from_element(element: ET.Element) -> str:
    return "".join(element.itertext())


def _read_shared_strings(archive: zipfile.ZipFile) -> list[str]:
    try:
        root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
    except KeyError:
        return []
    return [_text_from_element(element) for element in root if _local_name(element.tag) == "si"]


def _first_sheet_path(archive: zipfile.ZipFile) -> str:
    try:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    except (KeyError, ET.ParseError) as error:
        raise TitlesWorkbookError("Excel 文件缺少有效的工作簿结构") from error
    relation_targets = {
        element.attrib.get("Id"): element.attrib.get("Target", "")
        for element in relationships
        if _local_name(element.tag) == "Relationship"
    }
    sheet = next((element for element in workbook.iter() if _local_name(element.tag) == "sheet"), None)
    relation_id = sheet.attrib.get(f"{{{REL_NS}}}id") if sheet is not None else None
    target = relation_targets.get(relation_id or "")
    if not target:
        raise TitlesWorkbookError("Excel 文件没有可读取的名称数据工作表")
    # OOXML relationships may use either a path relative to xl/workbook.xml
    # ("worksheets/sheet1.xml") or an absolute package path
    # ("/xl/worksheets/sheet1.xml"). Both forms are valid.
    if target.startswith("/"):
        return posixpath.normpath(target).lstrip("/")
    return posixpath.normpath(posixpath.join("xl", target))


def read_titles_workbook(raw: bytes) -> list[dict[str, Any]]:
    if len(raw) > MAX_IMPORT_BYTES:
        raise TitlesWorkbookError(f"Excel 文件不能超过 {MAX_IMPORT_BYTES // 1024 // 1024} MB")
    if not raw.startswith(b"PK"):
        raise TitlesWorkbookError("请上传 .xlsx 文件")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as error:
        raise TitlesWorkbookError("Excel 文件已损坏或不是有效的 .xlsx") from error
    with archive:
        if sum(info.file_size for info in archive.infolist()) > MAX_UNCOMPRESSED_BYTES:
            raise TitlesWorkbookError("Excel 文件解压后过大")
        shared_strings = _read_shared_strings(archive)
        sheet_path = _first_sheet_path(archive)
        try:
            root = ET.fromstring(archive.read(sheet_path))
        except (KeyError, ET.ParseError) as error:
            raise TitlesWorkbookError("Excel 名称数据工作表无效") from error

        rows: list[tuple[int, dict[int, str], set[int]]] = []
        for row_element in root.iter():
            if _local_name(row_element.tag) != "row":
                continue
            row_number = int(row_element.attrib.get("r", len(rows) + 1))
            values: dict[int, str] = {}
            formulas: set[int] = set()
            for cell in row_element:
                if _local_name(cell.tag) != "c":
                    continue
                reference = cell.attrib.get("r", "")
                index = _column_index(reference)
                formula = next((child for child in cell if _local_name(child.tag) == "f"), None)
                if formula is not None:
                    formulas.add(index)
                cell_type = cell.attrib.get("t")
                value_element = next((child for child in cell if _local_name(child.tag) in {"v", "is"}), None)
                if value_element is None:
                    values[index] = ""
                elif cell_type == "inlineStr" or _local_name(value_element.tag) == "is":
                    values[index] = _text_from_element(value_element)
                else:
                    raw_value = _text_from_element(value_element)
                    if cell_type == "s":
                        try:
                            values[index] = shared_strings[int(raw_value)]
                        except (ValueError, IndexError) as error:
                            raise TitlesWorkbookError("Excel 共享字符串索引无效") from error
                    else:
                        values[index] = raw_value
            if values or formulas:
                rows.append((row_number, values, formulas))

    if not rows:
        raise TitlesWorkbookError("Excel 名称数据为空")
    header_row_index, header_values, header_formulas = rows[0]
    if header_formulas:
        raise TitlesWorkbookError("Excel 表头不能使用公式")
    headers = [header_values.get(index, "").strip() for index in range(max(header_values.keys(), default=-1) + 1)]
    missing = [header for header in TITLE_HEADERS if header not in headers]
    if missing:
        raise TitlesWorkbookError(f"Excel 缺少必要列：{'、'.join(missing)}")
    header_positions = {header: index for index, header in enumerate(headers)}
    records: list[dict[str, Any]] = []
    for row_number, values, formulas in rows[1:]:
        if not any(value.strip() for value in values.values()):
            continue
        record = {header: values.get(position, "").strip() for header, position in header_positions.items()}
        record["row_number"] = row_number
        record["formula_columns"] = [headers[index] if index < len(headers) else f"第 {index + 1} 列" for index in sorted(formulas)]
        records.append(record)
    return records
