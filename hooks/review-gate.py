#!/usr/bin/env python3
"""Retired: does nothing. Delete once every install has re-run the installer.

Releases up to 0.1.16 registered this path on Stop and UserPromptSubmit, and a
running session keeps the hooks it started with. Without the file Python exits
2, which the host reads as a block on every prompt and Stop.
"""
