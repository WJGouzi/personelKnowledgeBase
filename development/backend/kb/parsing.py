import csv
import http.client
import ipaddress
import json
import re
import shutil
import socket
import ssl
import subprocess
import sys
from functools import cache
from pathlib import Path
from urllib.parse import urljoin, urlparse

import certifi
import httpx
import trafilatura
from bs4 import BeautifulSoup
from docx import Document
from docx.table import Table
from openpyxl import load_workbook
from pptx import Presentation
from pypdf import PdfReader

IMAGE_FORMATS = {".png", ".jpg", ".jpeg"}
SUPPORTED = {".txt", ".md", ".pdf", ".docx", ".xlsx", ".csv", ".pptx", ".html", ".htm"} | IMAGE_FORMATS
FAKE_DNS_RANGE = ipaddress.ip_network("198.18.0.0/15")


class WebpageUnavailable(ValueError):
    pass


def webpage_text(text):
    return trafilatura.extract(text, include_tables=True) or BeautifulSoup(
        text, "html.parser"
    ).get_text("\n", strip=True)


def recognize_pdf_pages(path, pages):
    swift = shutil.which("swift") if sys.platform == "darwin" else None
    if not swift:
        return {}, "本机 OCR 不可用，请使用 macOS Vision 和 Swift，或先给 PDF 添加文字层"
    try:
        result = subprocess.run(
            [swift, str(Path(__file__).with_name("pdf_ocr.swift")), str(path.resolve()), *map(str, pages)],
            capture_output=True, timeout=120, check=True,
        )
        rows = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}, "本机 OCR 未完成，可重试或给 PDF 添加文字层"
    return {row["page"]: row["text"] for row in rows if not row["error"]}, ""


def recognize_image(path):
    swift = shutil.which("swift") if sys.platform == "darwin" else None
    if not swift:
        raise ValueError("图片 OCR 需要本机 macOS Vision 与 Swift")
    try:
        output = subprocess.run(
            [swift, str(Path(__file__).with_name("pdf_ocr.swift")), str(path.resolve()), "--image"],
            capture_output=True, timeout=45, check=True,
        )
        return json.loads(output.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise ValueError("图片 OCR 未完成，请检查原图后重试") from error


def read_local_text(path):
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("gb18030")


def parse(path, diagnostics=None):
    path = Path(path)
    suffix = path.suffix.lower()
    blocks = []
    if suffix in IMAGE_FORMATS:
        text = recognize_image(path)
        if not text.replace("\x00", " ").strip():
            raise ValueError("图片没有识别到可用文字，请检查清晰度")
        if diagnostics is not None:
            diagnostics["image_ocr"] = True
        blocks.append(("图片 OCR", text))
    elif suffix in {".txt", ".md", ".csv", ".html", ".htm"}:
        text = read_local_text(path)
        if suffix in {".html", ".htm"}:
            text = webpage_text(text)
        if suffix == ".csv":
            for number, row in enumerate(csv.reader(text.splitlines()), 1):
                blocks.append((f"CSV 第 {number} 行", " | ".join(row)))
        else:
            heading = "正文"
            lines = []
            fenced = False
            for line in text.splitlines(keepends=True):
                if line.lstrip().startswith(("```", "~~~")):
                    fenced = not fenced
                if not fenced and re.match(
                    r"^(?:#{1,6}\s+|第[一二三四五六七八九十百\d]+[章节篇]\s*).+", line
                ):
                    if lines:
                        blocks.append((heading, "".join(lines)))
                    heading, lines = line.strip()[:220] + " | 正文", []
                lines.append(line)
            if lines:
                blocks.append((heading, "".join(lines)))
    elif suffix == ".pdf":
        reader = PdfReader(path)
        outlines = {}

        def collect(items):
            for item in items:
                if isinstance(item, list):
                    collect(item)
                else:
                    try:
                        page_number = reader.get_destination_page_number(item)
                        if page_number is not None:
                            outlines[page_number + 1] = str(item.title)[:210]
                    except (AttributeError, KeyError, ValueError):
                        continue

        collect(getattr(reader, "outline", []))
        heading = None
        states = []
        missing = []
        for number, page in enumerate(reader.pages, 1):
            heading = outlines.get(number, heading)
            text = page.extract_text() or ""
            location = f"第 {number} 页"
            blocks.append((f"{heading} | {location}" if heading else location, text))
            if text.replace("\x00", " ").strip():
                states.append({"page": number, "status": "native"})
            elif hasattr(page, "get_contents") and page.get_contents() is None:
                states.append({"page": number, "status": "blank"})
            else:
                missing.append(number)
        notice = ""
        if missing:
            recognized, notice = recognize_pdf_pages(path, missing)
            for number in missing:
                text = recognized.get(number, "")
                status = "ocr" if text.replace("\x00", " ").strip() else (
                    "unreadable" if notice or number not in recognized else "no_text"
                )
                states.append({"page": number, "status": status})
                if status == "ocr":
                    blocks[number - 1] = (blocks[number - 1][0], text)
        if diagnostics is not None:
            diagnostics["pdf_pages"] = sorted(states, key=lambda row: row["page"])
            if notice:
                diagnostics["ocr_notice"] = notice
        if not any(row["status"] in {"native", "ocr"} for row in states):
            page = int(states[0]["page"]) if states else 1
            raise ValueError(f"PDF 第 {page} 页等无可提取文本，需要 OCR 或可搜索的原件。{notice}")
    elif suffix == ".docx":
        document = Document(path)
        paragraph_number = table_number = 0
        heading = None
        for item in document.iter_inner_content():
            if isinstance(item, Table):
                table_number += 1
                location = f"表格 {table_number}"
                text = "\n".join(" | ".join(cell.text for cell in row.cells) for row in item.rows)
            else:
                paragraph_number += 1
                location, text = f"段落 {paragraph_number}", item.text
                if item.style and item.style.name.startswith("Heading"):
                    heading = text[:210]
            if text.strip():
                blocks.append((f"{heading} | {location}" if heading else location, text))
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
    if diagnostics is not None:
        diagnostics["nul_characters"] = sum(text.count("\x00") for _, text in blocks)
    for location, text in blocks:
        # PostgreSQL rejects NUL; retain word boundaries without modifying the source file.
        text = text.replace("\x00", " ").strip()
        if not text:
            continue
        for offset in range(0, len(text), 1100):
            result.append((location, text[offset : offset + 1200]))
    if not result:
        raise ValueError("未提取到可检索内容")
    if len(result) > 50000:
        raise ValueError("文件分块超过当前限制，需要分批接入")
    return result


def public_dns_addresses(hostname):
    name = hostname.rstrip(".").encode("idna").decode("ascii").lower()
    if (not re.fullmatch(r"(?:[a-z0-9-]{1,63}\.)+[a-z][a-z0-9-]{1,62}", name)
        or name.endswith((".local", ".internal", ".lan", ".test", ".example", ".invalid", ".localhost", ".home.arpa"))):
        return []
    try:
        with httpx.Client(timeout=7, follow_redirects=False) as resolver:
            for record_type in (1, 28):
                response = resolver.get("https://1.1.1.1/dns-query", params={"name": name, "type": record_type},
                                        headers={"Accept": "application/dns-json"})
                response.raise_for_status()
                result = response.json()
                if result.get("Status") != 0 or result.get("TC"):
                    return []
                addresses = [ipaddress.ip_address(record["data"]) for record in result.get("Answer", [])
                             if record.get("type") == record_type]
                if addresses:
                    return addresses
    except (httpx.HTTPError, ValueError, KeyError):
        return []
    return []


@cache
def webpage_tls_context():
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    return context


def public_address(hostname, port):
    addresses = [ipaddress.ip_address(entry[4][0])
                 for entry in socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)]
    if not addresses:
        raise ValueError("链接域名无法解析")
    if all(address in FAKE_DNS_RANGE for address in addresses):
        addresses = public_dns_addresses(hostname)
        if not addresses:
            raise ValueError("本机 DNS 返回代理合成地址，公开 DNS 未能确认可访问地址")
    if any(not address.is_global for address in addresses):
        raise ValueError("网页采集不允许访问本机、内网或保留地址")
    return str(addresses[0])


def fetch_webpage(url, limit=10 * 1024 * 1024):
    for _ in range(5):
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
            raise ValueError("只允许无内嵌凭据的公开 HTTP/HTTPS 链接")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if port not in {80, 443}:
            raise ValueError("网页采集只允许标准 HTTP/HTTPS 端口")
        address = public_address(parsed.hostname, port)
        connection = (http.client.HTTPSConnection(parsed.hostname, port=port, timeout=20, context=webpage_tls_context())
                      if parsed.scheme == "https" else http.client.HTTPConnection(parsed.hostname, port=port, timeout=20))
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
            if response.status in {404, 410}:
                raise WebpageUnavailable(f"网页返回 HTTP {response.status}")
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
