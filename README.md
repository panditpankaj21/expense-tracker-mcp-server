# Expense Tracker MCP (remote, uv + MongoDB)

## 1. Run locally
```bash
uv sync
cp .env.example .env        # fill MONGODB_URI and MCP_API_KEY
uv run server.py            # MCP endpoint: http://localhost:8000/mcp
```
Get a free MongoDB at https://www.mongodb.com/cloud/atlas (M0 cluster), or run
`docker run -d -p 27017:27017 mongo` and use `mongodb://localhost:27017`.

## 2. Test with MCP Inspector
```bash
npx @modelcontextprotocol/inspector
```
Transport: Streamable HTTP, URL `http://localhost:8000/mcp`,
header `Authorization: Bearer <MCP_API_KEY>`.

## 3. Use in Claude Desktop (local test)
Claude Desktop's config file speaks stdio, so bridge to the remote URL with `mcp-remote`
(Settings > Developer > Edit Config):
```json
{
  "mcpServers": {
    "expense-tracker": {
      "command": "npx",
      "args": ["mcp-remote", "http://localhost:8000/mcp",
               "--header", "Authorization:${AUTH}"],
      "env": { "AUTH": "Bearer YOUR_MCP_API_KEY" }
    }
  }
}
```
Restart Claude Desktop fully.

## 4. Deploy (make it truly remote)
Push this folder to GitHub, then deploy the Dockerfile on Render / Railway / Fly.io.
Set env vars `MONGODB_URI`, `MCP_API_KEY` (and allow the host's IPs in Atlas Network Access).
Your URL becomes `https://<your-app>/mcp`.

## Tools / Resources / Prompt
- Tools: add_expense, list_expenses, update_expense, delete_expense, summarize_expenses
- Resources: expenses://categories, expenses://recent, expenses://summary/{month}
- Prompt: monthly_review(month)
