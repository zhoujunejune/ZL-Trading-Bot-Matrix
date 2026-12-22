"""Regression checks for mutually exclusive paper control buttons."""
import unittest
from dashboard import PAGE


class PaperControlButtonTests(unittest.TestCase):
    def test_running_auto_entry_disables_resume_and_keeps_pause_available(self):
        self.assertIn('el("pause").disabled=working||!workerReady||!c.entry_enabled||c.emergency_stop;', PAGE)
        self.assertIn('el("resume").disabled=working||!workerReady||c.entry_enabled||c.emergency_stop;', PAGE)

    def test_emergency_stop_button_tracks_worker_and_latch(self):
        self.assertIn('el("stop").disabled=working||!workerReady||c.emergency_stop;', PAGE)


if __name__ == "__main__":
    unittest.main()
