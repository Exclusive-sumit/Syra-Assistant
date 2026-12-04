"""
screen_reader.py — AI Screen Reader & OCR Assistant for SYRA
Captures the screen and reads/extracts all visible text, UI elements, documents, or windows.
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

def _get_api_key() -> str:
    config_path = Path(__file__).resolve().parent.parent / "config" / "api_keys.json"
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]

def _capture_screen_bytes() -> bytes:
    try:
        import mss
        import mss.tools
        with mss.mss() as sct:
            monitors = sct.monitors
            target = monitors[1] if len(monitors) > 1 else monitors[0]
            shot = sct.grab(target)
            return mss.tools.to_png(shot.rgb, shot.size)
    except Exception:
        import PIL.ImageGrab
        buf = io.BytesIO()
        img = PIL.ImageGrab.grab()
        img.save(buf, format="PNG")
        return buf.getvalue()

def screen_reader(parameters: dict, speak=None, **kwargs) -> str:
    action = parameters.get("action", "read_all").lower()
    focus = parameters.get("focus", "").strip()

    try:
        from google import genai
        from PIL import Image

        img_bytes = _capture_screen_bytes()
        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        print(
            f"[ScreenReader] Captured display image {img.width}x{img.height} "
            f"({len(img_bytes)} bytes)"
        )
        img.thumbnail((1280, 720))

        client = genai.Client(api_key=_get_api_key())

        if action == "find_text" and focus:
            prompt = f"Look at this screenshot and locate or read text related to: '{focus}'. Extract the relevant text and its position/context."
            if any(term in focus.casefold() for term in ("market", "nifty", "sensex", "stock", "index")):
                prompt += (
                    " For each visible index or stock, transcribe the exact displayed value, "
                    "change, percentage, timestamp, and source. Report gainers/losers only when "
                    "their names and values are legible. If an overlay, clipping, or small text "
                    "obscures a value, mark it unreadable instead of guessing."
                )
        elif action == "summarize":
            prompt = "Summarize everything currently displayed on the screen clearly: active windows, text, tabs, and what the user is working on."
        else:
            prompt = (
                "You are an intelligent screen reader. Read all visible text, notifications, "
                "headings, documents, and important UI information on this screen clearly and accurately. "
                "Preserve readability and organize the content logically so it sounds natural when read aloud. "
                "For market data, transcribe exact visible index levels, changes, percentages, timestamps, "
                "sources, and headlines; call out unreadable or obstructed content instead of guessing."
            )

        print("[ScreenReader] Sending screenshot for text extraction.")
        resp = client.models.generate_content(
            model="gemini-3.8-flash",
            contents=[prompt, img]
        )
        text = resp.text.strip() if resp.text else "No text found on screen."
        if speak:
            speak(f"Screen read complete: {text[:150]}...")
        return text

    except Exception as e:
        return f"Screen reader error: {e}"

TOOL = {
    "name": "screen_reader",
    "description": (
        "Reads aloud or extracts all text, UI elements, documents, or active windows visible on the user's screen. "
        "For market screens, extract exact visible figures, changes, timestamps, sources, and headlines; "
        "report obstructed or unreadable values instead of guessing. Use when user says: "
        "'read my screen', 'read what is on screen', 'screen reader', 'read this page/window'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "read_all (extract and read all text) | summarize (summarize current screen) | find_text (find specific text on screen)"
            },
            "focus": {
                "type": "STRING",
                "description": "Specific keyword or area to focus on if action is find_text"
            }
        },
        "required": []
    },
    "handler": screen_reader,
}
