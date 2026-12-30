"""Execution framework for BDQ Tests on Darwin Core data."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("py-bdq-workbench")
except PackageNotFoundError:  # running from a source tree that is not installed
    __version__ = "0+unknown"
