from dataclasses import replace
from types import SimpleNamespace
import json
import pytest

from assistant.config import validate_settings
from assistant.delivery import telegram_out
from assistant.telegram.inbound import TelegramInbound
from assistant.queue import ActionQueue
from conftest import make_settings


@pytest.mark.parametrize("field,value", [
    ("batch_max_images", 0), ("image_jpeg_quality", 101),
    ("telegram_max_chars", 4097), ("llm_timeout_seconds", 0),
    ("image_max_edge", -1), ("memory_retention_days", -1),
    ("log_level", "INVALID"),
])
def test_invalid_settings(tmp_path, field, value):
    with pytest.raises(ValueError):
        validate_settings(make_settings(tmp_path, **{field: value}))


def test_valid_defaults_and_negative_monitor_coordinates(tmp_path):
    settings = make_settings(tmp_path)
    settings.region = replace(settings.region, left=-200)
    validate_settings(settings)
    settings.region = replace(settings.region, width=0)
    with pytest.raises(ValueError, match="CAPTURE_WIDTH"):
        validate_settings(settings)


class Response:
    def __init__(self, payload):
        self.payload = payload
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self):
        return json.dumps(self.payload).encode()


def test_outbound_error_does_not_expose_response(monkeypatch):
    token = "test-secret-token"
    monkeypatch.setattr(telegram_out.urllib.request, "urlopen",
                        lambda *a, **k: Response({"ok": False, "detail": token}))
    with pytest.raises(RuntimeError) as error:
        telegram_out.send_telegram(bot_token=token, chat_id="1", body="Example")
    assert token not in str(error.value)


def test_inbound_error_does_not_expose_response(monkeypatch):
    token = "test-secret-token"
    from assistant.telegram import inbound
    monkeypatch.setattr(inbound.urllib.request, "urlopen",
                        lambda *a, **k: Response({"ok": False, "detail": token}))
    receiver = TelegramInbound(queue=ActionQueue(), bot_token=token, chat_id="1")
    with pytest.raises(RuntimeError) as error:
        receiver._poll_once()
    assert token not in str(error.value)


def test_empty_and_invalid_outbound_messages(monkeypatch):
    def forbidden(*a, **k):
        pytest.fail("Network must not be called")
    monkeypatch.setattr(telegram_out.urllib.request, "urlopen", forbidden)
    assert telegram_out.send_telegram(bot_token="test", chat_id="1", body=" ") is None
    with pytest.raises(ValueError):
        telegram_out.send_telegram(bot_token="test", chat_id="1", body="A", max_chars=2)
