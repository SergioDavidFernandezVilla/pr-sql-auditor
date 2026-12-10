"""Fail closed if the corpus differs from the reviewed dataset."""

from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def frozen_dataset() -> tuple[bytes, str]:
    raw = (ROOT / "dataset.jsonl").read_bytes()
    digest = sha256(raw).hexdigest()
    if (ROOT / "dataset.sha256").read_text(encoding="ascii").split() != [digest, "dataset.jsonl"]:
        raise ValueError("The evaluation dataset does not match its frozen SHA-256")
    return raw, digest
