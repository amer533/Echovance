"""System prompt templates, one file per prompt version (e.g. extract-v2.md).

A file holds the prompt text exactly as it is sent. Values that come from code (taxonomy, limits) are written
as `{{ name }}` placeholders and filled in by `render`. Single braces are ordinary text. Rendering fails
loudly on a missing file, an unknown or unfilled placeholder, or a value that the template never uses, so a
prompt can never be sent half-rendered. Line endings are normalised to LF so a Windows checkout produces
the same prompt (and request fingerprints) as any other platform.

Prompt files must never contain dataset messages (development or held-out split) as examples; this is
enforced by services/split_guard.py and tests/test_prompt_quality.py.
"""
from __future__ import annotations

import re
from pathlib import Path

PROMPT_DIR = Path(__file__).resolve().parent
_PLACEHOLDER = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_NAME = re.compile(r"[a-z_][a-z0-9_]*")


class PromptTemplateError(RuntimeError):
    pass


def render(name: str, **values) -> str:
    """Load `<name>.md` and substitute every `{{ key }}` with values[key]."""
    path = PROMPT_DIR / f"{name}.md"
    try:
        text = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        raise PromptTemplateError(f"Prompt template {path} is missing.") from None
    except UnicodeDecodeError as exc:
        raise PromptTemplateError(f"Prompt template {path} is not valid UTF-8: {exc}") from None
    text = text.replace("\r\n", "\n")
    if not text.strip():
        raise PromptTemplateError(f"Prompt template {path} is empty.")
    stray = _PLACEHOLDER.sub("", text)
    if "{{" in stray or "}}" in stray:
        raise PromptTemplateError(f"{path.name}: unbalanced '{{{{' or '}}}}' in the template.")
    used: set[str] = set()

    def fill(match: re.Match) -> str:
        key = match.group(1).strip()
        if not _NAME.fullmatch(key):
            raise PromptTemplateError(f"{path.name}: malformed placeholder {match.group(0)!r}.")
        if key not in values:
            raise PromptTemplateError(f"{path.name}: no value supplied for placeholder '{key}'.")
        used.add(key)
        return str(values[key])

    out = _PLACEHOLDER.sub(fill, text)
    unused = set(values) - used
    if unused:
        raise PromptTemplateError(f"{path.name}: values {sorted(unused)} are not used by the template.")
    return out
