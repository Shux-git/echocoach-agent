import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session", autouse=True)
def _seed_database():
    """无论单独跑哪个测试文件，都先按生产同样的方式初始化词库。"""
    from backend.db import import_seed_items, init_db, seed_items

    init_db()
    seed_items()
    import_seed_items()


@pytest.fixture(scope="session")
def main_module():
    import os

    # 测试里按需 monkeypatch；先保证导入时是默认关闭鉴权
    os.environ.setdefault("APP_API_KEY", "")
    import backend.main as main

    return main


@pytest.fixture(scope="session")
def client(main_module):
    from fastapi.testclient import TestClient

    return TestClient(main_module.app)