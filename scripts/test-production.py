"""Contrôles hors VPS, sans accès aux secrets ou au stockage externe."""

import datetime as dt
import hashlib
import json
import os
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import prod_backup as backup
import production as prod

ROOT = Path(__file__).resolve().parents[1]
IMAGES = prod.release(ROOT, "prod")[2]
API = "factures-api"
REVIEW = {API: IMAGES[API].split("@")[1]}


def parameters():
    lines = (ROOT / "prod/application.example").read_text().splitlines()
    return {
        k: v.replace("CHANGE_ME", hashlib.sha256(k.encode()).hexdigest())
        for k, v in (line.split("=", 1) for line in lines)
    }


class Production(unittest.TestCase):
    def test_promotion(self):
        self.assertEqual(len(IMAGES), 13)
        self.assertEqual(IMAGES, prod.release(ROOT, "preprod")[2])

    def test_front(self):
        for changes in ([], ["erp-shell", "pwa", "socle-front"]):
            self.assertFalse(prod.required(changes, IMAGES, {}, self.fail))

    def test_risk(self):
        for changes in (["socle-postgres"], ["gateway"], ["pwa", API]):
            self.assertTrue(prod.required(changes, IMAGES, {}, self.fail))

    def test_review(self):
        self.assertFalse(prod.required([API], IMAGES, REVIEW, lambda: True))
        self.assertTrue(prod.required([API], IMAGES, REVIEW, lambda: False))
        self.assertTrue(prod.required([API], IMAGES, {API: "unrelated"}, self.fail))

    def test_config_change_requires_backup(self):
        before = {API: {"reference": IMAGES[API]}}
        self.assertTrue(prod.required([API], IMAGES, REVIEW, self.fail, before))

    def test_local_approval(self):
        verify = runpy.run_path(str(ROOT / "prod/check-release.py"))["verify"]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "repo"
            root.mkdir()
            approval = Path(folder) / "approval"

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

            git("init", "-q")
            engine = root / "wavy"
            engine.write_text("test")
            git("add", "wavy")
            git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "test")
            revision = git("rev-parse", "HEAD")
            approval.write_text(revision)
            args = (root, approval, os.getuid())
            verify(*args)
            engine.write_text("edit")
            self.assertRaises(ValueError, verify, *args)
            engine.write_text("test")
            extra = root / ".env"
            extra.write_text("unexpected")
            self.assertRaises(ValueError, verify, *args)
            extra.unlink()
            approval.write_text("0" * 40)
            self.assertRaises(ValueError, verify, *args)

    def test_handover(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            operator = base / "operator"
            operator.write_text("initialisation")
            operator.chmod(0o600)
            with (
                patch.object(prod, "ETC", base),
                patch.object(prod, "STATE", base),
                patch.object(prod.os, "isatty", return_value=True) as tty,
                patch.object(prod, "output") as guard,
                patch.dict(os.environ, SUDO_USER="temp"),
                patch.object(prod, "read_operator", side_effect=lambda: operator.read_text()),
            ):
                self.assertRaises(ValueError, prod.authorize_install)
                (base / "empty").touch()
                prod.authorize_install()
                (base / "initialized").touch()
                self.assertRaises(ValueError, prod.authorize_install)
                operator.write_text("fabrice")
                self.assertRaises(ValueError, prod.authorize_install)
                os.environ["SUDO_USER"] = "fabrice"
                prod.authorize_install()
                self.assertEqual(guard.call_count, 2)
                tty.return_value = False
                self.assertRaises(ValueError, prod.authorize_install)

    def test_foreign_machine(self):
        with patch.object(prod.socket, "gethostname", return_value="recette"):
            self.assertRaises(ValueError, prod.host)

    def test_parameters(self):
        values = prod.application(parameters())
        for key, val in [
            ("WAVY_COOKIE_SECURE", "false"),
            ("WAVY_CORS_ALLOWED_ORIGIN_PATTERNS", "*"),
            ("WAVY_AI_API_KEY", "CHANGE_ME"),
            ("WAVY_SESSION_SECRET", values["WAVY_SOCLE_DB_PASSWORD"]),
            ("DOCKER_HOST", "tcp://localhost"),
        ]:
            self.assertRaises(ValueError, prod.application, dict(values, **{key: val}))

    def test_local_backup_is_explicit_and_never_qualifies_for_migration(self):
        env = {"RESTIC_REPOSITORY": str(backup.STATE / "restic-local")}
        self.assertRaises(ValueError, backup.external, env)
        env["WAVY_LOCAL_TEST"] = "true"
        with patch.object(backup, "secret", return_value=env), patch.object(backup, "host"):
            self.assertFalse(backup.recent_external())
            self.assertRaises(ValueError, backup.create, "migration")
        self.assertTrue(backup.external({"RESTIC_REPOSITORY": "s3:https://example.invalid/test"}))

    def test_ai_disabled(self):
        params = dict(parameters(), WAVY_AI_PROVIDER="", WAVY_AI_MODEL="", WAVY_AI_API_KEY="")
        prod.application(params)
        params["WAVY_AI_PROVIDER"] = "anthropic"
        self.assertRaises(ValueError, prod.application, params)

    def test_isolation(self):
        spec = prod.model(ROOT, parameters())
        self.assertEqual(len(spec["services"]), 18)
        for name, item in spec["services"].items():
            if name == prod.SHELL:
                self.assertEqual(item["ports"], ["127.0.0.1:14443:80"])
            else:
                self.assertNotIn("ports", item)
            if name.endswith("-postgres"):
                self.assertEqual(item["environment"]["POSTGRES_USER"], "postgres")
                self.assertTrue(spec["networks"][item["networks"][0]]["internal"])
            if "-api-" in name:
                self.assertEqual(item["environment"]["SPRING_FLYWAY_CLEAN_DISABLED"], "true")

    def test_document_capture(self):
        # Les dépôts créent un nouvel UUID ou remplacent le chemin par renommage.
        with tempfile.TemporaryDirectory() as folder:
            docs = Path(folder) / "volume"
            stage = Path(folder) / "snapshot"
            stage.mkdir()
            for name in ("notes-frais", "contrats"):
                (docs / name).mkdir(parents=True)
            note = docs / "notes-frais/original"
            contract = docs / "contrats/original"
            for path in (note, contract):
                path.write_bytes(b"original")
            tmp = docs / "notes-frais/.depot-1.tmp"
            tmp.write_bytes(b"remplacement")
            volume = {"Mountpoint": str(docs), "Labels": {"com.docker.compose.project": prod.PROJECT}}

            def output(*cmd):
                if cmd[1] == "volume":
                    return json.dumps([volume])
                if cmd[1] == "start":
                    self.assertTrue(note.samefile(stage / "documents/notes-frais/original"))
                    tmp.replace(note)
                    contract.unlink()
                return "0"

            with (
                patch.object(backup, "output", output),
                patch.object(backup, "healthy"),
                patch.object(backup, "export", return_value=0),
            ):
                backup.capture(stage, False)
            self.assertFalse((stage / "documents/notes-frais/.depot-1.tmp").exists())
            for path in (note, contract):
                self.assertEqual((stage / "documents" / path.relative_to(docs)).read_bytes(), b"original")

    def test_retention(self):
        now = dt.datetime(2027, 1, 17, 5, tzinfo=backup.UTC)
        rows = [
            {"time": (now - dt.timedelta(days=i)).isoformat(), "id": i, "tags": ["daily"]}
            for i in range(70)
        ]
        rows.append({"time": now.isoformat(), "id": 100, "tags": ["migration"]})
        self.assertEqual(set(range(70)) - set(backup.previous(rows, now)), {0, 1, 2, 3, 4, 5, 6, 7, 17})
        self.assertNotIn(100, backup.previous(rows, now))

    def test_overlap(self):
        now = dt.datetime(2026, 6, 1, 5, tzinfo=backup.UTC)
        rows = [
            {"time": (now - dt.timedelta(days=i)).isoformat(), "id": i, "tags": ["daily"]}
            for i in range(40)
        ]
        self.assertEqual(backup.previous(rows, now), list(range(7, 40)))

    def test_no_forget_after_failure(self):
        with patch.object(backup, "snapshots", return_value=[]), patch.object(backup, "restic") as run:
            self.assertRaises(ValueError, backup.rotate)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
