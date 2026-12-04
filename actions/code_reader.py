"""
code_reader.py — Intelligent Code Reader & Explainer for SYRA
Reads source code files, explains logic, classes, functions, and architecture in plain English/Hindi.
"""
from __future__ import annotations

import json
from pathlib import Path

def _get_api_key() -> str:
    config_path = Path(__file__).resolve().parent.parent / "config" / "api_keys.json"
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]

def code_reader(parameters: dict, speak=None, **kwargs) -> str:
    file_path = parameters.get("file_path", "").strip()
    code = parameters.get("code", "").strip()
    focus = parameters.get("focus", "").strip()

    if file_path:
        p = Path(file_path)
        if not p.is_absolute():
            cand = Path.home() / "Desktop" / p
            p = cand if cand.exists() else Path.cwd() / p
        if not p.exists():
            return f"Error: Code file not found: {file_path}"
        try:
            code = p.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            return f"Could not read code file {file_path}: {e}"
        file_name = p.name
    else:
        file_name = "Provided Snippet"

    if not code:
        return "Error: No code provided and no file found to read."

    try:
        from google import genai
        client = genai.Client(api_key=_get_api_key())

        prompt = (
            f"You are an expert code reader. Read and explain the following code ({file_name}).\n"
            f"{f'Focus specifically on: {focus}' if focus else 'Provide a high-level overview, then break down the key functions, classes, data flow, and dependencies.'}\n\n"
            f"Code:\n```\n{code[:12000]}\n```\n\n"
            f"Explain clearly and concisely so even complex logic is easy to understand."
        )

        resp = client.models.generate_content(
            model="gemini-flash-latest",
            contents=prompt
        )
        explanation = resp.text.strip() if resp.text else "Could not generate code explanation."

        if speak:
            speak(f"Code explanation for {file_name}: {explanation[:150]}")

        return f"=== Code Reader: {file_name} ===\n\n{explanation}"

    except Exception as e:
        return f"Error in code reader: {e}"

TOOL = {
    "name": "code_reader",
    "description": (
        "Reads and explains source code files or code snippets. "
        "Breaks down functions, classes, logic, architecture, and purpose in friendly, easy-to-understand terms. "
        "Use when user asks: 'read this code', 'explain this file/script', 'what does this code do', 'code reader'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "file_path": {
                "type": "STRING",
                "description": "Path to the code file to read and explain"
            },
            "code": {
                "type": "STRING",
                "description": "Raw code snippet if no file path"
            },
            "focus": {
                "type": "STRING",
                "description": "Specific function, class, or feature to focus the explanation on"
            }
        },
        "required": []
    },
    "handler": code_reader,
}
