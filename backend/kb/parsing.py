import csv
import http.client
import ipaddress
import socket
from pathlib import Path
from urllib.parse import urljoin, urlparse

import trafilatura
from bs4 import BeautifulSoup
from docx import Document
from openpyxl import load_workbook
from pptx import Presentation
from pypdf import PdfReader

SUPPORTED = {".txt", ".md", ".pdf", ".docx", ".xlsx", ".csv", ".pptx", ".html", ".htm"}


def parse(path):
    path = Path(path)
    suffix = path.suffix.lower()
    blocks = []
    if suffix in {".txt", ".md", ".csv", ".html", ".htm"}:
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("gb18030")
        if suffix in {".html", ".htm"}:
            text = trafilatura.extract(text, include_tables=True) or BeautifulSoup(
                text, "html.parser"
            ).get_text("\n", strip=True)
        if suffix == ".csv":
            for number, row in enumerate(csv.reader(text.splitlines()), 1):
                blocks.append((f"CSV 第 {number} 行", " | ".join(row)))
        else:
            blocks = [("正文", text)]
    elif suffix == ".pdf":
        reader = PdfReader(path)
        for number, page in enumerate(reader.pages, 1):
            text = page.extract_text() or ""
            if not text.strip():
                raise ValueError(f"PDF 第 {number} 页无可提取文本，需要 OCR；未发布不完整索引")
            blocks.append((f"第 {number} 页", text))
    elif suffix == ".docx":
        document = Document(path)
        for number, paragraph in enumerate(document.paragraphs, 1):
            if paragraph.text.strip():
                blocks.append((f"段落 {number}", paragraph.text))
        for number, table in enumerate(document.tables, 1):
            blocks.append(
                (
                    f"表格 {number}",
                    "\n".join(" | ".join(cell.text for cell in row.cells) for row in table.rows),
                )
            )
    elif suffix == ".xlsx":
        workbook = load_workbook(path, read_only=True, data_only=False)
        try:
            for sheet in workbook:
                for number, row in enumerate(sheet.iter_rows(values_only=True), 1):
                    if number > 100000:
                        raise ValueError("工作表超过当前行数限制，需要分批接入")
                    text = " | ".join(
                        ""
                        if value is None
                        else f"[公式，未计算] {value}"
                        if isinstance(value, str) and value.startswith("=")
                        else str(value)
                        for value in row
                    )
                    if text.replace("|", "").strip():
                        blocks.append((f"{sheet.title} 第 {number} 行", text))
        finally:
            workbook.close()
    elif suffix == ".pptx":
        for number, slide in enumerate(Presentation(path).slides, 1):
            text = "\n".join(shape.text for shape in slide.shapes if shape.has_text_frame)
            blocks.append((f"幻灯片 {number}", text))
    else:
        raise ValueError(f"暂不支持 {suffix or '无扩展名'}；文件已保留，但不会伪造解析结果")
    result = []
    for location, text in blocks:
        text = text.strip()
        if not text:
            continue
        for offset in range(0, len(text), 1100):
            result.append((location, text[offset : offset + 1200]))
    if not result:
        raise ValueError("未提取到可检索内容")
    if len(result) > 50000:
        raise ValueError("文件分块超过当前限制，需要分批接入")
    return result


def public_address(hostname, port):
    addresses = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    if not addresses:
        raise ValueError("链接域名无法解析")
    for entry in addresses:
        address = ipaddress.ip_address(entry[4][0])
        if not address.is_global:
            raise ValueError("网页采集不允许访问本机、内网或保留地址")
    return addresses[0][4][0]


def fetch_webpage(url, limit=10 * 1024 * 1024):
    for _ in range(5):
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
            raise ValueError("只允许无内嵌凭据的公开 HTTP/HTTPS 链接")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if port not in {80, 443}:
            raise ValueError("网页采集只允许标准 HTTP/HTTPS 端口")
        address = public_address(parsed.hostname, port)
        connection_type = (
            http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        )
        connection = connection_type(parsed.hostname, port=port, timeout=20)
        # Connect to the validated IP; TLS still verifies the original hostname.
        connection._create_connection = lambda _address, timeout, source_address=None, ip=address: (
            socket.create_connection((ip, port), timeout, source_address)
        )
        try:
            target = parsed.path or "/"
            if parsed.query:
                target += "?" + parsed.query
            connection.request("GET", target, headers={"User-Agent": "PersonalKnowledgeBase/0.1"})
            response = connection.getresponse()
            if response.status in {301, 302, 303, 307, 308}:
                location = response.getheader("Location")
                if not location:
                    raise ValueError("网页重定向缺少地址")
                url = urljoin(url, location)
                continue
            if response.status != 200:
                raise ValueError(f"网页返回 HTTP {response.status}，可能需要授权")
            mime = response.getheader("Content-Type", "").split(";")[0]
            if mime not in {"text/html", "application/xhtml+xml", "text/plain"}:
                raise ValueError("链接不是网页；请下载附件后上传，本版本不自动下载任意附件")
            content = response.read(limit + 1)
            if len(content) > limit:
                raise ValueError("网页超过采集大小限制")
            charset = response.headers.get_content_charset() or "utf-8"
            text = content.decode(charset, errors="replace")
            if mime == "text/plain":
                return text.encode(), "page.txt", url
            return text.encode(), "page.html", url
        finally:
            connection.close()
    raise ValueError("网页重定向次数过多")
