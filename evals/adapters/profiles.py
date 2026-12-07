"""Conservative CLI profiles. Unknown event schemas must not produce evidence."""
import json
import re

CLIENTS = {
    "codex": "codex", "claude-code": "claude", "gemini-cli": "gemini",
    "opencode": "opencode", "github-copilot": "copilot", "cursor": "cursor-agent",
}
SKILL_ROOTS = {
    "codex": ".agents", "claude-code": ".claude", "gemini-cli": ".gemini",
    "opencode": ".opencode", "github-copilot": ".github", "cursor": ".cursor",
}


def command(client, executable, model, last, prompt=None, version=None):
    if not isinstance(model, str) or not model.strip() or model.startswith("-"):
        raise ValueError("Explicit model required")
    if client == "codex":
        return [executable, "-a", "never", "-c", 'web_search="disabled"', "exec",
                "--json", "--sandbox", "read-only", "--ephemeral", "--ignore-user-config",
                "--skip-git-repo-check", "--model", model, "--output-last-message", str(last), "-"]
    if client == "claude-code":
        return [executable, "-p", "--output-format", "stream-json", "--verbose",
                "--no-session-persistence", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                "--permission-mode", "plan", "--setting-sources", "project", "--disallowedTools", "mcp__*",
                "--tools", "Read,Glob,Grep,Skill", "--model", model]
    if client == "gemini-cli":
        return [executable, "--approval-mode", "plan", "--sandbox", "--output-format", "stream-json", "--model", model]
    if not isinstance(prompt, str) or not prompt.startswith("Примени навык msp-humanizer."):
        raise ValueError("Canonical prompt required")
    if client == "opencode":
        return [executable, "run"] + (["--standalone"] if version and re.search(r"(?<!\d)2\.\d+\.\d+", version) else []) + ["--format", "json", "--model", model, prompt]
    if client == "github-copilot":
        return [executable, "--sandbox", "--no-auto-update", "--no-ask-user", "--disable-builtin-mcps",
                "--sync-session=off", "--available-tools=view,glob,grep", "--allow-tool=read",
                "--output-format=json", "--model", model, "--prompt", prompt]
    if client == "cursor":
        return [executable, "--print", "--mode", "ask", "--sandbox", "enabled", "--output-format", "stream-json", "--model", model, prompt]
    raise ValueError("Unknown client")


def opencode_config(version):
    match = re.search(r"(?<!\d)([12])\.\d+\.\d+", version)
    if not match:
        raise ValueError("Unsupported OpenCode major version")
    if match[1] == "1":
        return {"permission": {"*": "deny", "read": "allow", "glob": "allow", "grep": "allow", "skill": "allow"}, "mcp": {}}
    return {"permissions": [{"action": "*", "resource": "*", "effect": "deny"}] +
            [{"action": x, "resource": "*", "effect": "allow"} for x in ("read", "glob", "grep", "skill")], "mcp": {}}


def one_session(values):
    if not values or any(not isinstance(s, str) or not s.strip() for s in values) or len(set(values)) != 1:
        raise ValueError("Session identity unavailable or inconsistent")
    return values[0]


def final_text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Empty final response")
    return value


def events(data, client):
    if client not in CLIENTS:
        raise ValueError("Unknown client")
    rows = [json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip()]
    if not rows or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Invalid event stream")
    if any(r.get("type") in ("error", "turn.failed", "session.error") for r in rows):
        raise ValueError("Failed or ambiguous turn")
    if client == "codex":
        session = one_session([r.get("thread_id") for r in rows if r.get("type") == "thread.started"])
        if rows[-1].get("type") != "turn.completed":
            raise ValueError("No completed turn")
        return session, None
    if client in ("claude-code", "cursor"):
        results = [r for r in rows if r.get("type") == "result"]
        if len(results) != 1 or results[0] is not rows[-1] or results[0].get("is_error") is not False or results[0].get("subtype") != "success":
            raise ValueError("No successful result")
        return one_session([r["session_id"] for r in rows if "session_id" in r]), final_text(results[0].get("result"))
    if client == "gemini-cli":
        session = one_session([r.get("session_id") for r in rows if r.get("type") == "init"])
        if rows[-1].get("type") != "result" or rows[-1].get("status") != "success":
            raise ValueError("No successful result")
        chunks = []
        for row in rows:
            if row.get("type") in ("tool_use", "tool_result"):
                chunks = []
            elif row.get("type") == "message" and row.get("role") == "assistant":
                value = row.get("content")
                if not isinstance(value, str):
                    raise ValueError("Invalid message content")
                if row.get("delta") is True:
                    chunks.append(value)
                elif row.get("delta") is False or "delta" not in row:
                    chunks = [value]
                else:
                    raise ValueError("Invalid delta marker")
        return session, final_text("".join(chunks))
    if client == "opencode":
        session = one_session([r["sessionID"] for r in rows if "sessionID" in r])
        last = rows[-1]
        if last.get("type") != "step_finish" or last.get("part", {}).get("reason") != "stop":
            raise ValueError("No confirmed terminal step")
        message_id = last["part"].get("messageID")
        if not isinstance(message_id, str) or not message_id:
            raise ValueError("Missing final message identity")
        chunks = [r["part"]["text"] for r in rows if r.get("type") == "text" and r.get("part", {}).get("messageID") == message_id]
        return session, final_text("".join(chunks))
    # Copilot JSONL: accept the explicit session-start/assistant-message/idle shape only.
    session = one_session([r.get("data", {}).get("sessionId") for r in rows if r.get("type") == "session.start"])
    if rows[-1].get("type") not in ("session.idle", "session.end", "assistant.turn_end"):
        raise ValueError("No confirmed terminal event")
    messages = [r.get("data", {}) for r in rows if r.get("type") == "assistant.message"]
    if not messages or messages[-1].get("toolRequests"):
        raise ValueError("No final assistant message")
    return session, final_text(messages[-1].get("content"))
