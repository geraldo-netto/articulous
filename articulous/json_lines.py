"""UTF-8 framing shared by disk-backed projection rows and their fingerprints."""
import json


def encode_line(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8")
