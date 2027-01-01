"""A fake OS keychain for tests, shared with child processes through a file.

The gatekeeper child reads its key from the keychain on Windows, so a fake
that only exists in the test process cannot stand in for it: the child is a
separate process and would read the real Credential Manager. This backend
stores entries in a JSON file named by ``NANOMUSE_FAKE_KEYRING_FILE`` and is
selected through keyring's own ``PYTHON_KEYRING_BACKEND`` environment
variable, which the child inherits, so parent and child see the same fake
keychain and the real one is never touched. It is test code only: nothing
in the runtime selects it, and the file it writes holds test keys only.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

try:
    import keyring
    import keyring.backend
    import keyring.errors

    _BackendBase = keyring.backend.KeyringBackend
    _DeleteError = keyring.errors.PasswordDeleteError
except ImportError:  # a checkout whose environment predates the keyring dependency
    keyring = None  # type: ignore[assignment]

    class _BackendBase:  # type: ignore[no-redef]
        priority = 1

    class _DeleteError(Exception):  # type: ignore[no-redef]
        pass


_FILE_ENV = "NANOMUSE_FAKE_KEYRING_FILE"
_BACKEND = "tests.fake_keyring.FileKeyring"


class FileKeyring(_BackendBase):  # type: ignore[valid-type,misc]
    """Keyring backend over a JSON file, so a child process shares the fake."""

    priority = 1  # type: ignore[assignment]

    def _store(self) -> dict[str, str]:
        path = os.environ.get(_FILE_ENV)
        if not path or not Path(path).exists():
            return {}
        try:
            data = json.loads(Path(path).read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, store: dict[str, str]) -> None:
        path = Path(os.environ[_FILE_ENV])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(store), "utf-8")

    @staticmethod
    def _key(service: str, username: str) -> str:
        return f"{service}\n{username}"

    def get_password(self, service: str, username: str) -> str | None:
        return self._store().get(self._key(service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        store = self._store()
        store[self._key(service, username)] = password
        self._save(store)

    def delete_password(self, service: str, username: str) -> None:
        store = self._store()
        if store.pop(self._key(service, username), None) is None:
            raise _DeleteError("no such entry in the fake keychain")
        self._save(store)


def install_fake_keychain(monkeypatch: Any, tmp_path: Path) -> Path:
    """Point this process and its children at a fresh fake keychain file.

    ``PYTHONPATH`` gains the repository root so the child can import the
    backend wherever pytest was started from."""
    store_file = tmp_path / "fake-keyring.json"
    monkeypatch.setenv(_FILE_ENV, str(store_file))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", _BACKEND)
    # The parent process too, explicitly: keyring caches the backend it
    # first loaded, so the environment alone would not move a parent that
    # already touched the real keychain in an earlier test.
    if keyring is not None:
        keyring.set_keyring(FileKeyring())
    root = str(Path(__file__).resolve().parent.parent)
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", root + (os.pathsep + existing if existing else ""))
    return store_file
