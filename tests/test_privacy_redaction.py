"""Taking private details out of text that goes to an AI."""

from __future__ import annotations

import pytest

from workbench.privacy import redact_text, scan_text_value


@pytest.mark.parametrize(
    "text",
    [
        "Fixed the login page; 12 tests pass (radio-tx).\n\n- see https://example.com/a?b=c",
        "a1b2c3d4e5 feat: add range test\n src/app.py | 12 +++---",
        "write to someone@example.com",
        "",
    ],
)
def test_ordinary_text_is_not_changed(text: str) -> None:
    assert redact_text(text) == text


def test_only_the_private_part_of_a_line_goes() -> None:
    assert redact_text('open "/Users/me/notes.md" now') == 'open "[removed]" now'
    assert redact_text("db at postgres://me:pw@db.test/x works") == "db at [removed]/x works"
    assert redact_text("host 10.0.0.4, then box.local") == "host [removed], then [removed]"


def test_a_private_key_goes_as_a_whole() -> None:
    begin, end = ("-----" + w + " RSA PRIVATE KEY-----" for w in ("BEGIN", "END"))
    key = f"{begin}\nMIIabc\nDEFghi\n"
    assert redact_text(f"before\n{key}{end}\nafter") == "before\n[removed]\nafter"
    assert redact_text(f"before\n{key}") == "before\n[removed]"  # cut off


# Made-up values, put together here so that secret scanners do not take them for real ones
HEX = "0123456789abcdef" * 2 + "01234567"
BASE64 = "Zm9vYmFy" + "YmF6cXV4" + "MTIzNDU2Nzg5MA"
AWS = "wJalrXUtn" + "FEMI/K7MDENG/" + "bPxRfiCY" + "z" * 10


@pytest.mark.parametrize(
    "line",
    [
        f"AWS_SECRET_ACCESS_KEY = '{AWS}'",
        f'token = "{HEX}"',
        f'api_key: "{BASE64}"',
        "password = correct-horse",
    ],
)
def test_secrets_found_by_the_plugins_go_too(line: str) -> None:
    value = line.split("= ")[-1].split(": ")[-1].strip("'\"")
    clean = redact_text(f"first\n{line}\nlast")
    assert value not in clean
    assert clean.startswith("first\n") and clean.endswith("\nlast")
    assert not [i for i in scan_text_value(clean, "x") if i.pattern_type != "password_assignment"]
