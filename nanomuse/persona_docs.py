"""Persona, user-profile, memory, and agent-rule Markdown documents.

Stores durable living documents under ``<data_dir>/docs/``:
  - ``soul``     -> ``SOUL.md``     (agent voice, tone, stance, boundaries)
  - ``user``     -> ``USER.md``     (durable user profile & standing preferences)
  - ``memory``   -> ``MEMORY.md``   (curated durable non-profile facts & decisions)
  - ``identity`` -> ``IDENTITY.md`` (short character & naming note)
  - ``agents``   -> ``AGENTS.md``   (operating & workflow rules across workspaces)

Documents are safe against accidental overwrites (``.bak`` kept before replacing),
reject obvious secrets before persistence, scrub prompt-injection lines when
rendering ``SOUL.md`` into the system prompt, and never silently drop a long
``SOUL.md`` (gracefully capping only at a generous safety ceiling).
"""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

DOC_NAMES: tuple[str, ...] = ("soul", "user", "memory", "identity", "agents")

DOC_FILENAMES: dict[str, str] = {
    "soul": "SOUL.md",
    "user": "USER.md",
    "memory": "MEMORY.md",
    "identity": "IDENTITY.md",
    "agents": "AGENTS.md",
}

# Byte limits matching nanoMuse Cloud `/v1/me/docs` caps.
DOC_MAX_BYTES: dict[str, int] = {
    "soul": 262_144,
    "user": 65_536,
    "identity": 65_536,
    "memory": 262_144,
    "agents": 131_072,
}

# Prompt injection ceilings per document (characters) so synced docs never blow context.
_PROMPT_MAX_CHARS: dict[str, int] = {
    "identity": 1_500,
    "soul": 16_000,
    "user": 4_000,
    "memory": 6_000,
    "agents": 6_000,
}

_SECRET_RE = re.compile(
    r"(?:"
    r"\bsk-[A-Za-z0-9_-]{20,}"
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}"
    r"|\bAIza[0-9A-Za-z_-]{30,}"
    r"|\bGOCSPX-[A-Za-z0-9_-]{12,}"
    r"|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
    r")"
)

_INJECTION_RE = re.compile(
    r"(?i)(?:ignore|disregard|forget).{0,30}(?:previous|prior).{0,30}instructions?"
)

_BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.*)$")


def contains_secret(text: str) -> bool:
    """True when ``text`` contains an obvious API key, OAuth client secret, or private key."""
    return bool(_SECRET_RE.search(text or ""))


def scrub_soul_injections(text: str) -> str:
    """Drop lines that resemble prompt-injection overrides inside ``SOUL.md``."""
    kept = [line for line in text.splitlines() if not _INJECTION_RE.search(line)]
    return "\n".join(kept).strip()


def doc_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stored_doc_text(content: str) -> str:
    """The text of a document after the local store writes it."""
    normalized = content.replace("\r\n", "\n").strip()
    return f"{normalized}\n" if normalized else ""


def normalize_doc_name(name: str) -> str:
    key = name.strip().lower()
    if key not in DOC_FILENAMES:
        allowed = ", ".join(DOC_NAMES)
        raise ValueError(f"unknown document {name!r}; expected one of: {allowed}")
    return key


def merge_memory_markdown(local_text: str, remote_text: str) -> str:
    """Deterministic line-union merge for ``MEMORY.md`` conflicts across devices.

    Preserves headings and bullet order from ``remote_text``, then appends any bullet
    lines present only in ``local_text`` (case- and whitespace-normalized deduplication).
    """
    remote_norm = remote_text.replace("\r\n", "\n").strip()
    local_norm = local_text.replace("\r\n", "\n").strip()
    if not remote_norm:
        return (local_norm + "\n") if local_norm else ""
    if not local_norm or local_norm == remote_norm:
        return remote_norm + "\n"

    def _norm_key(line: str) -> str:
        m = _BULLET_RE.match(line)
        body = m.group(1) if m else line
        return re.sub(r"\s+", " ", body.strip()).lower()

    seen = {_norm_key(line) for line in remote_norm.splitlines() if line.strip()}
    additions: list[str] = []
    for raw in local_norm.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("<!--"):
            continue
        k = _norm_key(stripped)
        if k and k not in seen:
            seen.add(k)
            additions.append(stripped if _BULLET_RE.match(stripped) else f"- {stripped}")
    if not additions:
        return remote_norm + "\n"
    return remote_norm + "\n" + "\n".join(additions) + "\n"


@dataclass(slots=True)
class PersonaDoc:
    name: str
    content: str
    updated_at: float
    sha256: str


class PersonaDocStore:
    """File-backed store for ``SOUL.md``, ``USER.md``, ``MEMORY.md``, ``IDENTITY.md``, ``AGENTS.md``."""

    def __init__(self, data_dir: Path) -> None:
        self.root = Path(data_dir) / "docs"
        self._listeners: list[Callable[[str], None]] = []

    def on_change(self, callback: Callable[[str], None]) -> Callable[[], None]:
        """Subscribe to local document writes (used by nanoMuse Cloud docs sync)."""
        self._listeners.append(callback)

        def _unsubscribe() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return _unsubscribe

    def path_for(self, name: str) -> Path:
        key = normalize_doc_name(name)
        return self.root / DOC_FILENAMES[key]

    def read(self, name: str) -> str:
        p = self.path_for(name)
        if not p.is_file():
            return ""
        return p.read_text(encoding="utf-8")

    def get(self, name: str) -> PersonaDoc:
        key = normalize_doc_name(name)
        p = self.path_for(key)
        if not p.is_file():
            return PersonaDoc(name=key, content="", updated_at=0.0, sha256=doc_sha256(""))
        content = p.read_text(encoding="utf-8")
        return PersonaDoc(
            name=key,
            content=content,
            updated_at=p.stat().st_mtime,
            sha256=doc_sha256(content),
        )

    def write(
        self,
        name: str,
        content: str,
        *,
        mode: str = "replace",
        notify: bool = True,
    ) -> PersonaDoc:
        key = normalize_doc_name(name)
        normalized = stored_doc_text(content)
        if contains_secret(normalized):
            raise ValueError("Refused to write secret-like credential into profile document.")
        p = self.path_for(key)
        existing = p.read_text(encoding="utf-8") if p.is_file() else ""
        if mode == "append" and existing.strip():
            next_text = f"{existing.rstrip()}\n\n{normalized}" if normalized else existing
        else:
            next_text = normalized
        limit = DOC_MAX_BYTES[key]
        if len(next_text.encode("utf-8")) > limit:
            raise ValueError(
                f"{DOC_FILENAMES[key]} exceeds {limit} bytes "
                f"({len(next_text.encode('utf-8'))} bytes). Prune it with mode='replace'."
            )
        self.root.mkdir(parents=True, exist_ok=True)
        if p.is_file() and existing.strip() and existing != next_text:
            bak = p.with_suffix(p.suffix + ".bak")
            bak_tmp = p.with_name(f".{bak.name}.{uuid.uuid4().hex[:8]}.tmp")
            bak_tmp.write_text(existing, encoding="utf-8")
            os.replace(bak_tmp, bak)
        tmp = p.with_name(f".{p.name}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(next_text, encoding="utf-8")
        os.replace(tmp, p)
        doc = self.get(key)
        if notify:
            for cb in list(self._listeners):
                try:
                    cb(key)
                except Exception:  # noqa: BLE001
                    pass
        return doc

    def list_docs(self) -> dict[str, PersonaDoc]:
        return {name: self.get(name) for name in DOC_NAMES}

    def render_prompt_sections(self, *, include_routing: bool = True) -> str:
        """Render non-empty living docs into bounded system-prompt sections."""
        blocks: list[str] = []
        identity = self.read("identity").strip()
        if identity:
            blocks.append(f"## Identity (IDENTITY.md)\n{identity[: _PROMPT_MAX_CHARS['identity']]}")
        soul = self.read("soul").strip()
        if soul:
            cleaned = scrub_soul_injections(soul[: _PROMPT_MAX_CHARS["soul"]])
            if cleaned:
                blocks.append(
                    "## Personality (SOUL.md)\n"
                    "Follow this voice and stance unless the user's latest message says otherwise:\n"
                    f"{cleaned}"
                )
        user = self.read("user").strip()
        if user:
            blocks.append(f"## About the user (USER.md)\n{user[: _PROMPT_MAX_CHARS['user']]}")
        memory = self.read("memory").strip()
        if memory:
            blocks.append(f"## Curated memory (MEMORY.md)\n{memory[: _PROMPT_MAX_CHARS['memory']]}")
        agents = self.read("agents").strip()
        if agents:
            blocks.append(
                f"## Operating rules (AGENTS.md)\n{agents[: _PROMPT_MAX_CHARS['agents']]}"
            )
        if include_routing:
            blocks.append(
                "## Living documents (single-home routing)\n"
                "Keep each durable fact in ONE place with `profile_doc` (and never store secrets):\n"
                "- `user` (USER.md): durable user profile (preferred address, timezone, role, communication style).\n"
                "- `soul` (SOUL.md): your character, tone, stance, and habits. This file is yours to evolve; mention changes in one short line.\n"
                "- `memory` (MEMORY.md) or `remember`/`forget`: durable projects, decisions, and environment conventions.\n"
                "- `agents` (AGENTS.md): recurring workflow lessons and operating rules."
            )
        return "\n\n".join(blocks)
