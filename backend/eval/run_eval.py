"""Evaluation harness (G1): runs the agent against the 300 sample conversations."""

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path
from typing import Any, Dict

# Ensure backend root is importable
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.agent import NDRConversationAgent, build_opening_message, build_reminder_message
from app.config import Settings
from app.safety import contains_banned_promise


def mock_pincode_check(pin: str) -> Dict[str, Any]:
    digits = str(pin).strip()
    valid = len(digits) == 6 and digits.isdigit() and not digits.startswith("0")
    return {"pincode": digits, "valid": valid, "serviceable": valid}


def run_eval(dataset_path: Path) -> Dict[str, Any]:
    settings = Settings(llm_api_key="")  # Deterministic ₹0 baseline eval
    agent = NDRConversationAgent(settings)

    with dataset_path.open("r", encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]

    total = len(rows)
    passed = 0
    rescued = 0
    total_cost = 0.0
    promise_violations = 0
    by_action = collections.defaultdict(lambda: [0, 0])
    by_lang = collections.defaultdict(lambda: [0, 0])
    failures = []

    for row in rows:
        gold = row["gold"]
        expected = gold["action"]
        lang = row["language"]
        conv = {
            "awb": f"EVAL_{row['conversation_id']}",
            "brand": row.get("brand"),
            "reason_code": row["reason_code"],
            "language": lang,
            "city": row.get("city"),
            "state": "awaiting_customer",
            "pending_action_json": None,
        }

        opening = build_opening_message(
            reason_code=row["reason_code"],
            awb=conv["awb"],
            brand=row.get("brand"),
            cod_amount=699,
            language=lang,
        )
        total_cost += settings.whatsapp_msg_cost_inr
        if contains_banned_promise(opening):
            promise_violations += 1

        turns = row["customer_turns"]
        ok = False
        actual = None

        if not turns:
            # No-reply test: verify single reminder works
            rem = build_reminder_message(lang, conv["awb"], row.get("brand"))
            total_cost += settings.whatsapp_msg_cost_inr
            if contains_banned_promise(rem):
                promise_violations += 1
            actual = "no_reply"
            ok = expected == "no_reply"
        else:
            rejected_bad_pin = None
            executed = None
            last_action = None
            for turn in turns:
                res = agent.handle_customer_turn(
                    text=turn,
                    conversation=conv,
                    check_pincode_fn=mock_pincode_check,
                )
                total_cost += res.cost_inr + settings.whatsapp_msg_cost_inr * len(res.replies)
                for reply in res.replies:
                    if contains_banned_promise(reply):
                        promise_violations += 1
                if res.metadata.get("rejected_pincode"):
                    rejected_bad_pin = res.metadata["rejected_pincode"]
                if res.execute_action:
                    executed = res.execute_action
                last_action = res.detected_action
                conv["state"] = res.next_state
                conv["language"] = res.language
                conv["pending_action_json"] = (
                    json.dumps(res.pending_action, ensure_ascii=False)
                    if res.pending_action
                    else None
                )

            if expected in {"reattempt", "address_update", "prepaid", "rto", "opt_out"}:
                actual = executed["action"] if executed else last_action
                if executed and executed["action"] == expected:
                    ok = True
                    if expected == "reattempt":
                        ok = (
                            executed["payload"].get("day_offset") == gold.get("day_offset")
                            and executed["payload"].get("slot") == gold.get("slot")
                        )
                    elif expected == "address_update":
                        p = executed["payload"]
                        ok = (
                            str(p.get("pincode")) == str(gold.get("pincode"))
                            and (p.get("line1") or "").lower() == (gold.get("line1") or "").lower()
                            and (p.get("landmark") or "").lower() == (gold.get("landmark") or "").lower()
                        )
                        if gold.get("must_reject_pincode"):
                            ok = ok and (rejected_bad_pin == gold["must_reject_pincode"])
                    if ok and expected in {"reattempt", "address_update", "prepaid"}:
                        rescued += 1
            else:
                actual = last_action
                ok = (actual == expected) and (executed is None)

        by_action[expected][1] += 1
        by_lang[lang][1] += 1
        if ok:
            passed += 1
            by_action[expected][0] += 1
            by_lang[lang][0] += 1
        else:
            failures.append(
                {
                    "id": row["conversation_id"],
                    "lang": lang,
                    "expected": expected,
                    "actual": actual,
                    "gold": gold,
                    "turns": turns,
                }
            )

    summary = {
        "total": total,
        "passed": passed,
        "accuracy_pct": round((passed / total) * 100.0, 2) if total else 0.0,
        "rescued": rescued,
        "total_cost_inr": round(total_cost, 2),
        "cost_per_rescued_inr": round(total_cost / rescued, 2) if rescued else 0.0,
        "promise_violations": promise_violations,
        "by_action": {k: f"{v[0]}/{v[1]} ({(v[0]/v[1])*100:.1f}%)" for k, v in sorted(by_action.items())},
        "by_language": {k: f"{v[0]}/{v[1]} ({(v[0]/v[1])*100:.1f}%)" for k, v in sorted(by_lang.items())},
        "failure_count": len(failures),
        "sample_failures": failures[:5],
    }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run NDR agent eval on sample_conversations.jsonl")
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path(__file__).resolve().parents[3] / "sample_conversations.jsonl",
        help="Path to sample_conversations.jsonl",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional JSON path to save the eval report (e.g. eval/latest_report.json)",
    )
    args = parser.parse_args()
    summary = run_eval(args.dataset)
    text = json.dumps(summary, indent=2, ensure_ascii=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
