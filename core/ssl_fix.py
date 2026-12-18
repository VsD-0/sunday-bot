"""Исправление битых SSL-сертификатов в Windows/Conda-окружениях.

Anaconda и перенесённые venv оставляют SSL_CERT_FILE, указывающий на
несуществующий файл; из-за этого падают httpx (Groq) и транспорт Sentry.
Применяется один раз при импорте модуля.
"""
import logging
import os


def fix_ssl_env() -> None:  # pragma: no cover
    """Подменяет битый SSL_CERT_FILE рабочим бандлом certifi."""
    candidates = []
    try:
        import certifi

        candidates.append(certifi.where())
    except ImportError:
        # намеренно глушим: certifi может отсутствовать — остаётся системный бандл
        pass
    prefix = os.environ.get("CONDA_PREFIX") or os.environ.get("VIRTUAL_ENV") or ""
    if prefix:
        candidates.append(os.path.join(prefix, "Library", "ssl", "cacert.pem"))
        candidates.append(os.path.join(prefix, "ssl", "cacert.pem"))
    bundle = next((p for p in candidates if p and os.path.isfile(p)), None)
    if not bundle:
        return
    for var in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        path = os.environ.get(var)
        if path and not os.path.isfile(path):
            os.environ[var] = bundle
            logging.warning(f"{var} указывал на отсутствующий файл — заменён на {bundle}")


fix_ssl_env()
