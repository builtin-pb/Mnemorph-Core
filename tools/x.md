# Reading and searching X posts

[x_mcp.py](x_mcp.py) is an MCP server that lets agents read and search X (Twitter) posts. It uses only the Python standard library: no third-party packages, no browser and no X account sign-in. It never posts.

| Tool | What it does | Cost |
|---|---|---|
| `x_read` | One post by URL or id: author, date, engagement, full text, media links, quoted post, community note, poll, full X Article text, and the posts it replies to. | Free (the public FxTwitter API, falling back to X's embed endpoint) |
| `x_thread` | A whole thread: the root and the author's later posts in order, plus top replies if asked. | X API, about $0.005 per post returned |
| `x_search` | X search syntax (`from:`, `url:`, `lang:`, `-is:retweet`, `conversation_id:`...), over the last 7 days or the full archive. | X API, about $0.005 per post returned, at least 10 per call |

Web search engines index almost no X posts, so agents need `x_search` to find posts themselves; `x_read` covers links someone gives them.

## Install

```sh
claude mcp add --scope user x -- python3 -I <framework root>/tools/x_mcp.py
```

Remove it with `claude mcp remove --scope user x`. Only sessions started afterwards get the tools. An agent without MCP runs the same tools from the shell: `python3 tools/x_mcp.py x_read '{"post": "<url>"}'`.

## Enable search

1. At [console.x.com](https://console.x.com), create a developer app, buy pay-per-use credits and set a spending limit per billing cycle.
2. Store the app's Bearer token in the macOS Keychain; the command prompts for it, so it stays out of shell history:

   ```sh
   security add-generic-password -U -a "$USER" -s x-api-bearer -w
   ```

Alternatively, set `X_BEARER_TOKEN` in the server's environment. The server never prints the token.

A ledger at `~/.local/state/x-mcp/usage.json` counts posts fetched per UTC day and refuses calls past `X_DAILY_POST_CAP` (default 1000 posts, about $5), so a looping agent cannot drain the credits; X's spending limit is the hard cap.

## Limits

- `x_read` depends on FxTwitter, a free third-party service. Its fallback returns less: no articles and no polls.
- X's pricing page does not say whether author objects returned alongside search results are billed separately ($0.010 each, not billed again within a UTC day), so each result reports both counts.
- Protected accounts and deleted posts cannot be read.
- [The tests](tests/test_x_mcp.py) use fake responses; they check formatting, reply chains, thread assembly, the search window and the daily cap, not X's live behaviour.
