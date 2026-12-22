"""The free host has 512 MB. Loading the local models must never get near that."""
import subprocess
import sys
from pathlib import Path
from unittest import skipUnless

from django.conf import settings
from django.test import SimpleTestCase

from config import local_models

SCRIPT = """
import os
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django; django.setup()
import config.urls
from firstaid.vectorstore import embed
from triage import student
embed(["father fell and is not breathing"])
if student.available():
    student.predict("father fell and is not breathing")
print([l.split()[1] for l in open("/proc/self/status") if l.startswith("VmHWM")][0])
"""


@skipUnless(sys.platform == "linux" and local_models.embedder_ready(),
            "Needs Linux and the embedding model (manage.py build_firstaid_index)")
class ModelMemoryTests(SimpleTestCase):

    def test_web_process_with_all_models_stays_under_350_mb(self):
        result = subprocess.run([sys.executable, "-c", SCRIPT], cwd=Path(settings.BASE_DIR),
                                capture_output=True, text=True, check=True)
        peak_mb = int(result.stdout.split()[-1]) / 1024
        self.assertLess(peak_mb, 350)
