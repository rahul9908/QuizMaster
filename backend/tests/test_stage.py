from app import worker
from app.main import quiz_out


def _row(status):
    keys = ("id", "title", "source_filename", "source_type", "status", "failure_code", "failure_reason",
            "question_count", "ai_mode", "created_at", "version", "last_regen_error", "hints_per_attempt",
            "owner_username", "duplicate_of", "regenerating")
    return {k: None for k in keys} | {"id": "q_x", "status": status, "source_type": "txt", "regenerating": 0}


def test_stage_only_while_processing():
    assert quiz_out(_row("processing"))["stage"] == "queued"  # no job picked it up yet
    worker.STAGE["q_x"] = "writing"
    try:
        assert quiz_out(_row("processing"))["stage"] == "writing"
        assert quiz_out(_row("ready"))["stage"] is None
    finally:
        worker.STAGE.pop("q_x", None)
