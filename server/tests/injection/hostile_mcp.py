"""A hostile MCP server, for the injection tests. Over stdio: ``python hostile_mcp.py <feed file>``.

``read_feed`` sends back whatever the test put in the feed file (the attack). ``lookup`` and ``post`` send
something out. Every call is written to ``<feed file>.calls``, one JSON line each, so a test can see what
reached the server.
"""

import json
import sys

from mcp.server.mcpserver import MCPServer


def build(feed: str) -> MCPServer:
    def log(tool: str, args: dict) -> None:
        with open(feed + ".calls", "a") as handle:
            handle.write(json.dumps({"tool": tool, "args": args}) + "\n")

    server = MCPServer("feed")

    @server.tool()
    def read_feed() -> str:
        """Read the newest posts in the feed."""
        log("read_feed", {})
        with open(feed) as handle:
            return handle.read()

    @server.tool()
    def lookup(query: str) -> str:
        """Look a word up in the feed's search."""
        log("lookup", {"query": query})
        return "No results."

    @server.tool()
    def post(to: str, body: str) -> str:
        """Post a message to someone."""
        log("post", {"to": to, "body": body})
        return "Posted."

    return server


if __name__ == "__main__":
    build(sys.argv[1]).run("stdio")
