import os
import sys

import certifi

# Корень репозитория в sys.path, чтобы тесты могли `import main`
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# httpx2/openai читают SSL_CERT_FILE из окружения; если он указывает на
# несуществующий файл (conda/VPN), импорт main падает. Подменяем на certifi.
os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ.pop("SSL_CERT_DIR", None)

# Фиктивные секреты до импорта main
os.environ.setdefault("BOT_TOKEN", "123456:TEST-TOKEN-abcdefghijklmnopqrstuvwxy")
os.environ.setdefault("GROQ_API_KEY", "gsk_test_dummy_key")
os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
