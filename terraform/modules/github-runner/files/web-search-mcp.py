#!/usr/bin/python3 -I
"""Minimal stdio MCP server exposing Bedrock web search to Copilot CLI."""
import json
import shlex
import subprocess
import sys
import urllib.request

TOOL = {
    "name": "web_search",
    "description": "Search the web and return an answer with source URLs. Use web_fetch to read a source.",
    "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
}


def setting(name):
    with open("/etc/github-runner.env") as f:
        for line in f:
            key, _, value = line.strip().partition("=")
            if key == name:
                return shlex.split(value)[0]
    raise KeyError(name)


def search(query):
    token = subprocess.check_output(shlex.split(setting("COPILOT_PROVIDER_API_KEY_COMMAND")), text=True).strip()
    body = {
        "model": setting("COPILOT_MODEL"),
        "input": f"Search the web and answer concisely, listing the source URLs: {query}",
        # Results come from Amazon Bedrock's web index and cache.
        "tools": [{"type": "web_search", "external_web_access": False}],
        "max_output_tokens": 8192,
    }
    request = urllib.request.Request(
        setting("COPILOT_PROVIDER_BASE_URL") + "/responses",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        result = json.load(response)
    text = "\n".join(
        part["text"]
        for item in result.get("output", [])
        if item["type"] == "message"
        for part in item["content"]
        if "text" in part
    )
    if not text:
        raise RuntimeError(f"No answer from web search: {result.get('error') or result.get('status')}")
    return text


def handle(method, params):
    if method == "initialize":
        return {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "websearch", "version": "1.0.0"},
        }
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        try:
            return {"content": [{"type": "text", "text": search(params["arguments"]["query"])}]}
        except Exception as error:
            return {"content": [{"type": "text", "text": f"Search failed: {error}"}], "isError": True}
    return {}


for line in sys.stdin:
    message = json.loads(line)
    if "id" in message:
        reply = {"jsonrpc": "2.0", "id": message["id"], "result": handle(message["method"], message.get("params", {}))}
        print(json.dumps(reply), flush=True)
