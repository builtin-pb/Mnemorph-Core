---
name: personalize
description: Learn about the user from sources they offer (agent histories, host memories, documents, chat and mail exports) into their private Mnemorph memory, and ask for the sources an agent cannot reach.
---

Locate `mnemorph` inside the Antigravity config directory (`ANTIGRAVITY_CONFIG_DIR`, default `~/.gemini/config`) and resolve its link to the framework root. If the framework or a required source cannot be read, report its exact path as a setup blocker. Then follow `<framework root>/integrations/skills/personalize.md`.

Antigravity's own session transcripts and metadata live under `~/.gemini/antigravity*/brain/` and `conversation_summaries.db` (covering CLI, App, IDE, and remote SSH surfaces), and global customizations live under `~/.gemini/config/`.
