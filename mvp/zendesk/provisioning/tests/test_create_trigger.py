"""Tests del JSON de los triggers (sin red)."""

import json

from create_ia_trigger import build_ia_trigger_definition
from create_trigger import (
    SOLVED_CONDITION,
    build_trigger_definition,
    build_webhook_payload,
)

WEBHOOK_ID = "01ABCDEF"
ORDER_FIELD_ID = "12345"


def test_trigger_has_exactly_the_solved_condition():
    """Condicion canonica EXACTA: value/solved (changed_to NO existe para status)."""
    definition = build_trigger_definition(WEBHOOK_ID, ORDER_FIELD_ID)
    all_conditions = definition["trigger"]["conditions"]["all"]

    assert {"field": "status", "operator": "value", "value": "solved"} in all_conditions
    # Y exactamente una condicion de status (sin duplicados ni variantes).
    status_conditions = [c for c in all_conditions if c["field"] == "status"]
    assert status_conditions == [SOLVED_CONDITION]


def test_trigger_has_anti_loop_tag_guard():
    definition = build_trigger_definition(WEBHOOK_ID, ORDER_FIELD_ID)
    all_conditions = definition["trigger"]["conditions"]["all"]

    assert {
        "field": "current_tags",
        "operator": "not_includes",
        "value": "confirmacion_enviada",
    } in all_conditions


def test_trigger_action_targets_webhook_with_canonical_payload():
    definition = build_trigger_definition(WEBHOOK_ID, ORDER_FIELD_ID)
    actions = definition["trigger"]["actions"]

    assert len(actions) == 1
    action = actions[0]
    assert action["field"] == "notification_webhook"

    webhook_id, payload_json = action["value"]
    assert webhook_id == WEBHOOK_ID

    payload = json.loads(payload_json)
    assert payload == {
        "ticket_id": "{{ticket.id}}",
        "customer_email": "{{ticket.requester.email}}",
        "order_id": "{{ticket.ticket_field_12345}}",
        "status": "{{ticket.status}}",
        "subject": "{{ticket.title}}",
    }


def test_webhook_payload_is_valid_json_with_canonical_keys():
    payload = json.loads(build_webhook_payload(ORDER_FIELD_ID))
    assert list(payload.keys()) == [
        "ticket_id",
        "customer_email",
        "order_id",
        "status",
        "subject",
    ]


def test_ia_trigger_fires_only_on_ticket_creation():
    definition = build_ia_trigger_definition(WEBHOOK_ID, ORDER_FIELD_ID)
    conditions = definition["trigger"]["conditions"]

    assert {"field": "update_type", "operator": "is", "value": "Create"} in conditions[
        "all"
    ]
    assert {
        "field": "current_tags",
        "operator": "not_includes",
        "value": "ia_respondido",
    } in conditions["all"]


def test_ia_trigger_matches_keyword_in_subject_or_first_comment():
    definition = build_ia_trigger_definition(WEBHOOK_ID, ORDER_FIELD_ID)
    any_conditions = definition["trigger"]["conditions"]["any"]

    assert {
        "field": "subject_includes_word",
        "operator": "includes",
        "value": "pedido",
    } in any_conditions
    assert {
        "field": "comment_includes_word",
        "operator": "includes",
        "value": "pedido",
    } in any_conditions


def test_ia_trigger_uses_same_canonical_payload():
    definition = build_ia_trigger_definition(WEBHOOK_ID, ORDER_FIELD_ID)
    _, payload_json = definition["trigger"]["actions"][0]["value"]
    payload = json.loads(payload_json)
    assert payload["order_id"] == "{{ticket.ticket_field_12345}}"
    assert payload["ticket_id"] == "{{ticket.id}}"
