import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid7

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from app.application.events.factory import EventFactory, message_event_for_recipient
from app.domain.aggregates.group_dialog import GroupDialog
from app.domain.aggregates.message import Message
from app.domain.aggregates.receipt_watermark import ReceiptWatermark
from app.domain.value_objects.client_message_id import ClientMessageId
from app.domain.value_objects.message_content import MessageContent
from app.domain.value_objects.message_position import MessagePosition

CONTRACTS = Path(__file__).resolve().parents[1]
EXAMPLES = CONTRACTS / "examples/messaging/receipt-watermark-advanced.v2"
EVENT = "receipt.watermark_advanced.v2"
OCCURRED_AT = datetime(2026, 11, 29, tzinfo=UTC)


@pytest.fixture
def receipt_validator():
    resources = [
        Resource.from_contents(json.loads(path.read_text(encoding="utf-8")))
        for path in CONTRACTS.rglob("*.schema.json")
    ]
    registry = Registry().with_resources((item.id(), item) for item in resources)
    schema = next(
        item.contents for item in resources if item.contents["title"] == EVENT
    )
    return Draft202012Validator(
        schema, registry=registry, format_checker=FormatChecker()
    )


@pytest.mark.parametrize("read", [False, True], ids=["delivered", "read"])
def test_group_receipt_outbox_matches_wire_contract(receipt_validator, read):
    author, reader, operation_id = uuid7(), uuid7(), uuid7()
    dialog = GroupDialog.create(
        owner_id=author, title="Group", initial_members=(reader,), now=OCCURRED_AT
    )
    message = Message.create(
        dialog_id=dialog.id,
        sender_id=author,
        client_message_id=ClientMessageId.generate(),
        content=MessageContent.from_text("receipt"),
        position=MessagePosition(dialog_id=dialog.id, value=1),
        now=OCCURRED_AT,
    )
    watermark = ReceiptWatermark.create_empty(
        dialog_id=dialog.id, user_id=reader, now=OCCURRED_AT
    )
    advance = watermark.advance_read if read else watermark.advance_delivered
    assert advance(actor_id=reader, dialog=dialog, through=message, now=OCCURRED_AT)
    template = EventFactory().create_group_receipt_watermark_advanced(
        watermark, correlation_id=operation_id
    )
    event = message_event_for_recipient(template, author)
    receipt_validator.validate(event.payload)
    assert event.payload["payload"]["readerId"] == str(reader)
    assert event.key == event.payload["payload"]["targetUserId"] == str(author)
    assert event.payload["eventId"] == str(event.id)
    assert event.payload["correlationId"] == str(operation_id)
    assert "causationId" not in event.payload
    assert message_event_for_recipient(template, author) == event


def test_group_receipt_examples(receipt_validator):
    valid = json.loads((EXAMPLES / "valid/read.json").read_text(encoding="utf-8"))
    invalid = json.loads(
        (EXAMPLES / "invalid/missing-reader.json").read_text(encoding="utf-8")
    )
    receipt_validator.validate(valid)
    assert not receipt_validator.is_valid(invalid)
