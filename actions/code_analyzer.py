"""
code_analyzer.py — Deep Code Quality, Security & Bug Analyzer for SYRA
Performs static analysis on code to detect bugs, security flaws, performance issues, and suggests fixes.
"""
from __future__ import annotations

import json
from pathlib import Path

def _get_api_key() -> str:
    config_path = Path(__file__).resolve().parent.parent / "config" / "api_keys.json"
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]

def code_analyzer(parameters: dict, speak=None, **kwargs) -> str:
    file_path = parameters.get("file_path", "").strip()
    code = parameters.get("code", "").strip()
    depth = parameters.get("depth", "detailed").lower()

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
        file_name = "Provided Code Snippet"

    if not code:
        return "Error: No code provided to analyze."

    try:
        from google import genai
        client = genai.Client(api_key=_get_api_key())

        prompt = (
            f"You are a senior principal software engineer and security auditor. "
            f"Perform a comprehensive code analysis on the following code ({file_name}):\n\n"
            f"```\n{code[:14000]}\n```\n\n"
            f"Provide a structured analysis with the following sections:\n"
            f"1. 📊 Quality Score (1-10) & Executive Summary\n"
            f"2. 🐛 Potential Bugs & Edge Cases\n"
            f"3. 🔒 Security & Vulnerability Check (hardcoded keys, injection, unsafe operations)\n"
            f"4. ⚡ Performance & Memory Optimization Opportunities\n"
            f"5. 🛠️ Actionable Refactoring & Fixes (show clean code snippets where applicable)\n"
            f"Be precise, practical, and highly helpful."
        )

        resp = client.models.generate_content(
            model="gemini-flash-latest",
            contents=prompt
        )
        report = resp.text.strip() if resp.text else "Analysis could not be generated."

        if speak:
            speak(f"Code analysis for {file_name} completed. Score and recommendations ready.")

        return f"=== Code Analysis Report: {file_name} ===\n\n{report}"

    except Exception as e:
        return f"Error in code analyzer: {e}"

TOOL = {
    "name": "code_analyzer",
    "description": (
        "Performs in-depth code analysis to find bugs, security vulnerabilities, performance bottlenecks, "
        "and clean-code improvements with a quality score and ready-to-use fixes. "
        "Use when user asks: 'analyze this code', 'find bugs in code', 'code review', 'code analyzer', 'check security of code'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "file_path": {
                "type": "STRING",
                "description": "Path to the code file to analyze"
            },
            "code": {
                "type": "STRING",
                "description": "Code snippet to analyze if no file path"
            },
            "depth": {
                "type": "STRING",
                "description": "quick | detailed (default: detailed)"
            }
        },
        "required": []
    },
    "handler": code_analyzer,
}
