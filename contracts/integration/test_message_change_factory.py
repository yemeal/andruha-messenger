"""Validate Messages edit and delete envelopes against their published schemas."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid7

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from app.application.events.factory import EventFactory, message_event_for_recipient
from app.domain.aggregates.message import Message
from app.domain.value_objects.client_message_id import ClientMessageId
from app.domain.value_objects.message_content import MessageContent
from app.domain.value_objects.message_position import MessagePosition

CONTRACTS = Path(__file__).resolve().parents[1]
CREATED_AT = datetime(2026, 11, 28, tzinfo=UTC)


@pytest.mark.parametrize("action", ["edited", "deleted"])
def test_message_change_outbox_matches_wire_contract(action):
    schemas = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in CONTRACTS.rglob("*.schema.json")
    ]
    registry = Registry().with_resources(
        (schema["$id"], Resource.from_contents(schema)) for schema in schemas
    )
    dialog, author, recipient = uuid7(), uuid7(), uuid7()
    message = Message.create(
        dialog_id=dialog,
        sender_id=author,
        client_message_id=ClientMessageId.generate(),
        content=MessageContent.from_text("before"),
        position=MessagePosition(dialog_id=dialog, value=1),
        now=CREATED_AT,
    )
    changed_at = CREATED_AT + timedelta(seconds=1)
    if action == "edited":
        message.edit_text(actor_id=author, text="after", now=changed_at)
    else:
        message.delete(actor_id=author, group_owner_id=None, now=changed_at)

    template = EventFactory().create_message_change(
        message=message, target_user_id=author, correlation_id=uuid7()
    )
    event = message_event_for_recipient(template, recipient)
    schema = next(item for item in schemas if item.get("title") == event.type)
    Draft202012Validator(
        schema, registry=registry, format_checker=FormatChecker()
    ).validate(event.payload)
    assert event.type == f"message.{action}.v1"
    assert event.key == event.payload["payload"]["targetUserId"] == str(recipient)
    assert event.payload["eventId"] == str(event.id)
    assert message_event_for_recipient(template, recipient) == event
    assert "causationId" not in event.payload
