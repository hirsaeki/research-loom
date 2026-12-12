"""All mandatory validator consumers have a documented machine scope (#636)."""

import json
import unittest
from pathlib import Path

from plugins.local_application.misco.mandatory_checks import SCOPES
from plugins.local_application.misco.publication_dialect import MISCO_PUBLICATION_DIALECT


class PublicationCoverageTests(unittest.TestCase):
    def test_pinned_validator_requirements(self):
        root = Path(__file__).resolve().parents[2] / "profiles/publication/misco"
        for path in root.glob("*/resources/publication-coverage.json"):
            with self.subTest(path=path):
                coverage = json.loads(path.read_text(encoding="utf-8"))
                required = [
                    row["id"]
                    for row in coverage["items"]
                    if row["force"] == "must" and "validator" in row["consumer"]
                ]
                scopes = MISCO_PUBLICATION_DIALECT.validator_requirements(coverage)
                self.assertCountEqual(required, scopes.keys())
                self.assertEqual([key for key in required if not scopes[key]], [])
        current = json.loads(
            (root / "1.6.0/resources/publication-coverage.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            set(MISCO_PUBLICATION_DIALECT.validator_requirements(current)), set(SCOPES)
        )
