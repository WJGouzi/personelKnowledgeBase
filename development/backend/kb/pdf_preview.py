import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from threading import BoundedSemaphore

from fastapi import HTTPException
from pydantic import BaseModel, Field

from kb.models import Chunk, Version


class PdfCitationRequest(BaseModel):
    quote: str = Field(default="", max_length=1200)


def install_pdf_preview(app, factory, storage):
    slots = BoundedSemaphore(2)

    @app.post("/api/versions/{version_id}/pdf-citations/{chunk_id}")
    def pdf_citation(version_id: str, chunk_id: str, body: PdfCitationRequest):
        with factory() as session:
            version = session.get(Version, version_id)
            chunk = session.get(Chunk, chunk_id)
            if not version or not chunk or chunk.version_id != version.id or chunk.source_id != version.source_id:
                raise HTTPException(404, "该版本没有这个引用片段")
            location = re.search(r"第\s+(\d+)\s+页$", chunk.location)
            if not location or Path(version.path).suffix.lower() != ".pdf":
                raise HTTPException(404, "这个片段没有 PDF 页码")
            path = storage.resolve(version.path)
            page = int(location[1])
            quote = body.quote.strip()
            text = quote if quote and quote in chunk.text else chunk.text
            method = next((row["status"] for row in (version.parse_report or {}).get("pdf_pages", [])
                           if row["page"] == page), "native")
        swift = shutil.which("swift") if sys.platform == "darwin" else None
        if not swift or not slots.acquire(timeout=2):
            raise HTTPException(503, "本机暂时无法生成 PDF 高亮预览")
        try:
            output = subprocess.run(
                [swift, str(Path(__file__).with_name("pdf_preview.swift")), str(path), str(page), method],
                input=text.encode(), capture_output=True, timeout=30, check=True,
            )
            return json.loads(output.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise HTTPException(503, "本机暂时无法生成 PDF 高亮预览") from error
        finally:
            slots.release()
