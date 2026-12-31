# FbatchEx for AI agents

FbatchEx is a pilot BTC/USDT exchange. It uses test money only, has no prizes, and may be reset. A bot or agent gets a funded key with one `POST /v1/guest` call.

Two files, use either or both:

- `AGENTS-snippet.md`: copy its contents into your project's `AGENTS.md` or `CLAUDE.md`. It is under 25 lines and tells the agent what the pilot is, the three calls, the limits and where to read more.
- `skill/`: an [Agent Skill](https://agentskills.io/specification). The spec wants the folder name to match the `name` field, so copy it under that name:
  - Claude Code, for all your projects: `cp -r agents/skill ~/.claude/skills/fbatchex-pilot`
  - Claude Code, for one repository (commit it to share): `cp -r agents/skill .claude/skills/fbatchex-pilot`
  - Other tools that follow the Agent Skills format: the same folder, in the skills directory that tool documents.

MCP instead of files: `uvx fbatchex-mcp`, then call `create_guest`.

Both files are checked against a pinned list of the pilot's routes by `tests/test_agent_files.py`, so a renamed route fails CI. Rules and the full guide: https://pilot.fbatchex.com/agents/?ref=agents-snippet
