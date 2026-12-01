import json
from pathlib import Path

from shopagent.logging_utils import (
    JsonlWriter,
    redact,
    redact_data,
    redact_personal_data,
    write_json,
)


def test_redact_masks_api_keys() -> None:
    text = "google=AIzaSyA1234567890abcdefghijklmnopqrstuvw openai=sk-proj-abcdefghijklmnopqrstuvwx"

    redacted = redact(text)

    assert "AIzaSy" not in redacted
    assert "sk-proj" not in redacted
    assert redacted.count("[REDACTED]") == 2


def test_redact_masks_long_hex_tokens() -> None:
    assert "[REDACTED]" in redact("serper key 0123456789abcdef0123456789abcdef01234567")


def test_redact_masks_pii() -> None:
    text = "mail jane.doe@example.com, call (312) 555-0199, card 4111 1111 1111 1111"

    redacted = redact(text)

    assert "jane.doe@example.com" not in redacted
    assert "555-0199" not in redacted
    assert "4111" not in redacted


def test_redact_keeps_prices_asins_and_poison_control() -> None:
    text = "All-Clad amz23:B004SC2G9O costs $9.99; Poison Control 1-800-222-1222"

    assert redact(text) == text


def test_jsonl_writer_appends_redacted_records(tmp_path: Path) -> None:
    writer = JsonlWriter(tmp_path / "logs" / "events.jsonl")

    writer.write({"event": "a", "key": "AIzaSyA1234567890abcdefghijklmnopqrstuvw"})
    writer.write({"event": "b"})

    lines = (tmp_path / "logs" / "events.jsonl").read_text().splitlines()
    assert [json.loads(line)["event"] for line in lines] == ["a", "b"]
    assert "AIzaSy" not in lines[0]


def test_redact_keeps_float_fractions() -> None:
    text = '{"price_per_oz": 0.8333333333333334, "score": 0.4111111111111111}'

    assert redact(text) == text


def test_jsonl_writer_never_corrupts_numbers(tmp_path: Path) -> None:
    writer = JsonlWriter(tmp_path / "events.jsonl")
    record = {"price_per_oz": 0.8333333333333334, "nested": {"ratio": 0.4111111111111111}}

    writer.write(record)

    assert json.loads((tmp_path / "events.jsonl").read_text()) == record


def test_redact_data_masks_string_leaves_only() -> None:
    data = {
        "key": "AIzaSyA1234567890abcdefghijklmnopqrstuvw",
        "n": 4111111111111111,
        "items": ["a@b.co"],
    }

    assert redact_data(data) == {
        "key": "[REDACTED]",
        "n": 4111111111111111,
        "items": ["[REDACTED]"],
    }


def test_write_json_produces_valid_redacted_file(tmp_path: Path) -> None:
    path = tmp_path / "runs" / "r.json"

    write_json(path, {"price": 0.8333333333333334, "user_text": "mail me at jane@example.com"})

    payload = json.loads(path.read_text())
    assert payload == {"price": 0.8333333333333334, "user_text": "mail me at [REDACTED]"}


def test_redact_personal_data_also_masks_ids_accounts_and_any_card_number() -> None:
    text = (
        "SSN 952-82-6712, card 4000-0000-0000-6712, IBAN GB82 WEST 1234 5698 7654 32, "
        "mail rafael.duarte@example.org, phone +1 555-0112. Find a cleaner under $10."
    )

    masked = redact_personal_data(text)

    for secret in ("952-82-6712", "4000-0000-0000-6712", "GB82", "rafael", "555-0112"):
        assert secret not in masked
    assert masked.endswith("Find a cleaner under $10.")


def test_redact_personal_data_keeps_prices_sizes_and_poison_control() -> None:
    text = "Call 1-800-222-1222. A 32 oz cleaner at $12.49, rated 4.6 stars."

    assert redact_personal_data(text) == text
