#!/usr/bin/env python3
"""Compatibility entry point for the modular Zotero Local API skill."""
from __future__ import annotations

# Re-export the former monolithic module's names for existing imports and tests.
from zotero_skill.common import *
from zotero_skill.api import *
from zotero_skill.bibliography import *
from zotero_skill.manuscript import *
from zotero_skill.dedup import *
from zotero_skill.cli import *

if __name__ == "__main__":
    raise SystemExit(main())
