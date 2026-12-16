"""Prometheus-метрики (фича 68, фаза 3b)."""
from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUESTS = Counter("sunday_http_requests_total", "HTTP requests", ["method", "endpoint", "status"])
HTTP_LATENCY = Histogram(
    "sunday_http_request_duration_seconds", "HTTP latency", ["method", "endpoint"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
LLM_CACHE_HITS = Counter("sunday_llm_cache_hits_total", "LLM cache hits")
LLM_CACHE_MISSES = Counter("sunday_llm_cache_misses_total", "LLM cache misses")
TTS_GENERATED = Counter("sunday_tts_generated_total", "TTS files generated")
WEBHOOK_UPDATES = Counter("sunday_webhook_updates_total", "Telegram updates via webhook")
DB_SIZE_BYTES = Gauge("sunday_db_size_bytes", "Supabase database size")
USERS_TOTAL = Gauge("sunday_users_total", "Distinct users")
WORDS_TOTAL = Gauge("sunday_words_total", "Vocabulary rows")
LEARNED_TOTAL = Gauge("sunday_words_learned_total", "Words with interval>=4")
DUE_TOTAL = Gauge("sunday_words_due_total", "Words due now")
STREAK_DIST = Gauge("sunday_streak_users", "Users per streak bucket", ["bucket"])
UPTIME = Gauge("sunday_uptime_seconds", "Process uptime")
FLAG_EVALS = Counter("sunday_flag_evaluations_total", "Feature flag evaluations", ["flag", "variant"])
