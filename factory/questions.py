"""Human-in-the-loop questions: create, wait, answer, time out, or decide automatically at the limit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .recorder import now_iso

FALLBACK_RECOMMENDATION = "Choose the simplest reasonable option"


def ask(state, cfg, stage, data):
    """Record a question. Returns (question, must_wait). must_wait is False when the limit forced a decision."""
    count = len(state["questions"]) + 1
    options = [str(o) for o in (data.get("options") or [])][:4]
    recommended = str(data.get("recommended") or (options[0] if options else FALLBACK_RECOMMENDATION))
    question = {
        "id": f"{state['run_id']}-q{count}",
        "stage": stage,
        "key": str(data.get("key") or ""),
        "question": str(data.get("question") or "Decision needed"),
        "why": str(data.get("why") or ""),
        "options": options,
        "recommended": recommended,
        "status": "pending",
        "gate": bool(data.get("gate")),
        "answer": None,
        "decided_by": None,
        "created_at": now_iso(),
        "decided_at": None,
    }
    state["questions"].append(question)
    limit = int(cfg["human"]["max_questions_per_run"])
    # Gates are approvals: they are never decided by the limit or by a timeout.
    if count > limit and not question["gate"]:
        decide(state, question, recommended, "limit")
        return question, False
    return question, True


def decide(state, question, answer, decided_by):
    question["answer"] = answer
    question["decided_by"] = decided_by
    question["decided_at"] = now_iso()
    question["status"] = "answered" if decided_by == "human" else "auto_decided"
    state["answers"].append({
        "question_id": question["id"],
        "key": question["key"],
        "question": question["question"],
        "answer": answer,
        "decided_by": decided_by,
    })
    if decided_by != "human":
        state["auto_decided"].append({
            "question_id": question["id"],
            "question": question["question"],
            "answer": answer,
            "decided_by": decided_by,
            "why": question["why"],
        })
        state["assumptions"].append(
            f"Decided without a human ({decided_by}): {question['question']} -> {answer}. "
            f"Matters because: {question['why'] or 'not stated'}"
        )


def find_question(state, question_id):
    return next((q for q in state["questions"] if q["id"] == question_id), None)


def pending(state):
    return [q for q in state["questions"] if q["status"] == "pending"]


def answer_question(state, question_id, text):
    question = find_question(state, question_id)
    if question is None:
        raise KeyError(question_id)
    if question["status"] != "pending":
        raise ValueError("question has already been decided")
    decide(state, question, text, "human")
    return question


def expire(state, cfg, now=None):
    """Apply the recommended option to pending questions older than human.timeout_minutes. Returns decided questions."""
    minutes = float(cfg["human"].get("timeout_minutes") or 0)
    if minutes <= 0:
        return []
    now = now or datetime.now(UTC)
    decided = []
    for question in pending(state):
        if question.get("gate"):
            continue
        created = datetime.fromisoformat(question["created_at"])
        if now - created >= timedelta(minutes=minutes):
            decide(state, question, question["recommended"], "timeout")
            decided.append(question)
    return decided
