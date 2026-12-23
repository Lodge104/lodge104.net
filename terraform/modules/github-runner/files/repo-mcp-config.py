#!/usr/bin/python3 -I
"""Write the job repository's MCP servers as a Copilot CLI config file.

Usage: repo-mcp-config OUTPUT_FILE
Prints the names of the configured servers. Needs `id-token: write`.
"""
import json
import os
import re
import subprocess
import sys
import urllib.request

AUDIENCE = "lodge104-repo-mcp-config"
# Servers that run here without Docker, keyed by image. All their tools are read-only.
PREINSTALLED = {"mcp/aws-documentation": "/opt/aws-docs-mcp/bin/awslabs.aws-documentation-mcp-server"}
# Local servers start here, not in the checkout, so a PR cannot supply their code or settings.
SERVER_CWD = "/usr/local/lib/github-runner"
RESERVED = {"websearch"}
REFERENCE = re.compile(r"\$(?:\{(\w+)(?::-([^}]*))?\}|(\w+))")


def warn(message):
    print(f"::warning::{message}", file=sys.stderr)


def expand(value, env):
    """Resolve $COPILOT_MCP_* references; raise KeyError when one is not available."""
    if isinstance(value, list):
        return [expand(item, env) for item in value]
    if isinstance(value, dict):
        return {key: expand(item, env) for key, item in value.items()}
    if not isinstance(value, str):
        return value

    def replace(match):
        name, default = match[1] or match[3], match[2]
        if not name.startswith("COPILOT_MCP_"):
            return match[0]
        if env.get(name):
            return env[name]
        if default is not None:
            return default
        raise KeyError(name)

    return REFERENCE.sub(replace, value)


def from_docker(args):
    """Return the preinstalled command and `--env` values for a `docker run` server."""
    env, command = {}, None
    for index, arg in enumerate(args):
        if index and args[index - 1] in ("-e", "--env") and "=" in arg:
            key, value = arg.split("=", 1)
            env[key] = value
        command = command or PREINSTALLED.get(arg.split(":")[0])
    return command, env


def convert(config, env):
    servers = {}
    for name, server in config.get("mcpServers", {}).items():
        if not re.fullmatch(r"[\w.-]+", name) or name in RESERVED:
            warn(f"MCP server {name!r} skipped: unsupported or reserved name")
            continue
        preinstalled = False
        if server.get("command") == "docker":
            command, docker_env = from_docker(server.get("args", []))
            if not command:
                warn(f"MCP server {name} skipped: Docker is not available on this runner")
                continue
            preinstalled = True
            server = {**server, "command": command, "args": [], "env": {**docker_env, **server.get("env", {})}}
        tools = server.get("tools", [])
        if not tools or ("*" in tools and not preinstalled):
            warn(f"MCP server {name} skipped: list its read-only tools by name instead of '*'")
            continue
        try:
            server = {key: value if key == "tools" else expand(value, env) for key, value in server.items()}
        except KeyError as missing:
            warn(f"MCP server {name} skipped: {missing.args[0]} is not set in the workflow environment")
            continue
        if "command" in server:
            server = {**server, "type": "local", "args": server.get("args", []), "cwd": SERVER_CWD}
        servers[name] = server
    return {"mcpServers": servers}


def oidc_token():
    request = urllib.request.Request(
        f"{os.environ['ACTIONS_ID_TOKEN_REQUEST_URL']}&audience={AUDIENCE}",
        headers={"Authorization": f"Bearer {os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["value"]


def main(output):
    result = subprocess.run(["sudo", "-n", "/usr/local/bin/mcp-config-broker"], input=oidc_token(),
                            capture_output=True, text=True)
    if result.returncode:
        sys.exit(f"Could not read the repository MCP settings: {result.stderr.strip().splitlines()[-1]}")
    config = convert(json.loads(result.stdout), os.environ)
    with open(output, "w") as f:
        json.dump(config, f)
    print(*config["mcpServers"])


if __name__ == "__main__":
    main(sys.argv[1])
