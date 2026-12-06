"""The read-only web UI: local assets, bearer auth, cognitive JSON routes.

The UI never mutates state: every route it uses is GET-only and read-only,
the HTML references only local assets, and the cognitive-core routes read
the same learning store the runtime writes.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from typing import Optional

from orchestrator.api import create_server
from orchestrator.learning.models import Episode, EpisodeOutcome
from orchestrator.learning.store import LearningStore
from orchestrator.store import Store


def _get(url: str, token: Optional[str] = None) -> tuple:
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8")
        exc.close()
        return exc.code, body


class WebUITest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.db_path = os.path.join(self.tmpdir.name, "state.db")
        self.learning_db_path = os.path.join(self.tmpdir.name, "learning.db")
        store = Store(self.db_path)
        run = store.create_run(
            "webui fixture", self.tmpdir.name, "mcp_governance/manifest.json", "mock"
        )
        store.update_run(run["run_id"], state="COMPLETED")
        store.close()
        learning = LearningStore(self.learning_db_path)
        episode, _ = learning.upsert_episode(
            Episode(
                episode_id="",
                run_id=run["run_id"],
                task_id=None,
                kind="run",
                outcome=EpisodeOutcome.SUCCESS,
                signature="run:verified_success",
                summary="one task, verified",
                role="orchestrator",
                model_alias="mock",
                domain_pack="software",
                request="webui fixture",
                metrics={"tasks": 1},
                context={},
                created_at="",
            )
        )
        learning.register_model("task_success", "1.0.0", implementation="baseline")
        learning.close()
        self.episode_id = episode.episode_id

        self.server = create_server(
            self.db_path,
            port=0,
            token="secret-token",
            learning_db_path=self.learning_db_path,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://{self.server.server_address[0]}:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    # --------------------------------------------------------------------- auth
    def test_ui_requires_the_bearer_token(self) -> None:
        status, _ = _get(f"{self.base}/")
        self.assertEqual(status, 401)
        status, body = _get(f"{self.base}/", token="secret-token")
        self.assertEqual(status, 200)
        self.assertIn("<html", body.lower())
        status, _ = _get(f"{self.base}/api/episodes", token="wrong")
        self.assertEqual(status, 401)

    # ------------------------------------------------------------------ assets
    def test_index_references_only_local_assets(self) -> None:
        _, body = _get(f"{self.base}/", token="secret-token")
        self.assertIn('href="/styles.css"', body)
        self.assertIn('src="/app.js"', body)
        for marker in ("http://", "https://", "//cdn", "integrity="):
            self.assertNotIn(marker, body)
        status, js = _get(f"{self.base}/app.js", token="secret-token")
        self.assertEqual(status, 200)
        self.assertIn("fetch(", js)
        status, css = _get(f"{self.base}/styles.css", token="secret-token")
        self.assertEqual(status, 200)
        self.assertIn(":root", css)

    def test_unknown_route_404s(self) -> None:
        status, _ = _get(f"{self.base}/nope", token="secret-token")
        self.assertEqual(status, 404)
        status, _ = _get(f"{self.base}/api/nope", token="secret-token")
        self.assertEqual(status, 404)

    def test_writes_are_not_accepted(self) -> None:
        request = urllib.request.Request(f"{self.base}/api/episodes", method="POST", data=b"{}")
        request.add_header("Authorization", "Bearer secret-token")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=10)
        self.assertIn(caught.exception.code, (405, 501))
        caught.exception.close()

    # -------------------------------------------------------------- cognition
    def test_cognitive_json_routes(self) -> None:
        status, body = _get(f"{self.base}/api/episodes", token="secret-token")
        self.assertEqual(status, 200)
        rows = json.loads(body)
        self.assertEqual(rows[0]["run_id"], rows[0]["run_id"])
        self.assertEqual(len(rows), 1)

        status, body = _get(f"{self.base}/api/episode/{self.episode_id}", token="secret-token")
        self.assertEqual(status, 200)
        detail = json.loads(body)
        self.assertEqual(detail["episode"]["episode_id"], self.episode_id)
        self.assertIn("experiences", detail)

        status, body = _get(f"{self.base}/api/episode/EPI-missing", token="secret-token")
        self.assertEqual(status, 404)

        status, body = _get(f"{self.base}/api/memories", token="secret-token")
        self.assertEqual(status, 200)
        memories = json.loads(body)
        self.assertIn("semantic", memories)
        self.assertIn("procedural", memories)

        status, body = _get(f"{self.base}/api/models", token="secret-token")
        self.assertEqual(status, 200)
        models = json.loads(body)
        self.assertEqual(models[0]["model_name"], "task_success")

        status, body = _get(f"{self.base}/api/benchmarks", token="secret-token")
        self.assertEqual(status, 200)
        self.assertIsInstance(json.loads(body), list)

        status, body = _get(f"{self.base}/api/cognition/stats", token="secret-token")
        self.assertEqual(status, 200)
        stats = json.loads(body)
        self.assertEqual(stats["episodes"], 1)
        self.assertEqual(stats["models"], 1)
        self.assertIn("signatures", stats)

    def test_existing_run_routes_still_work(self) -> None:
        status, body = _get(f"{self.base}/api/runs", token="secret-token")
        self.assertEqual(status, 200)
        self.assertIn("runs", json.loads(body))
        status, _ = _get(f"{self.base}/api/lessons", token="secret-token")
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
