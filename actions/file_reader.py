"""
file_reader.py — Universal File Reader for SYRA
Reads, extracts, and summarizes content from any file: text, pdf, docx, csv, json, log, etc.
"""
from __future__ import annotations

import json
from pathlib import Path

def _get_api_key() -> str:
    config_path = Path(__file__).resolve().parent.parent / "config" / "api_keys.json"
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]

def _read_pdf(path: Path) -> str:
    try:
        import pypdf
        reader = pypdf.PdfReader(str(path))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        return text.strip()
    except Exception:
        try:
            import pdfplumber
            with pdfplumber.open(str(path)) as pdf:
                return "\n".join(p.extract_text() or "" for p in pdf.pages).strip()
        except Exception as e:
            return f"Could not parse PDF: {e}"

def _read_docx(path: Path) -> str:
    try:
        import docx
        doc = docx.Document(str(path))
        return "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    except Exception as e:
        return f"Could not parse docx: {e}"

def file_reader(parameters: dict, speak=None, **kwargs) -> str:
    file_path = parameters.get("file_path", "").strip()
    mode = parameters.get("mode", "read").lower()
    max_length = int(parameters.get("max_length", 4000))

    if not file_path:
        return "Error: No file_path provided to file_reader."

    p = Path(file_path)
    if not p.is_absolute():
        desktop = Path.home() / "Desktop"
        cand = desktop / p
        p = cand if cand.exists() else Path.cwd() / p

    if not p.exists():
        return f"Error: File not found: {file_path}"

    ext = p.suffix.lower()
    content = ""

    try:
        if ext == ".pdf":
            content = _read_pdf(p)
        elif ext in (".docx", ".doc"):
            content = _read_docx(p)
        else:
            try:
                content = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                content = p.read_text(encoding="latin-1", errors="replace")

        if not content.strip():
            return f"The file '{p.name}' is empty."

        if mode == "summarize":
            from google import genai
            client = genai.Client(api_key=_get_api_key())
            resp = client.models.generate_content(
                model="gemini-flash-latest",
                contents=f"Summarize the key information from this document clearly and concisely:\n\n{content[:12000]}"
            )
            summary = resp.text.strip() if resp.text else content[:max_length]
            if speak:
                speak(f"Here is the summary of {p.name}: {summary[:150]}")
            return f"=== Summary of {p.name} ===\n\n{summary}"

        truncated = content[:max_length]
        if len(content) > max_length:
            truncated += f"\n\n... [Truncated: showing {max_length} of {len(content)} characters]"

        if speak:
            speak(f"Read {p.name}: {truncated[:120]}")
        return f"=== Content of {p.name} ===\n\n{truncated}"

    except Exception as e:
        return f"Error reading file {file_path}: {e}"

TOOL = {
    "name": "file_reader",
    "description": (
        "Reads, inspects, or summarizes the contents of any file on the computer (PDF, Word docx, TXT, MD, CSV, JSON, LOG). "
        "Use when the user asks to read a file, inspect a document, or summarize file contents."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "file_path": {
                "type": "STRING",
                "description": "Path to the file to read (absolute or relative to Desktop/cwd)"
            },
            "mode": {
                "type": "STRING",
                "description": "read (full text read) | summarize (provide high-level summary)"
            },
            "max_length": {
                "type": "INTEGER",
                "description": "Max characters to return (default: 4000)"
            }
        },
        "required": ["file_path"]
    },
    "handler": file_reader,
}
