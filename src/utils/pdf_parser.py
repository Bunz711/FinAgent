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
    # 页数上限：年报通常 100-300 页，超过 500 页多半是文件异常或非标准年报，
    # 避免整份解析拖垮进程/内存
    MAX_PAGES = 500
    try:
        with pdfplumber.open(file_path) as pdf:
            total_pages = len(pdf.pages)
            if total_pages > MAX_PAGES:
                print(f"[PDFParser] WARNING: PDF 共 {total_pages} 页，超过上限 {MAX_PAGES}，仅解析前 {MAX_PAGES} 页")
            for i, page in enumerate(pdf.pages):
                if i >= MAX_PAGES:
                    break
                page_text = page.extract_text()
                if page_text:
                    text_parts.append(f"--- 第{i+1}页 ---\n{page_text}")
        text = "\n\n".join(text_parts)
        if not text.strip():
            raise ValueError("PDF 文件未提取到文本内容，可能是扫描件或图片型PDF")
        return text
    except Exception as e:
        raise RuntimeError(f"PDF 解析失败: {e}")
