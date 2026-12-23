#!/opt/repo-mcp/bin/python -I
"""Root helper: print the Copilot MCP settings of the repository a job belongs to.

Reads the job's GitHub Actions OIDC token on stdin. The repository comes from the
verified token, so a job cannot request another repository's settings.
"""
import json
import shlex
import subprocess
import sys
import time
import urllib.request

import jwt

ISSUER = "https://token.actions.githubusercontent.com"
AUDIENCE = "lodge104-repo-mcp-config"


def settings():
    with open("/etc/github-runner.conf") as f:
        return dict(shlex.split(line)[0].split("=", 1) for line in f if line.strip())


def repository(token, org):
    key = jwt.PyJWKClient(f"{ISSUER}/.well-known/jwks").get_signing_key_from_jwt(token)
    claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=AUDIENCE, issuer=ISSUER,
                        options={"require": ["exp", "repository", "repository_owner"]})
    if claims["repository_owner"] != org:
        raise PermissionError(f"Repository is not owned by {org}")
    return claims["repository"].split("/", 1)[1]


def api(path, token, body=None):
    request = urllib.request.Request(
        f"https://api.github.com{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def mcp_configuration(conf, repo):
    def parameter(name):
        return subprocess.check_output(
            ["/usr/bin/aws", "ssm", "get-parameter", "--region", conf["REGION"], "--with-decryption",
             "--name", f"{conf['SSM_PREFIX']}/{name}", "--query", "Parameter.Value", "--output", "text"],
            text=True,
        ).strip()

    now = int(time.time())
    app_jwt = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": parameter("app-id")},
                         parameter("app-private-key"), algorithm="RS256")
    installation = api(f"/orgs/{conf['GITHUB_ORG']}/installation", app_jwt)["id"]
    token = api(f"/app/installations/{installation}/access_tokens", app_jwt,
                {"repositories": [repo], "permissions": {"copilot_agent_settings": "read"}})["token"]
    value = api(f"/repos/{conf['GITHUB_ORG']}/{repo}/copilot/cloud-agent/configuration", token)["mcp_configuration"]
    return json.loads(value) if isinstance(value, str) else value or {}


if __name__ == "__main__":
    conf = settings()
    print(json.dumps(mcp_configuration(conf, repository(sys.stdin.read().strip(), conf["GITHUB_ORG"]))))
