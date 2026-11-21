"""Settings from environment variables. Read once per app instance (create_app)."""
import os
from dataclasses import dataclass

_UNITS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}


def parse_rate(value: str) -> tuple[int, int]:
    """'5/hour' -> (5, 3600)."""
    count, unit = value.strip().lower().split("/")
    return int(count), _UNITS[unit.rstrip("s")]


@dataclass(frozen=True)
class Settings:
    db_path: str
    upload_dir: str
    upload_max_mb: float
    allowed_extensions: frozenset[str]
    upload_rate: tuple[int, int]
    player_create_rate: tuple[int, int]
    attempt_start_rate: tuple[int, int]
    max_concurrent_generations: int
    generation_queue_max: int
    hints_per_quiz: int
    regen_rate: tuple[int, int]
    regen_ip_rate: tuple[int, int]
    trusted_proxies: tuple[str, ...]
    upload_timeout_s: float = 60.0
    retry_request_rate: tuple[int, int] = (20, 3600)
    notifications_rate: tuple[int, int] = (1200, 3600)
    speech_rate: tuple[int, int] = (300, 3600)
    upload_daily_rate: tuple[int, int] = (15, 86400)   # uploads, retries and whole-quiz regenerations, per IP
    regen_ip_daily_rate: tuple[int, int] = (30, 86400)  # all regenerations, per IP
    ai_jobs_rate: tuple[int, int] = (20, 3600)          # every AI generation job, all IPs together
    generations_per_ip: int = 1                         # quizzes one IP may have generating or waiting
    chat_per_attempt: int = 10                          # answered questions per finished attempt
    chat_rate: tuple[int, int] = (60, 3600)             # chat messages per IP
    chat_global_rate: tuple[int, int] = (600, 3600)     # chat messages, all IPs together
    events_per_ip: int = 20                             # open live-update streams per client IP
    seed_file: str = ""                                # base quizzes imported into an empty database ("" = none)
    xai_chat_voice: bool = False                        # chat replies spoken by xAI (else the free browser voice)

    @property
    def upload_max_bytes(self) -> int:
        return int(self.upload_max_mb * 1024 * 1024)


def load_settings() -> Settings:
    env = os.environ.get
    return Settings(
        db_path=env("DB_PATH", "/data/quizmaster.db"),
        upload_dir=env("UPLOAD_DIR", "/data/uploads"),
        upload_max_mb=float(env("UPLOAD_MAX_MB", "50")),
        # Only pdf/txt have sniffers; anything else in the env var is ignored.
        allowed_extensions=frozenset(
            e.strip().lower().lstrip(".") for e in env("ALLOWED_EXTENSIONS", "pdf,txt").split(",")
        ) & {"pdf", "txt"},
        upload_rate=parse_rate(env("UPLOAD_RATE_LIMIT", "5/hour")),
        player_create_rate=parse_rate(env("PLAYER_CREATE_RATE_LIMIT", "30/hour")),
        attempt_start_rate=parse_rate(env("ATTEMPT_START_RATE_LIMIT", "60/hour")),
        max_concurrent_generations=max(1, int(env("MAX_CONCURRENT_GENERATIONS", "2"))),
        generation_queue_max=max(0, int(env("GENERATION_QUEUE_MAX", "10"))),
        hints_per_quiz=min(3, max(0, int(env("HINTS_PER_QUIZ", "3")))),
        regen_rate=parse_rate(env("REGENERATIONS_PER_QUIZ", "10/hour")),
        regen_ip_rate=parse_rate(env("REGENERATIONS_PER_IP", "10/hour")),
        retry_request_rate=parse_rate(env("RETRY_REQUEST_RATE_LIMIT", "20/hour")),
        notifications_rate=parse_rate(env("NOTIFICATIONS_RATE_LIMIT", "1200/hour")),
        speech_rate=parse_rate(env("SPEECH_RATE_LIMIT", "300/hour")),
        upload_daily_rate=parse_rate(env("UPLOAD_DAILY_LIMIT", "15/day")),
        regen_ip_daily_rate=parse_rate(env("REGENERATIONS_PER_IP_DAILY", "30/day")),
        ai_jobs_rate=parse_rate(env("AI_JOBS_GLOBAL_LIMIT", "20/hour")),
        generations_per_ip=max(1, int(env("GENERATIONS_PER_IP", "1"))),
        chat_per_attempt=max(0, int(env("CHAT_MESSAGES_PER_ATTEMPT", "10"))),
        chat_rate=parse_rate(env("CHAT_RATE_LIMIT", "60/hour")),
        chat_global_rate=parse_rate(env("CHAT_GLOBAL_LIMIT", "600/hour")),
        events_per_ip=max(1, int(env("EVENTS_PER_IP", "20"))),
        seed_file=env("SEED_FILE", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "seed", "quizzes.json")).strip(),
        xai_chat_voice=env("XAI_CHAT_VOICE", "0").strip().lower() in ("1", "true", "yes"),
        upload_timeout_s=float(env("UPLOAD_TIMEOUT_S", "60")),
        trusted_proxies=tuple(p.strip() for p in env("TRUSTED_PROXIES", "").split(",") if p.strip()),
    )
