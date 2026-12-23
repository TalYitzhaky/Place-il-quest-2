"""Offline tests only. No experimental evidence is written."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import run_single_agent as app


class BaselineTests(unittest.TestCase):
    def test_inputs(self):
        for sid in app.SCENARIOS:
            data = app.load_inputs(sid)
            self.assertEqual(data["scenario"]["scenario_id"], sid)
            self.assertIn("ETH", data["rules"]["destinations"])
            for name in ("activities", "transport", "hotels"):
                self.assertTrue(data[name][0]["id"])
            system, user = app.messages(data)
            self.assertIn("question_for_human", system["content"])
            self.assertEqual(json.loads(user["content"]), data)

    def test_validator(self):
        directory = app.DATA / "output-format"
        scenario = app.read(directory / "example_scenario.json")
        plan = app.read(directory / "example_trip_plan.json")
        self.assertEqual(app.validate(scenario, plan)["failures"], [])
        plan["budget"]["total"] += 500
        self.assertTrue(app.validate(scenario, plan)["failures"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    @patch("llm_client.settings", return_value=("ollama", "mock", None))
    @patch("llm_client.urlopen")
    def test_evidence(self, http, settings):
        for content in [' {"scenario_id":"s2","status":"unknown"} ', "broken"]:
            raw = json.dumps(dict(model="mock:v1", message=dict(content=content))).encode()
            http.return_value.__enter__.return_value.read.return_value = raw
            folder, error, status = app.execute("s2", self.root)
            self.assertEqual((folder / "response.json").read_bytes(), raw)
            self.assertEqual((folder / "raw.txt").read_bytes(), content.encode())
            self.assertEqual(app.read(folder / "run.json")["actual_model"], "mock:v1")
            self.assertEqual(app.read(folder / "validation.json")["status"], status)
            if content == "broken":
                self.assertIn("JSONDecodeError", error)
                self.assertFalse((folder / "plan.json").exists())
            else:
                self.assertEqual(app.read(folder / "plan.json"), json.loads(content))
                self.assertEqual(status, "failed")
        self.assertEqual(http.call_count, 2)
        self.assertEqual(len(list(self.root.iterdir())), 2)

    @patch("llm_client.urlopen")
    def test_provider_errors(self, http):
        with self.assertRaisesRegex(ValueError, "OPENAI_API_KEY"):
            app.llm_client.chat("openai", "mock", None, [], self.root)
        http.assert_not_called()
        http.side_effect = HTTPError("mock", 503, "Unavailable", {}, None)
        with patch("llm_client.settings", return_value=("ollama", "mock", None)):
            folder, error, status = app.execute("s3", self.root)
        self.assertIn("503", error)
        self.assertEqual(status, "skipped")
        self.assertFalse((folder / "raw.txt").exists())
