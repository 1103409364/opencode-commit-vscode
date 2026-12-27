"""Pure helpers for the OpenCode Commit Winc plugin.

This module carries the behaviour ported from the VS Code extension: settings
normalisation, prompt assembly, output cleanup, error formatting, executable
candidates and local clipboard command selection.  It has no Winc protocol
dependencies so it can be tested directly.
"""

import json
import math
import os
import re
import shlex
import sys

PLUGIN_ID = "opencode.commit"
PAGE_ID = "commit"

MAX_STDIN_BYTES = 512 * 1024
MAX_FIELD_CHARS = 10000
MAX_NOTIFY_CHARS = 500
MAX_TIMEOUT_SECONDS = 600.0
DEFAULT_TIMEOUT_SECONDS = 120.0
MIN_TIMEOUT_SECONDS = 5.0
DEFAULT_MAX_DIFF_CHARS = 60000
MIN_MAX_DIFF_CHARS = 1000
DEFAULT_COMMAND = "opencode"
DEFAULT_ARGS = ["run", "--archived"]

ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")
REPORTED_ERROR = re.compile(r"error|failed|not found|denied", re.IGNORECASE)
ERROR_PREFIX = re.compile(r"^error:\s*", re.IGNORECASE)


def strip_ansi(value):
    """Remove ANSI colour escapes, treating missing values as empty text."""
    if value is None:
        return ""
    return ANSI_ESCAPE.sub("", str(value))


def _parse_number(value):
    """Return a finite float for a number or numeric string, otherwise None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def parse_args(value):
    """Accept a list of arguments or a shell-like argument string."""
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    if value is None:
        return list(DEFAULT_ARGS)
    if not isinstance(value, str):
        return list(DEFAULT_ARGS)
    text = value.strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, list) and all(isinstance(item, str) for item in parsed):
            return list(parsed)
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def normalize_settings(raw):
    """Return the effective settings with defaults and bounds applied."""
    values = raw if isinstance(raw, dict) else {}

    command = values.get("command", DEFAULT_COMMAND)
    command = command.strip() if isinstance(command, str) else DEFAULT_COMMAND
    if not command:
        command = DEFAULT_COMMAND

    args_raw = values.get("args", " ".join(DEFAULT_ARGS))
    args = parse_args(args_raw)

    def text(key):
        value = values.get(key, "")
        return value if isinstance(value, str) else ("" if value is None else str(value))

    agent = text("agent").strip()
    model = text("model").strip()
    instructions = text("instructions")

    max_diff = _parse_number(values.get("maxDiffChars"))
    if max_diff is None or max_diff == 0:
        max_diff = DEFAULT_MAX_DIFF_CHARS
    max_diff = max(MIN_MAX_DIFF_CHARS, int(max_diff))

    timeout = _parse_number(values.get("timeoutSeconds"))
    if timeout is None or timeout == 0:
        timeout = DEFAULT_TIMEOUT_SECONDS
    timeout = max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, timeout))

    return {
        "command": command,
        "args": args,
        "agent": agent,
        "model": model,
        "instructions": instructions,
        "maxDiffChars": max_diff,
        "timeoutSeconds": timeout,
    }


def candidate_commands(configured, home=None):
    """Return the executable candidates to try, in order, without duplicates."""
    command = (configured or "").strip() if isinstance(configured, str) else ""
    home = home or os.path.expanduser("~")
    fallbacks = [
        "opencode",
        os.path.join(home, ".opencode", "bin", "opencode"),
        "/usr/local/bin/opencode",
        "/opt/homebrew/bin/opencode",
    ]
    if command and command != "opencode":
        return [command]
    return list(dict.fromkeys(fallbacks))


def build_prompt(stat, diff, instructions="", max_diff_chars=DEFAULT_MAX_DIFF_CHARS):
    """Assemble the prompt sent to opencode, truncating oversized diffs."""
    limit_number = _parse_number(max_diff_chars)
    if limit_number is None or limit_number == 0:
        limit_number = DEFAULT_MAX_DIFF_CHARS
    limit = max(MIN_MAX_DIFF_CHARS, int(limit_number))

    stat_text = stat if isinstance(stat, str) else ("" if stat is None else str(stat))
    diff_text = diff if isinstance(diff, str) else ("" if diff is None else str(diff))
    body = (
        diff_text[:limit] + "\n... [diff truncated]"
        if len(diff_text) > limit
        else diff_text
    )
    lines = ["Write the commit message for the staged changes below."]
    if isinstance(instructions, str) and instructions.strip():
        lines.extend(["", instructions.strip()])
    lines.extend(
        [
            "",
            "--- git diff --stat ---",
            stat_text.strip(),
            "",
            "--- git diff ---",
            body.strip(),
        ]
    )
    prompt = "\n".join(lines)
    return clamp_utf8_bytes(prompt, MAX_STDIN_BYTES, "\n... [prompt truncated]")


def clamp_utf8_bytes(text, max_bytes, marker=""):
    """Trim text so its UTF-8 encoding fits within max_bytes characters."""
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    marker_data = marker.encode("utf-8")
    if len(marker_data) >= max_bytes:
        return marker_data[:max_bytes].decode("utf-8", "ignore")
    kept = data[: max_bytes - len(marker_data)].decode("utf-8", "ignore")
    return kept + marker


def clip_chars(text, limit):
    """Limit a string to at most limit Unicode characters."""
    text = "" if text is None else str(text)
    return text[:limit]


def clean_message(raw):
    """Clean opencode output into a commit message, matching the VS Code port."""
    text = strip_ansi("" if raw is None else str(raw))
    text = text.replace("\r\n", "\n")
    lines = [line for line in text.split("\n") if not line.strip().startswith("```")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > 1 and text.startswith('"') and text.endswith('"'):
        return text[1:-1].strip()
    return text


def first_error_line(message="", stderr=""):
    """Pick a single-line error detail, preferring reported stderr lines."""
    cleaned = strip_ansi(stderr)
    lines = [line.strip() for line in cleaned.split("\n")]
    lines = [line for line in lines if line]
    reported = [line for line in lines if REPORTED_ERROR.search(line)]
    line = (reported[-1] if reported else (lines[-1] if lines else "")) or str(
        message or "unknown error"
    )
    return ERROR_PREFIX.sub("", line, count=1)


def timeout_error_text(seconds):
    rounded = int(math.floor(float(seconds) + 0.5))
    return "timed out after %ds" % rounded


def clipboard_commands():
    """Return local clipboard commands in fallback order for this platform."""
    if sys.platform == "darwin":
        return [["pbcopy"]]
    if os.name == "nt" or sys.platform.startswith("win"):
        return [["clip"]]
    return [
        ["wl-copy"],
        ["xclip", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--input"],
        ["pbcopy"],
        ["clip"],
    ]
