"""Settings for every offline test (python -m pytest): no clicks, no voice, no model calls."""
import os

os.environ["DRY_RUN"] = "1"          # log actions, never click (CONTRACT.md)
os.environ["JERRY_SPEAK"] = "0"      # Jerry does not talk during the tests
os.environ["TELUGU"] = "0"           # no translation calls to the model
os.environ.setdefault("ELEMENTS", "0")
os.environ.setdefault("DIRECT_CLICK", "0")
# A key that does not work: if any test tried to reach Gemini it would fail, not cost money.
# (load_dotenv() does not replace a variable that is already set, so .env's real key is not used.)
os.environ["GEMINI_API_KEY"] = "offline-test-no-key"
