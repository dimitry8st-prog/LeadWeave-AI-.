"""Loopback SMTP transport for the isolated Email pilot."""

import json
import smtplib
from email.headerregistry import Address
from email.message import EmailMessage
from ipaddress import ip_address
from pathlib import Path


def test_address(value):
    if not isinstance(value, str) or not value.isascii():
        raise ValueError("An ASCII test mailbox is required")
    address = Address(addr_spec=value)
    if not address.username or not address.domain.lower().endswith(".test"):
        raise ValueError("SMTP pilot accepts only .test addresses")
    return address.addr_spec


def read_config(path, lead_ids):
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(config, dict) or set(config) != {"host", "port", "sender", "recipients"}:
        raise ValueError("SMTP config needs host, port, sender and recipients")
    host = config["host"]
    port = config["port"]
    recipients = config["recipients"]
    if not isinstance(host, str) or not ip_address(host).is_loopback:
        raise ValueError("SMTP pilot requires a numeric loopback address")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("SMTP port must be between 1 and 65535")
    if not isinstance(recipients, dict) or set(recipients) != set(lead_ids):
        raise ValueError("Provide one test mailbox for every approved lead and no others")
    mailbox_map = {lead_id: test_address(address) for lead_id, address in recipients.items()}
    if len({address.casefold() for address in mailbox_map.values()}) != len(mailbox_map):
        raise ValueError("Each approved lead needs a different test mailbox")
    return {"host": host, "port": port, "sender": test_address(config["sender"]),
            "recipients": mailbox_map}


def submit(config, crm_id, step, body, message_id, thread_root):
    """Report only SMTP acceptance, an explicit rejection or an uncertain outcome."""
    message = EmailMessage()
    message["From"] = config["sender"]
    message["To"] = config["recipients"][crm_id]
    message["Subject"] = f"LeadWeave test step {step}"
    message["Message-ID"] = message_id
    if thread_root:
        message["In-Reply-To"] = thread_root
        message["References"] = thread_root
    message.set_content(body)
    client = None
    try:
        client = smtplib.SMTP(config["host"], config["port"], timeout=5)
        client.send_message(message)
    except smtplib.SMTPRecipientsRefused:
        return "rejected", "recipient_refused"
    except smtplib.SMTPResponseException as error:
        return "rejected", f"smtp_{error.smtp_code}"
    except (OSError, smtplib.SMTPException):
        return "unknown", "smtp_outcome_unknown"
    finally:
        if client is not None:
            client.close()
    return "accepted", "smtp_accepted"
