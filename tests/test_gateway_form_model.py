"""Gateway model extraction from form bodies (OpenAI audio uploads)."""
import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import swap_gateway as gw

BOUNDARY = "----farmtest"
MULTIPART = (
    f"--{BOUNDARY}\r\n"
    'Content-Disposition: form-data; name="model"\r\n\r\n'
    "qwen3-asr-1-7b-bf16\r\n"
    f"--{BOUNDARY}\r\n"
    'Content-Disposition: form-data; name="file"; filename="a.wav"\r\n'
    "Content-Type: audio/wav\r\n\r\n"
    "\x00\x01\x02\r\n"
    f"--{BOUNDARY}--\r\n"
).encode("latin-1")


def test_multipart_model_field():
    ct = f"multipart/form-data; boundary={BOUNDARY}"
    assert gw._form_model(MULTIPART, ct) == "qwen3-asr-1-7b-bf16"


def test_urlencoded_model_field():
    body = b"model=qwen3-asr-1-7b-bf16&language=en"
    assert gw._form_model(
        body, "application/x-www-form-urlencoded") == "qwen3-asr-1-7b-bf16"


def test_rewrite_multipart_model():
    out = gw._rewrite_form_model(MULTIPART, "replica-2")
    assert gw._form_model(
        out, f"multipart/form-data; boundary={BOUNDARY}") == "replica-2"
    assert b"qwen3-asr-1-7b-bf16" not in out
    assert b"\x00\x01\x02" in out


def test_non_form_body_yields_empty():
    assert gw._form_model(b'{"model":"x"}', "application/json") == ""
