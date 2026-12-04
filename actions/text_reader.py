"""
text_reader.py — Text & Clipboard Reader for SYRA
Reads given text aloud, reads clipboard content, or explains long text in clear speech.
"""
from __future__ import annotations

import json
from pathlib import Path

def _get_api_key() -> str:
    config_path = Path(__file__).resolve().parent.parent / "config" / "api_keys.json"
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]

def _get_clipboard_text() -> str:
    try:
        from PyQt6.QtWidgets import QApplication
        cb = QApplication.clipboard()
        if cb:
            return cb.text()
    except Exception:
        pass
    try:
        import pyperclip
        return pyperclip.paste()
    except Exception:
        return ""

def text_reader(parameters: dict, speak=None, **kwargs) -> str:
    text = parameters.get("text", "").strip()
    source = parameters.get("source", "direct").lower()
    simplify = parameters.get("simplify", False)

    if source == "clipboard" or not text:
        clip = _get_clipboard_text()
        if clip:
            text = clip
        elif not text:
            return "No text provided and clipboard is empty."

    if simplify and len(text) > 200:
        try:
            from google import genai
            client = genai.Client(api_key=_get_api_key())
            resp = client.models.generate_content(
                model="gemini-flash-latest",
                contents=f"Simplify this text so it is very easy to understand and pleasant to read aloud:\n\n{text[:6000]}"
            )
            result = resp.text.strip() if resp.text else text
        except Exception:
            result = text
    else:
        result = text

    if speak:
        speak(result[:300])

    return f"=== Text Readout ===\n\n{result}"

TOOL = {
    "name": "text_reader",
    "description": (
        "Reads text aloud or processes text from clipboard or user input. "
        "Use when user asks to: 'read this text', 'read clipboard', 'read what I copied', 'read text aloud'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "text": {
                "type": "STRING",
                "description": "Text to read aloud (leave blank to read from clipboard)"
            },
            "source": {
                "type": "STRING",
                "description": "direct (use text parameter) | clipboard (read currently copied clipboard text)"
            },
            "simplify": {
                "type": "BOOLEAN",
                "description": "Whether to simplify complex text before reading aloud"
            }
        },
        "required": []
    },
    "handler": text_reader,
}
