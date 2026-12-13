#!/usr/bin/env python3
"""Retired: the once-per-session context-size warning.

A UserPromptSubmit hook used to run this to warn when a Claude Code session's
context passed a size and to have the agent offer a handoff. The handoffs were
declined almost every time and Claude Code's own compaction now keeps sessions
smaller, so it was removed. The file stays as a no-op because a missing script
would make a still-configured hook fail and block every prompt: remove the
hook entry from `~/.claude/settings.json` on each machine, then delete this file.
"""

import sys

if __name__ == "__main__":
    if not sys.stdin.isatty():
        try:
            sys.stdin.read()  # let the host finish writing the hook event
        except Exception:
            pass
    sys.exit(0)
