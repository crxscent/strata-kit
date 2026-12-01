# Installing the Strata MCP server

Strata is a hosted remote MCP server. Nothing has to be installed or built.

- Endpoint: `https://stratatester.com/mcp` (Streamable HTTP)
- Free tier: works without an account or key, with daily limits.
- With a key from stratatester.com: `https://stratatester.com/mcp?key=<your-key>`; clients that support OAuth can use the plain endpoint and sign in.

Configuration for Cline (`cline_mcp_settings.json`):

```json
{
  "mcpServers": {
    "strata": {
      "type": "streamableHttp",
      "url": "https://stratatester.com/mcp"
    }
  }
}
```

Tools: `audit_system` (A-F grade of an MT5 expert advisor or signal trade history with red flags), `compare_systems`, `prop_chance` (chance to pass a prop-firm challenge), `list_prop_programmes`, `top_systems`.

To check the connection, ask: "List the prop programmes Strata knows."
