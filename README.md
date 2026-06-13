# Smithers Gmail MCP Server

Exposes your Gmail and Google Calendar to an agent as MCP tools --- the same
read / send / calendar functions Smithers uses, repackaged as a connector for the
Smithers agent (session 6).

Tools: `list_inbox`, `get_message`, `search_inbox`, `list_calendar`,
`add_calendar_event`, `send_email`. The agent is configured not to call
`send_email` --- sending is a human action in the agent's Outbox.

## Setup

You already did the hard part if you set up the Smithers Gmail skill. Copy your
`credentials.json` and `token_<account>.pickle` files into this folder.

```
pip install -r requirements.txt
export ACCOUNTS='{"personal":"you@gmail.com","work":"you@yourorg.com"}'
python gmail_mcp.py            # serves on http://localhost:8800/mcp
```

If you have no token files yet, the first run opens a browser to authenticate
each account (you need `credentials.json` from a Google Cloud OAuth client ---
see the Smithers Gmail skill for how to create it).

## Connect it to the Smithers agent

In the Smithers agent, set the `gmail` connector's URL to your machine. The agent
runs in a container, so reach your host with `host.docker.internal`:

```
http://host.docker.internal:8800/mcp
```

Toggle the connector on. The agent now reads your real inbox and calendar and
drafts replies; you send them from the Outbox.
