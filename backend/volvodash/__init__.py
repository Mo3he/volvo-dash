"""Volvo Dash: self-hosted trip and charging log for Volvo EVs."""

import os
from importlib.metadata import PackageNotFoundError, version


def _version() -> str:
    # Release images get the git tag at build time; a source checkout has only
    # the package version, which may lag behind the tags.
    if os.environ.get("VOLVODASH_VERSION"):
        return os.environ["VOLVODASH_VERSION"]
    try:
        return f"{version('volvodash')} (source)"
    except PackageNotFoundError:
        return "unknown"


__version__ = _version()
