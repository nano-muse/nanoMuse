"""Several mailboxes on the email connector: configuration resolution, the account
argument of read_emails / send_email, and the mail trigger poll covering all of them.
Synthetic accounts on .example hosts; IMAP and SMTP are fakes, nothing is sent."""

from __future__ import annotations

import imaplib
import smtplib

import pytest
from pydantic import ValidationError

from nanomuse.config import (
    EmailAccountSettings,
    EmailSettings,
    Settings,
    apply_app_settings,
    load_settings,
)
from nanomuse.llm import MockLLM
from nanomuse.server.service import MuseService
from nanomuse.tools import email_tool
from nanomuse.tools.email_tool import ReadEmails, SendEmail


def _settings(**overrides) -> EmailSettings:
    base = dict(
        enabled=True,
        imap_host="imap.main.example",
        imap_port=993,
        smtp_host="smtp.main.example",
        smtp_port=587,
        address="main@example.com",
        password="main-password",
        accounts=[
            EmailAccountSettings(
                name="work",
                imap_host="imap.work.example",
                smtp_host="smtp.work.example",
                address="work@example.com",
                password="work-password",
            )
        ],
    )
    base.update(overrides)
    return EmailSettings(**base)


def test_single_mailbox_setup_is_unchanged():
    settings = EmailSettings()
    assert settings.account_names() == []
    assert settings.default_account == ""
    resolved = settings.resolve()
    assert resolved.address == "{{vault:EMAIL_ADDRESS}}"
    assert resolved.password == "{{vault:EMAIL_PASSWORD}}"
    assert resolved.accounts == []
    assert settings.mailboxes() == [resolved]


def test_named_account_resolution():
    settings = _settings()
    work = settings.resolve("work")
    assert work.imap_host == "imap.work.example"
    assert work.smtp_host == "smtp.work.example"
    assert work.address == "work@example.com"
    assert work.enabled is True
    assert work.accounts == []
    assert settings.resolve("").imap_host == "imap.main.example"
    assert [box.imap_host for box in settings.mailboxes()] == [
        "imap.main.example",
        "imap.work.example",
    ]
    assert [name for name, _box in settings.named_mailboxes()] == ["", "work"]


def test_account_credentials_default_to_the_vault_by_name():
    settings = _settings(
        accounts=[
            EmailAccountSettings(name="work", imap_host="imap.work.example"),
            EmailAccountSettings(name="side project", imap_host="imap.side.example"),
        ]
    )
    work = settings.resolve("work")
    assert work.address == "{{vault:EMAIL_WORK_ADDRESS}}"
    assert work.password == "{{vault:EMAIL_WORK_PASSWORD}}"
    side = settings.resolve("side project")
    assert side.address == "{{vault:EMAIL_SIDE_PROJECT_ADDRESS}}"
    # an address set in the file is kept as it is
    custom = _settings(
        accounts=[
            EmailAccountSettings(
                name="work", address="{{vault:OTHER_ADDRESS}}", password="{{vault:OTHER_PW}}"
            )
        ]
    ).resolve("work")
    assert custom.address == "{{vault:OTHER_ADDRESS}}"
    assert custom.password == "{{vault:OTHER_PW}}"


def test_default_account_is_used_when_a_call_names_none():
    settings = _settings(default_account="work")
    assert settings.resolve().imap_host == "imap.work.example"
    assert settings.resolve(None).smtp_host == "smtp.work.example"
    # naming the main mailbox still means the main mailbox
    assert settings.resolve("").imap_host == "imap.main.example"


def test_account_names_must_be_unique_and_the_default_must_exist():
    with pytest.raises(ValidationError):
        _settings(
            accounts=[
                EmailAccountSettings(name="work"),
                EmailAccountSettings(name="work"),
            ]
        )
    with pytest.raises(ValidationError):
        _settings(default_account="missing")
    with pytest.raises(ValidationError):
        _settings(accounts=[EmailAccountSettings(name="  ")])
    settings = _settings()
    with pytest.raises(ValueError, match="no email account named 'missing'"):
        settings.resolve("missing")


def test_accounts_load_from_toml(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        """
[connectors.email]
enabled = true
imap_host = "imap.main.example"
smtp_host = "smtp.main.example"
default_account = "work"

[[connectors.email.accounts]]
name = "work"
imap_host = "imap.work.example"
smtp_host = "smtp.work.example"
""",
        encoding="utf-8",
    )
    email = load_settings(cfg).connectors.email
    assert email.account_names() == ["work"]
    assert email.resolve().imap_host == "imap.work.example"


def test_app_settings_can_add_accounts():
    settings = Settings()
    apply_app_settings(
        settings,
        {
            "email": {
                "accounts": [
                    {"name": "work", "imap_host": "imap.work.example"},
                    {"name": "broken"},
                    {"name": " "},
                    {"name": ""},
                    "not a dict",
                ],
                "default_account": "work",
            }
        },
    )
    email = settings.connectors.email
    assert email.account_names() == ["work", "broken"]
    assert email.default_account == "work"
    # an app account with the same name replaces the one from the file
    apply_app_settings(
        settings, {"email": {"accounts": [{"name": "work", "imap_host": "imap.new.example"}]}}
    )
    assert settings.connectors.email.resolve("work").imap_host == "imap.new.example"
    # a default that names no account is not applied
    apply_app_settings(settings, {"email": {"default_account": "missing"}})
    assert settings.connectors.email.default_account == "work"


RAW_MAIL = (
    b"From: Sender <s@example.com>\r\nTo: main@example.com\r\n"
    b"Date: Mon, 1 Dec 2026 09:00:00 +0000\r\nSubject: Hello there\r\n\r\nBody text\r\n"
)


class FakeIMAP:
    """The parts of IMAP4_SSL the connector and the watcher use, keyed by host."""

    boxes: dict[str, dict[int, bytes]] = {}
    logins: list[tuple[str, str, str]] = []

    def __init__(self, host: str, port: int, timeout: float | None = None):
        self.host = host
        self.port = port

    def __enter__(self) -> FakeIMAP:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def login(self, address: str, password: str) -> tuple[str, list]:
        FakeIMAP.logins.append((self.host, address, password))
        return "OK", []

    def select(self, mailbox: str, readonly: bool = False) -> tuple[str, list]:
        return "OK", [b"1"]

    def search(self, charset: str | None, *criteria: str) -> tuple[str, list]:
        uids = sorted(FakeIMAP.boxes.get(self.host, {}))
        return "OK", [" ".join(str(u) for u in uids).encode()]

    def uid(self, command: str, *args: str) -> tuple[str, list]:
        box = FakeIMAP.boxes.get(self.host, {})
        if command == "search":
            return "OK", [" ".join(str(u) for u in sorted(box)).encode()]
        uid = int(args[0])
        return "OK", [(f"1 (UID {uid} RFC822)".encode(), box[uid])]

    def fetch(self, mid: bytes, spec: str) -> tuple[str, list]:
        box = FakeIMAP.boxes.get(self.host, {})
        return "OK", [(b"1 (RFC822)", box[int(mid)])]


class FakeSMTP:
    sent: list[dict] = []

    def __init__(self, host: str, port: int, timeout: float | None = None):
        self.host = host
        self.port = port

    def __enter__(self) -> FakeSMTP:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def ehlo(self) -> None:
        pass

    def starttls(self) -> None:
        pass

    def login(self, address: str, password: str) -> None:
        self.address = address

    def send_message(self, msg) -> None:  # noqa: ANN001 - the stdlib message type
        FakeSMTP.sent.append(
            {"host": self.host, "from": msg["From"], "to": msg["To"], "subject": msg["Subject"]}
        )


@pytest.fixture()
def fake_mail(monkeypatch: pytest.MonkeyPatch):
    FakeIMAP.boxes = {"imap.main.example": {1: RAW_MAIL}, "imap.work.example": {1: RAW_MAIL}}
    FakeIMAP.logins = []
    FakeSMTP.sent = []
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    return FakeIMAP


async def test_read_emails_uses_the_named_account(fake_mail):
    tool = ReadEmails(settings=_settings())
    result = await tool.execute(account="work")
    assert result.ok and "Hello there" in result.output
    assert FakeIMAP.logins == [("imap.work.example", "work@example.com", "work-password")]
    # and the default account when none is named
    FakeIMAP.logins.clear()
    result = await tool.execute()
    assert result.ok
    assert FakeIMAP.logins == [("imap.main.example", "main@example.com", "main-password")]
    # an unknown account fails before any connection is made
    FakeIMAP.logins.clear()
    result = await tool.execute(account="missing")
    assert not result.ok and "no email account named 'missing'" in (result.error or "")
    assert FakeIMAP.logins == []


async def test_send_email_uses_the_named_account(fake_mail):
    tool = SendEmail(settings=_settings())
    result = await tool.execute(to="rcpt@example.com", subject="Hi", body="Body", account="work")
    assert result.ok
    assert FakeSMTP.sent == [
        {
            "host": "smtp.work.example",
            "from": "work@example.com",
            "to": "rcpt@example.com",
            "subject": "Hi",
        }
    ]
    assessment = tool.assess({"to": "rcpt@example.com", "subject": "Hi", "account": "work"})
    assert assessment.egress_target == "smtp.work.example"
    assert "account=work" in assessment.summary


async def test_mail_trigger_poll_covers_every_mailbox(settings, fake_mail):
    settings.connectors.email = _settings()
    service = MuseService(settings, llm=MockLLM())
    trig = service.app.triggers.create("mail", "tell me about rent mail", match="rent")
    fired: list[dict] = []
    service.fire_trigger = lambda trigger_id, **kwargs: fired.append(  # type: ignore[method-assign]
        {"id": trigger_id, **kwargs}
    )
    rent = (
        b"From: Landlord <l@example.com>\r\nTo: me@example.com\r\n"
        b"Subject: Rent from January\r\nDate: Mon, 1 Dec 2026 09:00:00 +0000\r\n\r\nUp by 3%\r\n"
    )
    # The second inbox is empty at first. Its first delivery must still fire.
    FakeIMAP.boxes = {"imap.main.example": {40: RAW_MAIL}, "imap.work.example": {}}

    # the first poll only records where each inbox ends
    service._mail_polled_at = None
    await service._poll_mail()
    assert fired == []
    store = service.app.triggers
    marks = {
        name: service._mail_mark(box) for name, box in settings.connectors.email.named_mailboxes()
    }
    assert store.get_meta(marks[""]) == "40"
    assert store.get_meta(marks["work"]) == "0"

    # a new rent mail in each mailbox fires once, under a key that names its mailbox
    FakeIMAP.boxes["imap.main.example"][41] = rent
    FakeIMAP.boxes["imap.work.example"][8] = rent
    service._mail_polled_at = None
    await service._poll_mail()
    assert sorted(f["key"] for f in fired) == sorted(
        [f"{marks['']}:uid:41", f"{marks['work']}:uid:8"]
    )
    assert all(f["id"] == trig.id for f in fired)
    assert store.get_meta(marks[""]) == "41"
    assert store.get_meta(marks["work"]) == "8"
    assert service.mail_watch_error == ""


def test_context_watch_binding_covers_the_accounts(settings):
    settings.connectors.email = _settings()
    service = MuseService(settings, llm=MockLLM())
    multi = service.context_watch._bindings()[0]
    assert multi
    # the main mailbox alone keeps the binding it has always had
    settings.connectors.email = _settings(accounts=[])
    single = service.context_watch._bindings()[0]
    assert single and single != multi
    # and it changes when the account's address changes
    settings.connectors.email = _settings(accounts=[], address="other@example.com")
    assert service.context_watch._bindings()[0] != single


def test_tools_advertise_the_account_argument():
    assert "account" in ReadEmails(settings=_settings()).parameters["properties"]
    assert "account" in SendEmail(settings=_settings()).parameters["properties"]
    assert email_tool.__all__ == ["ReadEmails", "SendEmail", "scrub_email_secrets"]


def test_non_ascii_account_names_get_their_own_vault_entries():
    settings = _settings(
        accounts=[
            EmailAccountSettings(name="工作", imap_host="imap.work.example"),
            EmailAccountSettings(name="个人", imap_host="imap.home.example"),
        ]
    )
    work = settings.resolve("工作")
    home = settings.resolve("个人")
    # both names slug to nothing, so before the hash they shared EMAIL_ACCOUNT_*;
    # each now reads its own entries
    assert work.address.startswith("{{vault:EMAIL_ACCOUNT_")
    assert home.address.startswith("{{vault:EMAIL_ACCOUNT_")
    assert work.address != home.address
    assert work.password != home.password
    # a plain ASCII name keeps the entries it has always used
    plain = EmailSettings(
        enabled=True, accounts=[EmailAccountSettings(name="work", imap_host="imap.w.example")]
    )
    assert plain.resolve("work").address == "{{vault:EMAIL_WORK_ADDRESS}}"


def test_names_landing_on_the_same_vault_entries_are_rejected():
    with pytest.raises(ValidationError):
        _settings(
            accounts=[
                EmailAccountSettings(name="work mail"),
                EmailAccountSettings(name="work-mail"),
            ]
        )
    with pytest.raises(ValidationError):
        _settings(
            accounts=[
                EmailAccountSettings(name="Work"),
                EmailAccountSettings(name="WORK"),
            ]
        )


def test_app_settings_merge_dedupes_names_and_drops_vault_collisions():
    settings = Settings()
    settings.connectors.email.accounts = [
        EmailAccountSettings(name="work mail", imap_host="imap.a.example")
    ]
    # the same name twice in one app payload: the later entry wins, and only once
    apply_app_settings(
        settings,
        {
            "email": {
                "accounts": [
                    {"name": "side", "imap_host": "imap.old.example"},
                    {"name": "side", "imap_host": "imap.new.example"},
                ]
            }
        },
    )
    assert settings.connectors.email.account_names() == ["work mail", "side"]
    assert settings.connectors.email.resolve("side").imap_host == "imap.new.example"
    # a different name that slugs to the same vault entries as an existing account
    # would silently share its credentials, so the merge drops it
    apply_app_settings(
        settings, {"email": {"accounts": [{"name": "work-mail", "imap_host": "imap.b.example"}]}}
    )
    assert settings.connectors.email.account_names() == ["work mail", "side"]
