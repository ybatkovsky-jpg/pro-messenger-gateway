import logging
import secrets
import httpx
from backend.connectors.telegram import TelegramClient

def test_token_redaction(caplog):
    token="123:"+secrets.token_hex(16)
    def handler(request):
        raise httpx.ReadTimeout(str(request.url),request=request)
    client=TelegramClient(httpx.MockTransport(handler))
    with caplog.at_level(logging.DEBUG):
        result=client.send_message(token,"123","hello")
    assert result.outcome=="uncertain"
    assert token not in repr(client)+repr(result)+caplog.text

def test_malformed_success():
    client=TelegramClient(httpx.MockTransport(lambda request:httpx.Response(200,json={"ok":True})))
    assert client.send_message("123:"+secrets.token_hex(16),"123","hello").outcome=="uncertain"


def test_malformed_rate_limit():
    client=TelegramClient(httpx.MockTransport(lambda request:httpx.Response(429,content=b"not json")))
    assert client.send_message("123:"+secrets.token_hex(16),"123","hello").outcome=="uncertain"

def test_out_of_range_retry_after():
    for delay in (-1,86401):
        client=TelegramClient(httpx.MockTransport(lambda request:httpx.Response(429,json={"parameters":{"retry_after":delay}})))
        assert client.send_message("123:"+secrets.token_hex(16),"123","hello").outcome=="uncertain"
