"""Test package. Tests never contact GitHub or write to the real user home."""
import os
import tempfile

os.environ.setdefault("ARCHCHECK_NO_UPDATE", "1")
os.environ.setdefault("ARCHCHECK_HOME", tempfile.mkdtemp(prefix="archcheck-test-home-"))
