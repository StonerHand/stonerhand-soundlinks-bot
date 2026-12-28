from __future__ import annotations

import importlib.util
import io
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

SCRIPT = Path(__file__).parent / "e2e" / "production_canary.py"
SPEC = importlib.util.spec_from_file_location("production_canary", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
production_canary = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(production_canary)


class ProductionCanaryTests(unittest.TestCase):
    def test_fetch_preserves_structured_503_response(self):
        error = HTTPError(
            "https://bot.example/api/health",
            503,
            "unhealthy",
            {"content-type": "application/json"},
            io.BytesIO(b'{"ok":false}'),
        )
        with patch.object(production_canary, "urlopen", side_effect=error):
            status, body, content_type = production_canary.fetch("/api/health")

        self.assertEqual(status, 503)
        self.assertEqual(body, b'{"ok":false}')
        self.assertEqual(content_type, "application/json")


if __name__ == "__main__":
    unittest.main()
