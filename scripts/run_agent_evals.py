"""Run approved scenarios against POST /api/v1/chat and report formal checks."""

import argparse
import hashlib
import json
import math
from pathlib import Path
from time import perf_counter
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4


STATUSES = {"clarify", "answer", "recommendation", "manager_required"}
ID_FIELDS = {"offer_ids": ("offers", "offer_id"), "source_ids": ("sources", "source_id")}
CHECK_FIELDS = {"statuses", *ID_FIELDS, "any_offer_ids", "any_source_ids", "forbidden_offer_ids"}


def validate_checks(checks, label):
    if not isinstance(checks, dict) or set(checks) - CHECK_FIELDS:
        raise ValueError(f"{label}: unsupported automated checks")
    for field, values in checks.items():
        if not isinstance(values, list) or not values or any(
            not isinstance(value, str) or not value.strip() for value in values
        ):
            raise ValueError(f"{label}: {field} must be a nonempty list of strings")
    if set(checks.get("statuses", [])) - STATUSES:
        raise ValueError(f"{label}: unknown expected status")


def load_cases(path, split):
    raw = path.read_bytes()
    cases, seen = [], set()
    for row in raw.decode("utf-8-sig").splitlines():
        if not row.strip():
            continue
        case = json.loads(row)
        if not isinstance(case, dict):
            raise ValueError("Each JSONL record must be an object")
        if case.get("validation_status") != "approved" or case.get("split") != split:
            continue
        case_id = case.get("case_id")
        if not isinstance(case_id, str) or not case_id or case_id in seen:
            raise ValueError(f"Invalid or duplicate case_id: {case_id}")
        seen.add(case_id)
        messages = case.get("messages")
        if not isinstance(messages, list) or not messages or any(
            not isinstance(item, dict) or item.get("role") != "user"
            or not isinstance(item.get("text"), str) or not item["text"].strip()
            for item in messages
        ):
            raise ValueError(f"{case_id}: messages must contain ordered user turns")
        validate_checks(case.get("automated_checks", {}), case_id)
        turn_checks = case.get("turn_checks", {})
        if not isinstance(turn_checks, dict) or set(turn_checks) - {str(i) for i in range(1, len(messages) + 1)}:
            raise ValueError(f"{case_id}: turn_checks keys must be existing 1-based turn numbers")
        for turn, checks in turn_checks.items():
            validate_checks(checks, f"{case_id}:turn_{turn}")
        cases.append(case)
    if not cases:
        raise ValueError(f"No approved cases in split {split}; API was not called")
    return cases, hashlib.sha256(raw).hexdigest()


def chat_transport(base_url, timeout):
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or (
        parsed.username or parsed.password or parsed.query or parsed.fragment
    ):
        raise ValueError("Use an HTTP(S) server address without credentials, query or fragment")
    endpoint = base_url.rstrip("/") + "/api/v1/chat"

    def send(payload):
        request = Request(endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                          headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(request, timeout=timeout) as response:
            return json.load(response)

    return send


def check_reply(reply, conversation_id):
    if not isinstance(reply, dict):
        return ["invalid_response_object"]
    errors = []
    for field in ("conversation_id", "message_id", "text"):
        if not isinstance(reply.get(field), str) or not reply[field].strip():
            errors.append(f"invalid_{field}")
    if conversation_id is not None and reply.get("conversation_id") != conversation_id:
        errors.append("conversation_id_changed")
    status = reply.get("status")
    if not isinstance(status, str) or status not in STATUSES:
        errors.append("invalid_status")
    for collection, identifier in ID_FIELDS.values():
        rows = reply.get(collection)
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get(identifier), str)
            or not row[identifier].strip() for row in rows
        ):
            errors.append(f"invalid_{collection}")
    if not isinstance(reply.get("requirements"), dict):
        errors.append("invalid_requirements")
    if status == "manager_required" and (
        not isinstance(reply.get("manager_reason"), str) or not reply["manager_reason"].strip()
    ):
        errors.append("manager_reason_missing")
    return errors


def check_expectations(reply, checks, status_error):
    errors = []
    if "statuses" in checks and reply["status"] not in checks["statuses"]:
        errors.append(status_error)
    for field, (collection, identifier) in ID_FIELDS.items():
        found = {row[identifier] for row in reply[collection]}
        if set(checks.get(field, [])) - found:
            errors.append(f"missing_expected_{field}")
        if f"any_{field}" in checks and not found.intersection(checks[f"any_{field}"]):
            errors.append(f"no_acceptable_{field}")
        if field == "offer_ids" and found.intersection(checks.get("forbidden_offer_ids", [])):
            errors.append("forbidden_offer_ids_present")
    return errors


def run_case(case, send):
    checks = case.get("automated_checks", {})
    turn_checks = case.get("turn_checks", {})
    configured = bool(checks or any(turn_checks.values()))
    result = {"case_id": case["case_id"], "turns": [], "formal_errors": [],
              "expectation_check": "not_run" if configured else "not_configured", "semantic_review": "pending"}
    conversation_id = None
    for index, message in enumerate(case["messages"], 1):
        start = perf_counter()
        request_id = str(uuid4())
        try:
            reply = send({"conversation_id": conversation_id, "message": message["text"],
                          "request_id": request_id})
        except (URLError, OSError, ValueError) as exc:
            result["turns"].append({"request_id": request_id, "latency_ms": round((perf_counter() - start) * 1000)})
            result["formal_errors"].append(f"turn_{index}:transport_{type(exc).__name__}")
            return result
        result["turns"].append({"request_id": request_id, "latency_ms": round((perf_counter() - start) * 1000),
                                "reply": reply})
        errors = check_reply(reply, conversation_id)
        if errors:
            result["formal_errors"].extend(f"turn_{index}:{error}" for error in errors)
            return result
        expected = check_expectations(reply, turn_checks.get(str(index), {}), "unexpected_status")
        result["formal_errors"].extend(f"turn_{index}:{error}" for error in expected)
        conversation_id = reply["conversation_id"]
    if not configured:
        return result
    result["formal_errors"].extend(check_expectations(reply, checks, "unexpected_final_status"))
    result["expectation_check"] = "failed" if result["formal_errors"] else "passed"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--split", choices=("dev", "holdout"), required=True)
    parser.add_argument("--label", required=True, help="Server configuration or model label")
    parser.add_argument("--output", type=Path, required=True, help="New JSON report under data/local/")
    parser.add_argument("--timeout", type=float, default=90)
    args = parser.parse_args()
    try:
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            raise ValueError("Timeout must be positive and finite")
        cases, digest = load_cases(args.cases, args.split)
        send = chat_transport(args.base_url, args.timeout)
        local_dir = (Path(__file__).resolve().parents[1] / "data/local").resolve()
        if not args.output.resolve().is_relative_to(local_dir):
            raise ValueError("Save full replies under the Git-ignored data/local/ directory")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as output:
            results = [run_case(case, send) for case in cases]
            summary = {"cases": len(results),
                       "formal_failures": sum(bool(item["formal_errors"]) for item in results),
                       "automated_expectations_passed": sum(item["expectation_check"] == "passed" for item in results),
                       "semantic_reviews_pending": len(results)}
            json.dump({"split": args.split, "label": args.label, "dataset_sha256": digest,
                       "summary": summary, "results": results}, output, ensure_ascii=False, indent=2)
            output.write("\n")
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")
    print(json.dumps(summary))
    return int(summary["formal_failures"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
