"""
PDF parser — extract text from annual report PDF files.
"""
from __future__ import annotations


def parse_pdf(file_path: str) -> str:
    """
    Extract text from a PDF file using pdfplumber.

    Args:
        file_path: Path to the PDF file

    Returns:
        Extracted text as a single string
    """
    try:
        import pdfplumber
    except ImportError:
        raise ImportError("pdfplumber is required for PDF parsing. Install with: pip install pdfplumber")

    text_parts = []
    try:
        with pdfplumber.open(file_path) as pdf:
            for i, page in enumerate(pdf.pages):
                page_text = page.extract_text()
                if page_text:
                    text_parts.append(f"--- 第{i+1}页 ---\n{page_text}")
        text = "\n\n".join(text_parts)
        if not text.strip():
            raise ValueError("PDF 文件未提取到文本内容，可能是扫描件或图片型PDF")
        return text
    except Exception as e:
        raise RuntimeError(f"PDF 解析失败: {e}")
