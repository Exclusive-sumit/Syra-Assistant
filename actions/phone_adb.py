"""
phone_adb.py — Wireless ADB Android Phone Control Tool for SYRA / Exclusive sumit
Allows controlling a connected Android phone via wireless or USB ADB commands.
"""
from __future__ import annotations

import subprocess
import shlex

def _run_adb(args: list[str]) -> str:
    try:
        cmd = ["adb"] + args
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        output = result.stdout.strip()
        error = result.stderr.strip()
        if result.returncode != 0:
            return f"ADB Error: {error or output or 'Unknown error'}"
        return output or "Success"
    except FileNotFoundError:
        return "Error: ADB is not installed or not found in system PATH."
    except subprocess.TimeoutExpired:
        return "Error: ADB command timed out."
    except Exception as e:
        return f"Error executing ADB: {e}"

def phone_adb(parameters: dict, speak=None, **kwargs) -> str:
    action = parameters.get("action", "").strip().lower()
    target = parameters.get("target", "").strip()
    x = parameters.get("x", 0)
    y = parameters.get("y", 0)
    x2 = parameters.get("x2", 0)
    y2 = parameters.get("y2", 0)
    text = parameters.get("text", "").strip()
    key = parameters.get("key", "").strip()

    if not action:
        return "Error: No action specified for phone ADB control."

    if action == "connect":
        if not target:
            return "Error: Please provide the phone IP and port (e.g., 192.168.1.5:5555)."
        res = _run_adb(["connect", target])
        if speak:
            speak("Phone connected via wireless ADB successfully.")
        return f"ADB Connect Result: {res}"

    elif action == "disconnect":
        res = _run_adb(["disconnect"])
        return f"ADB Disconnect Result: {res}"

    elif action == "devices":
        res = _run_adb(["devices"])
        return f"Connected ADB Devices:\n{res}"

    elif action == "open_app" or action == "launch":
        if not target:
            return "Error: Please specify the app package name or activity (e.g., com.google.android.youtube)."
        # Try launching via monkey or am start
        res = _run_adb(["shell", "am", "start", "-n", target])
        if "Error" in res:
            # Fallback to package intent or monkey
            res = _run_adb(["shell", "monkey", "-p", target, "-c", "android.intent.category.LAUNCHER", "1"])
        if speak:
            speak(f"Opening application on phone.")
        return f"App Launch Result: {res}"

    elif action == "tap":
        res = _run_adb(["shell", "input", "tap", str(x), str(y)])
        return f"Tap Result at ({x}, {y}): {res}"

    elif action == "swipe":
        res = _run_adb(["shell", "input", "swipe", str(x), str(y), str(x2), str(y2)])
        return f"Swipe Result from ({x},{y}) to ({x2},{y2}): {res}"

    elif action == "type":
        if not text:
            return "Error: No text provided to type."
        # Escape spaces for adb input text if needed or replace spaces with %s
        escaped_text = text.replace(" ", "%s")
        res = _run_adb(["shell", "input", "text", escaped_text])
        return f"Type Result: {res}"

    elif action == "key":
        if not key:
            return "Error: No key event specified (e.g., HOME, BACK, VOLUME_UP, POWER)."
        # Map friendly names to keycodes
        key_map = {
            "home": "3",
            "back": "4",
            "menu": "82",
            "volume_up": "24",
            "volume_down": "25",
            "power": "26",
            "enter": "66",
            "backspace": "67",
        }
        keycode = key_map.get(key.lower(), key)
        res = _run_adb(["shell", "input", "keyevent", keycode])
        return f"Key Event Result ({key}): {res}"

    elif action == "shell":
        if not target:
            return "Error: No shell command provided."
        parts = shlex.split(target)
        res = _run_adb(["shell"] + parts)
        return f"ADB Shell Output:\n{res}"

    else:
        return f"Unknown phone action: {action}. Supported: connect, disconnect, devices, open_app, tap, swipe, type, key, shell."

TOOL = {
    "name": "phone_adb",
    "description": (
        "Controls an Android phone wirelessly or via USB using ADB commands. "
        "Supports connecting to phone via IP:port, opening apps, tapping, swiping, typing text, "
        "sending key events (home, back, volume, power), and running adb shell commands. "
        "Use when user asks to control phone, open app on phone, tap phone screen, type on phone, or check connected devices."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "Action to perform: connect, disconnect, devices, open_app, tap, swipe, type, key, shell"
            },
            "target": {
                "type": "STRING",
                "description": "IP:port for connect (e.g. 192.168.1.10:5555), package name for open_app, or shell command"
            },
            "x": {
                "type": "INTEGER",
                "description": "X coordinate for tap or start X for swipe"
            },
            "y": {
                "type": "INTEGER",
                "description": "Y coordinate for tap or start Y for swipe"
            },
            "x2": {
                "type": "INTEGER",
                "description": "End X coordinate for swipe"
            },
            "y2": {
                "type": "INTEGER",
                "description": "End Y coordinate for swipe"
            },
            "text": {
                "type": "STRING",
                "description": "Text to type on phone"
            },
            "key": {
                "type": "STRING",
                "description": "Key event name: home, back, menu, volume_up, volume_down, power, enter, backspace"
            }
        },
        "required": ["action"]
    },
    "handler": phone_adb,
}
