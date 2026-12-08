import os
import shutil
from pathlib import Path

TMP_STORAGE = Path("tests/.tmp-storage")

os.environ.setdefault("TG_BOT_TOKEN", "123456:TEST")
os.environ.setdefault("API_TOKEN", "test-token")
os.environ.setdefault("CHATS_FILE", "tests/chats.test.yaml")
os.environ.setdefault("STORAGE_ROOT", str(TMP_STORAGE))
# The bot runtime is started explicitly in the tests that need it.
os.environ.setdefault("TG_MODE", "off")
os.environ.setdefault("GLOBAL_RATE_PER_SEC", "1000")
os.environ.setdefault("PER_CHAT_PER_MINUTE", "1000")

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def clean_storage():
    shutil.rmtree(TMP_STORAGE, ignore_errors=True)
    yield
    shutil.rmtree(TMP_STORAGE, ignore_errors=True)
