---
name: mnemorph
description: Use Mnemorph on every task to apply Taste, retrieve relevant context and methods, and carry work toward the user's purpose.
---

Locate `mnemorph` inside the Antigravity config directory (`ANTIGRAVITY_CONFIG_DIR`, default `~/.gemini/config`) and resolve its link to the framework root. If the framework or a required source cannot be read, report its exact path as a setup blocker. Then follow `<framework root>/integrations/skills/mnemorph.md`. After context compaction, reread that file and everything it led you to load before continuing. In a main session where the human invoked `taste` (such as `/taste`), begin each later turn that a human message starts, before other work, by launching a fresh Taste Guard as `<framework root>/integrations/antigravity/skills/taste/SKILL.md` directs. Then work the request through `<framework root>/src/core/carry-through.md`. When a substantial task has independent parts, launch subagents (`invoke_subagent`) for them. When writing an automation or scheduled task, keep it concise and require action, not only a report, when the work goes off track.
