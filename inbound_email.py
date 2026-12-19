"""Read a local RFC 5322 fixture and identify the simulated campaign reply."""

from email import policy
from email.parser import BytesParser
from pathlib import Path


MAX_EML_BYTES = 256_000


def load_reply(path):
    with Path(path).open("rb") as f:
        payload = f.read(MAX_EML_BYTES + 1)
    if len(payload) > MAX_EML_BYTES:
        raise ValueError("Test reply exceeds the allowed size")
    message = BytesParser(policy=policy.default).parsebytes(payload)
    required = ("from", "to", "message-id", "in-reply-to")
    if any(len(message.get_all(name, [])) != 1 for name in required):
        raise ValueError("Test reply must have one From, To, Message-ID and In-Reply-To")
    if len(message["from"].addresses) != 1 or len(message["to"].addresses) != 1:
        raise ValueError("Test reply needs exactly one sender and one recipient")
    event_id = str(message["message-id"]).strip()
    parent_id = str(message["in-reply-to"]).strip()
    for value in (event_id, parent_id):
        if not (value.startswith("<") and value.endswith(">") and "@" in value
                and len(value) <= 255 and not any(c.isspace() for c in value)):
            raise ValueError("Invalid Message-ID or In-Reply-To")
    return (event_id, parent_id,
            message["from"].addresses[0].addr_spec, message["to"].addresses[0].addr_spec)
