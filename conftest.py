"""Гарантирует, что корень репозитория в sys.path при любом способе запуска pytest."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
