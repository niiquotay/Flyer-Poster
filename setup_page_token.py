"""Compatibility entry point for the secure interactive Page-token setup."""
from pathlib import Path
import runpy

runpy.run_path(str(Path(__file__).with_name("get_page_token.py")), run_name="__main__")
