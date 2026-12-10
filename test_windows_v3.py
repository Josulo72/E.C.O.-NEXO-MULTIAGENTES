"""Windows regressions. Use synthetic provider output and disposable directories."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import cli_process
import team_project
import desktop


@unittest.skipUnless(os.name == "nt", "Requiere Windows")
class WindowsV3(unittest.TestCase):
    def test_select_switch_cancel_and_apply(self):
        picker = desktop.FolderPicker()
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            team_project, "local_desktop", True
        ):
            root = Path(tmp).resolve()
            first, second = root / "proyecto A", root / "proyecto con eñe"
            first.mkdir()
            second.mkdir()
            for selection in (first, second, None):
                reply = subprocess.CompletedProcess(
                    [], 0, json.dumps(str(selection or "")).encode()
                )
                with patch.object(desktop.subprocess, "run", return_value=reply):
                    selected = picker.choose()
                picker.validate(selected)
                self.assertEqual(selected, str(selection or second))
                if selection:
                    workspace = team_project.workspace(selected)
                    team_project.apply_edits(
                        workspace,
                        [
                            dict(
                                path="prueba.txt", original=None, content=selection.name
                            )
                        ],
                    )
            for folder in (first, second):
                self.assertEqual(
                    (folder / "prueba.txt").read_text(encoding="utf-8"), folder.name
                )
            with self.assertRaises(ValueError):
                picker.validate(str(first))

    def test_native_provider_transport(self):
        snippet = (
            "import json,sys; print(json.dumps({'type':'result','subtype':'success',"
            "'result':sys.stdin.read(),'model':'fixture'}))"
        )
        command = [sys.executable, "-c", snippet]
        events = []
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            cli_process, "command", return_value=command
        ), patch.object(cli_process, "credential", return_value=""):
            result = cli_process.run_cli(
                "deepseek", "", tmp, "España y áéí", events.append, threading.Event()
            )
        self.assertEqual(result, "España y áéí")
        self.assertIn({"models_used": ("fixture",)}, events)

    def test_windows_credential_roundtrip(self):
        from windows_credentials import WindowsCipher

        cipher = WindowsCipher()
        encrypted = cipher.encrypt(b"fixture")
        self.assertNotEqual(encrypted, b"fixture")
        self.assertEqual(cipher.decrypt(encrypted), b"fixture")
