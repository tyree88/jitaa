"""Read user-level MCP entries for the private dashboard host. Never walk workspaces."""
import json
from pathlib import Path
import tomllib

FILES = (
    ("Codex", ".codex/config.toml", "mcp_servers"),
    ("Claude Code", ".claude.json", "mcpServers"),
    ("Claude Desktop", "Library/Application Support/Claude/claude_desktop_config.json", "mcpServers"),
    ("Cursor", ".cursor/mcp.json", "mcpServers"),
    ("VS Code", "Library/Application Support/Code/User/mcp.json", "servers"),
    ("Gemini CLI", ".gemini/settings.json", "mcpServers"),
    ("Windsurf", ".codeium/windsurf/mcp_config.json", "mcpServers"),
)


def configuration():
    servers, issues = [], []
    for app, relative, section in FILES:
        path = Path.home() / relative
        try:
            if not path.is_file():
                continue
            with path.open("rb") as source:
                raw = source.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError()
            parse = tomllib.loads if path.suffix == ".toml" else json.loads
            entries = parse(raw.decode("utf-8-sig")).get(section, {})
            if not isinstance(entries, dict) or len(entries) > 500:
                raise ValueError()
            servers.extend((app, name, settings) for name, settings in entries.items())
        except (OSError, ValueError, AttributeError, RecursionError):
            issues.append(app)
    return {"entries": servers, "issues": issues}


if __name__ == "__main__":
    # Private pipe only. The host maps settings to a redacted review before responding.
    print(json.dumps(configuration(), default=str))
