import os
import tempfile

# Isolate all Pytest runs to a fresh temporary SQLite database so tests NEVER touch
# the owner's live backend/trading_fund.db (MFA, positions, BYOK keys, or audit logs).
_tmp_db = os.path.join(tempfile.gettempdir(), f"trading_fund_pytest_{os.getpid()}.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp_db}"
os.environ["LLM_DEFAULT_PROVIDER"] = "none"
os.environ["GEMINI_API_KEY"] = ""
os.environ["TRADING_MODE"] = "PAPER"
os.environ["ENABLE_LIVE_TRADING"] = "false"
