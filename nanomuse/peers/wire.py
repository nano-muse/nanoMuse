"""The envelope two peers exchange: sealed to one reader, signed by one writer.

Each installation has two long-term keys: Ed25519 to sign and X25519 to receive. A message
is encrypted under a key derived from a fresh X25519 pair and the reader's key, then the
header and the ciphertext are signed. Only the standard constructions of ``cryptography``
are used. Not provided: forward secrecy for the reader (whoever steals a reader's key file
can open messages recorded earlier), and hiding who talks to whom and when.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from nanomuse.private import keep_private

VERSION = 1
MAX_BYTES = 64 * 1024
#: how far apart two clocks may be; a message id is remembered for longer than this
MAX_SKEW_S = 300
_HEADER = ("v", "id", "ts", "from", "to", "eph")


class WireError(ValueError):
    """An envelope that is malformed, not for us, stale or not from who it says."""


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def unb64(text: Any, size: int | None = None) -> bytes:
    try:
        raw = base64.urlsafe_b64decode(str(text) + "=" * (-len(str(text)) % 4))
    except ValueError as exc:
        raise WireError("not base64") from exc
    if size is not None and len(raw) != size:
        raise WireError("wrong key length")
    return raw


def fingerprint(sign: str, box: str) -> str:
    """The short name of a pair of public keys, for two people to compare out loud."""
    digest = hashlib.sha256(unb64(sign, 32) + unb64(box, 32)).hexdigest()[:32]
    return "-".join(digest[i : i + 4] for i in range(0, 32, 4))


@dataclass(frozen=True)
class Message:
    id: str
    sender: str
    kind: str
    body: dict[str, Any]
    re: str


class Identity:
    """This installation's private keys."""

    def __init__(self, sign: Ed25519PrivateKey, box: X25519PrivateKey):
        self._sign = sign
        self._box = box
        self.sign_public = b64(sign.public_key().public_bytes_raw())
        self.box_public = b64(box.public_key().public_bytes_raw())
        self.id = fingerprint(self.sign_public, self.box_public)

    @classmethod
    def generate(cls) -> Identity:
        return cls(Ed25519PrivateKey.generate(), X25519PrivateKey.generate())

    @classmethod
    def load(cls, path: Path) -> Identity:
        """The keys in ``path``, made on first use and readable by the owner alone."""
        if not path.exists():
            made = cls.generate()
            path.parent.mkdir(parents=True, exist_ok=True)
            data = json.dumps(
                {
                    "sign": b64(made._sign.private_bytes_raw()),
                    "box": b64(made._box.private_bytes_raw()),
                }
            )
            tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
            keep_private(tmp)
            try:
                # link, not rename: of two processes starting together, the first one's keys stay
                os.link(tmp, path)
            except FileExistsError:
                pass
            finally:
                tmp.unlink()
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            Ed25519PrivateKey.from_private_bytes(unb64(raw["sign"], 32)),
            X25519PrivateKey.from_private_bytes(unb64(raw["box"], 32)),
        )

    def seal(
        self, to: str, to_box: str, kind: str, body: dict[str, Any], re: str = ""
    ) -> dict[str, Any]:
        once = X25519PrivateKey.generate()
        eph = once.public_key().public_bytes_raw()
        reader = unb64(to_box, 32)
        header = {
            "v": VERSION,
            "id": uuid.uuid4().hex,
            "ts": int(time.time()),
            "from": self.id,
            "to": to,
            "eph": b64(eph),
        }
        aad = _canonical(header)
        plain = json.dumps({"kind": kind, "body": body, "re": re}, ensure_ascii=False)
        key = _derive(once.exchange(X25519PublicKey.from_public_bytes(reader)), eph, reader)
        # the key is used for this one message, so a fixed nonce never repeats under it
        box = ChaCha20Poly1305(key).encrypt(b"\0" * 12, plain.encode("utf-8"), aad)
        return {**header, "box": b64(box), "sig": b64(self._sign.sign(aad + box))}

    def decrypt(self, envelope: dict[str, Any]) -> Message:
        """Decrypt without judging the sender; the caller must :func:`verify` as well."""
        header = _header(envelope)
        if header["to"] != self.id:
            raise WireError("not addressed to this agent")
        if abs(time.time() - header["ts"]) > MAX_SKEW_S:
            raise WireError("too old, or the clocks differ")
        eph = unb64(header["eph"], 32)
        try:
            shared = self._box.exchange(X25519PublicKey.from_public_bytes(eph))
            key = _derive(shared, eph, unb64(self.box_public, 32))
            plain = ChaCha20Poly1305(key).decrypt(
                b"\0" * 12, unb64(envelope.get("box")), _canonical(header)
            )
            inner = json.loads(plain)
        except (InvalidTag, ValueError) as exc:
            raise WireError("cannot be opened") from exc
        if not isinstance(inner, dict) or not isinstance(inner.get("body"), dict):
            raise WireError("malformed message")
        return Message(
            id=header["id"],
            sender=header["from"],
            kind=str(inner.get("kind") or ""),
            body=inner["body"],
            re=str(inner.get("re") or ""),
        )


def verify(envelope: dict[str, Any], sign: str) -> None:
    """Raise unless ``envelope`` was signed with the key ``sign``."""
    signed = _canonical(_header(envelope)) + unb64(envelope.get("box"))
    try:
        Ed25519PublicKey.from_public_bytes(unb64(sign, 32)).verify(
            unb64(envelope.get("sig"), 64), signed
        )
    except InvalidSignature as exc:
        raise WireError("bad signature") from exc


def _header(envelope: Any) -> dict[str, Any]:
    if not isinstance(envelope, dict) or envelope.get("v") != VERSION:
        raise WireError("unknown envelope")
    header = {name: envelope.get(name) for name in _HEADER}
    if type(header["ts"]) is not int:
        raise WireError("malformed envelope")
    for name in ("id", "from", "to", "eph"):
        value = header[name]
        if not isinstance(value, str) or not 0 < len(value) <= 64:
            raise WireError("malformed envelope")
    return header


def _canonical(header: dict[str, Any]) -> bytes:
    return json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _derive(shared: bytes, eph: bytes, reader: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=eph + reader, info=b"nanomuse-peers/1"
    ).derive(shared)


__all__ = ["MAX_BYTES", "MAX_SKEW_S", "Identity", "Message", "WireError", "fingerprint", "verify"]
