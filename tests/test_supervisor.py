import sys
import subprocess
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import supervisor


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.session = supervisor.Session(Path(folder.name))

    def test_no_recovery_after_user_exit_or_new_logon(self):
        with patch.object(supervisor, "report"), patch.object(supervisor, "supervise") as start:
            self.assertEqual(supervisor.run(self.session, [], True), 0)
            self.session.mark(123, "old")
            self.session.login = "new logon"
            self.assertEqual(supervisor.run(self.session, [], True), 0)
            start.assert_not_called()

    def test_dead_pair_recovers_once_then_clean_exit_disarms(self):
        with patch.object(supervisor, "report"):
            with subprocess.Popen([sys.executable, "-c", "pass"]) as child:
                self.session.mark(child.pid, "gone")
            marker = self.session.path.with_suffix(".runs")
            command = [sys.executable, "-c", "import sys;open(sys.argv[1],'a').write('1')", str(marker)]
            self.assertEqual(supervisor.run(self.session, command, True), 0)
            self.assertFalse(self.session.path.exists())
            self.assertEqual(supervisor.run(self.session, command, True), 0)
            self.assertEqual(marker.read_text(), "1")

    def test_surviving_ui_is_adopted_without_launching_another(self):
        with subprocess.Popen([sys.executable, "-c", "import time;time.sleep(.25)"]) as child:
            with closing(supervisor.win32api.OpenProcess(
                    supervisor.win32con.PROCESS_QUERY_INFORMATION, False, child.pid)) as handle:
                self.session.mark(child.pid, supervisor.created_at(handle))
            with patch.object(supervisor, "report"), patch.object(supervisor.subprocess, "Popen") as start:
                self.assertEqual(supervisor.run(self.session, [], True), 0)
                start.assert_not_called()
            self.assertFalse(self.session.path.exists())

    def test_pid_reuse_and_repeated_recovery(self):
        self.session.mark(supervisor.os.getpid(), "another process")
        previous = self.session.read()
        self.assertIsNone(supervisor.existing_child(previous))
        for now in (10, 60, 120):
            self.assertTrue(self.session.allow_recovery(previous, now))
            self.session.mark(previous["pid"], previous["created"])
            previous = self.session.read()
        with patch.object(supervisor, "report"):
            self.assertFalse(self.session.allow_recovery(previous, 150))
        self.assertFalse(self.session.path.exists())
        self.assertTrue(self.session.allow_recovery(previous, 650))

    def test_abnormal_exit_restarts_then_normal_exit_stops(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(supervisor, "report") as log:
            marker = Path(folder) / "runs"
            code = ("from pathlib import Path; import sys; p=Path(sys.argv[1]); "
                    "n=int(p.read_text()) if p.exists() else 0; "
                    "p.write_text(str(n+1)); sys.exit(0 if n else 7)")
            result = supervisor.supervise([sys.executable, "-c", code, str(marker)])
            self.assertEqual(result, 0)
            self.assertEqual(marker.read_text(), "2")
            self.assertIn("code=0x00000007", log.call_args_list[1].args[0])
            self.assertIn("code=0x00000000", log.call_args_list[-1].args[0])

    def test_repeated_failures_are_bounded(self):
        with patch.object(supervisor, "report"), patch.object(supervisor, "sleep") as wait, \
             patch.object(supervisor.subprocess, "Popen") as start:
            start.return_value.wait.return_value = 1
            self.assertEqual(supervisor.supervise(["fixture"]), 1)
            self.assertEqual(start.call_count, 4)
            self.assertEqual(wait.call_count, 3)


if __name__ == "__main__":
    unittest.main()
