"""Test package. Tests never contact GitHub or write to the real user home."""
import os
import tempfile

os.environ.setdefault("CLEARARCH_NO_UPDATE", "1")
os.environ.setdefault("CLEARARCH_HOME", tempfile.mkdtemp(prefix="cleararch-test-home-"))
