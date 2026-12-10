"""Bridge for installs of 0.1.0, when this project was called archcheck.

0.1.0 updates itself by downloading clear-archcheck.zip and starting
archcheck.adapters.cli.main. This release ships that asset with this small package plus
the renamed cleararch package next to it. Starting it installs cleararch for the user,
re-registers agent clients under the new name (removing the old entries) and then runs
cleararch, so the agent keeps working in the same session.
"""
__version__ = "0.0.0"  # replaced by build_release.py
