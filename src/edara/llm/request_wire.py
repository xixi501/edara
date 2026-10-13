"""Versioned HTTP JSON serialization; no change to decoded model input."""
import json

ASCII_JSON = 'ascii-json/v1'
UTF8_JSON = 'utf8-json/v1'


def encode_request_payload(payload, encoding=ASCII_JSON, *, canonical_order=False):
    if encoding not in {ASCII_JSON, UTF8_JSON}:
        raise ValueError('Unknown request wire encoding.')
    return json.dumps(payload, ensure_ascii=encoding == ASCII_JSON,
                      sort_keys=canonical_order).encode('utf-8')
