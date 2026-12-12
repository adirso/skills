# adirso-skills

A [Claude Code](https://code.claude.com) plugin marketplace for the skills I publish.

## Install

```bash
claude plugin marketplace add adirso/skills
claude plugin install <plugin-name>@adirso-skills
```

Or inside a Claude Code session:

```
/plugin marketplace add adirso/skills
/plugin install <plugin-name>@adirso-skills
```

## Plugins

| Plugin | Description |
|---|---|
| `taskforge` | Work with Task-Forge tasks, projects, phases, and sprints via its REST API |
| `motion-creator` | Studio-grade motion graphics in code with Hebrew RTL text, exported to MP4/GIF |
| `network-check` | Diagnose slow or broken internet on macOS layer by layer (Wi-Fi signal, router, ISP, DNS, captive portal, proxy, HTTPS, speed) and name the first broken hop |
| `wedding-album-curator` | Local-first app that helps couples pick ~500 album photos from thousands (faces, quality, similar shots, explainable selection, export; EN/HE). Bundles the app; run its `bootstrap.sh` to install. |

## Adding a skill

1. Create `plugins/<name>/.claude-plugin/plugin.json` with `{"name": "<name>", "description": "...", "version": "0.1.0"}`.
2. Put the skill at `plugins/<name>/skills/<skill-name>/SKILL.md`.
3. Add an entry to `.claude-plugin/marketplace.json`:
   `{"name": "<name>", "source": "./plugins/<name>", "description": "..."}`
   (the entry `name` must match the `name` in `plugin.json`).
4. Run `claude plugin validate .` before pushing.
