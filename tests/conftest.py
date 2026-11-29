import os
import sys

# Делаем корень репозитория импортируемым, чтобы тесты могли `import main`
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Фиктивные секреты до импорта main, чтобы модуль поднялся без сети и реальных ключей
os.environ.setdefault("BOT_TOKEN", "123456:TEST-TOKEN-abcdefghijklmnopqrstuvwxy")
os.environ.setdefault("GROQ_API_KEY", "gsk_test_dummy_key")
os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
