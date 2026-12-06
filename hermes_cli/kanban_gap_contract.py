"""Capability-gap contract. No transport, credentials, scheduling or ambient authority.

Ported from the accepted agent-settings capability_gap.py (SHA256
c18e48c1b1c78d8f6b0a32425351ba9c0146dceb8cabf595ddb2c7fcf493c370).
Schema compatibility is capability-gap/v1; authoring source now lives in-tree.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math

KINDS = frozenset({"missing_tool", "missing_integration_session", "role_permission",
                   "policy_prohibition", "user_consent", "transient_failure", "resource_pressure"})
STATES = frozenset({"detected", "routed", "accepted", "resolving", "verification_pending",
                    "resolved", "awaiting_user", "denied", "deferred_resource", "unknown_outcome"})
REQUIRED = ("original_task", "original_run", "manager", "operation", "resource", "arguments",
            "identity", "channel", "gap", "evidence", "discovery_attempted", "authority_limits",
            "smallest_remedy", "resume_condition", "review_point")


def canonical_json(value):
    """Strict JSON identity: bool/int/float and nested types remain distinct."""
    def check(item):
        kind = type(item)
        if item is None or kind in (str, bool, int):
            return
        if kind is float and math.isfinite(item):
            return
        if kind is list:
            for member in item:
                check(member)
            return
        if kind is dict and all(type(key) is str for key in item):
            for member in item.values():
                check(member)
            return
        raise ValueError("unsupported-or-nonfinite-json-type")
    check(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def same_json(left, right):
    return canonical_json(left) == canonical_json(right)


def digest(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def operation_correlation(record):
    """One-shot original operation across ALL runs/gap types of the task."""
    return {key: record[key] for key in ("original_task", "operation", "resource",
                                        "arguments", "identity", "channel")}


def binding(record):
    return {key: record[key] for key in ("original_task", "original_run", "operation", "resource",
                                        "arguments", "identity", "channel")}


def dedup_key(record):
    return digest([record[key] for key in ("original_task", "resource", "operation", "gap")])


def heavy_allowed(percent):
    return type(percent) in (int, float) and math.isfinite(percent) and 0 <= percent < 90


def new_record(spec, now):
    for key in REQUIRED:
        if key not in spec or spec[key] is None or spec[key] == "":
            raise ValueError("missing-field:" + key)
    if spec["gap"] not in KINDS:
        raise ValueError("invalid-gap")
    if not isinstance(spec["arguments"], dict):
        raise ValueError("arguments-must-be-object")
    record = {key: copy.deepcopy(spec[key]) for key in REQUIRED}
    record.update(schema="capability-gap/v1", key=dedup_key(spec), state="detected", version=0,
                  detected_at=now, updated_at=now, resolver=None, acceptance=None,
                  routing_history=[], decisions=[], used_decisions=[], resolution_proof=None,
                  execution={"state": "not_started"})
    return validate(record)


def validate(record):
    canonical_json(record)
    if type(record) is not dict:
        raise ValueError("invalid-record")
    if record.get("schema") != "capability-gap/v1" or record.get("state") not in STATES:
        raise ValueError("invalid-record")
    for key in REQUIRED:
        if key not in record or record[key] is None or record[key] == "":
            raise ValueError("missing-field:" + key)
    text_fields = ("original_task", "manager", "operation", "resource", "identity", "channel",
                   "evidence", "authority_limits", "smallest_remedy", "resume_condition", "review_point")
    if any(not isinstance(record[key], str) or not record[key].strip() for key in text_fields):
        raise ValueError("invalid-text-field")
    if type(record["original_run"]) is not int or record["original_run"] <= 0:
        raise ValueError("invalid-original-run")
    if (not isinstance(record["arguments"], dict)
            or not isinstance(record["discovery_attempted"], list)
            or not record["discovery_attempted"]
            or any(not isinstance(item, str) or not item for item in record["discovery_attempted"])):
        raise ValueError("invalid-arguments-or-discovery")
    if record["gap"] not in KINDS or record["key"] != dedup_key(record):
        raise ValueError("invalid-key-or-gap")
    if any(type(record[key]) not in (int, float) or not math.isfinite(record[key])
           for key in ("detected_at", "updated_at")):
        raise ValueError("invalid-timestamp")
    if record["updated_at"] < record["detected_at"]:
        raise ValueError("timestamp-before-detection")
    if type(record["version"]) is not int or record["version"] < 0:
        raise ValueError("invalid-version")
    if record["state"] in {"accepted", "resolving", "verification_pending", "resolved"}:
        if not record["acceptance"] or record["acceptance"]["owner"] != record["resolver"]:
            raise ValueError("explicit-acceptance-required")
    if record["state"] == "resolved" and not record["resolution_proof"]:
        raise ValueError("original-operation-proof-required")
    return record


def transition(source, event, actor, now, **data):
    """Internal state machine: actor is not an authentication mechanism."""
    record = copy.deepcopy(validate(source))
    state = record["state"]
    manager = actor == record["manager"]
    resolver = actor == record["resolver"]
    if event == "route":
        if not manager or state not in {"detected", "routed", "accepted", "denied", "awaiting_user"}:
            raise ValueError("route-not-authorized")
        owner = data["owner"]
        if not isinstance(owner, str) or not owner:
            raise ValueError("resolver-required")
        history = record["routing_history"]
        loop = owner in [item["to"] for item in history] or len(history) >= 4
        record["routing_history"].append({"from": actor, "to": owner, "at": now})
        record.update(resolver=record["manager"] if loop else owner, acceptance=None,
                      state="detected" if loop else "routed")
        if loop:
            record["decisions"].append({"reason": "routing-loop-or-hop-limit", "at": now})
    elif event == "accept":
        if state != "routed" or not resolver or data.get("explicit") is not True:
            raise ValueError("explicit-routed-owner-acceptance-required")
        record.update(state="accepted", acceptance={"owner": actor, "at": now})
    elif event == "resolve_start":
        if state != "accepted" or not resolver:
            raise ValueError("accepted-resolver-required")
        record["state"] = "resolving"
    elif event == "verification":
        if state != "resolving" or not resolver:
            raise ValueError("resolving-owner-required")
        record["state"] = "verification_pending"
    elif event in {"deny", "await_user", "defer_resource"}:
        if state == "resolved" or not (manager or resolver) or not data.get("reason"):
            raise ValueError("decision-owner-and-reason-required")
        record["state"] = {"deny": "denied", "await_user": "awaiting_user",
                           "defer_resource": "deferred_resource"}[event]
        record["decisions"].append({"actor": actor, "reason": data["reason"], "at": now})
    elif event == "reevaluate":
        if not manager or state not in {"deferred_resource", "awaiting_user", "denied"}:
            raise ValueError("manager-reevaluation-required")
        record.update(state="detected", acceptance=None, resolver=None)
    else:
        raise ValueError("unsupported-event")
    record.update(version=record["version"] + 1, updated_at=now)
    return validate(record)


def check_decision(record, decision, now, verify_authority):
    """Contract only: never expose the verifier as an agent-supplied callback."""
    try:
        canonical_json(decision)
    except ValueError as error:
        raise ValueError("decision-json-invalid:" + str(error)) from error
    if type(decision) is not dict:
        raise ValueError("decision-json-object-required")
    if record["gap"] == "policy_prohibition":
        raise ValueError("policy-prohibition-no-resume")
    if (not same_json(decision.get("binding"), binding(record))
            or decision.get("reviewer") != record["manager"]
            or decision.get("decision") != "allow" or not isinstance(decision.get("id"), str)
            or not decision["id"]):
        raise ValueError("decision-scope-or-reviewer-mismatch")
    if not (type(decision.get("issued_at")) in (int, float)
            and type(decision.get("expires_at")) in (int, float)
            and math.isfinite(decision["issued_at"]) and math.isfinite(decision["expires_at"])
            and decision["issued_at"] <= now < decision["expires_at"]):
        raise ValueError("decision-expired-or-future")
    if decision["id"] in record["used_decisions"]:
        raise ValueError("decision-replayed")
    if verify_authority(copy.deepcopy(record), copy.deepcopy(decision)) is not True:
        raise ValueError("native-authority-not-verified")
