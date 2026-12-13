"""Expense Tracker - a remote MCP server (Streamable HTTP) backed by MongoDB.

MCP has three building blocks, and this server uses all of them:
  * TOOLS     - actions the model can call (add / list / update / delete / summarize)
  * RESOURCES - read-only data the client can load as context (categories, monthly summary)
  * PROMPTS   - reusable prompt templates the user can pick (monthly_review)
"""

import datetime as dt
import json
import os

from bson import ObjectId
from bson.errors import InvalidId
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from pymongo import DESCENDING, AsyncMongoClient
from starlette.responses import JSONResponse, PlainTextResponse

load_dotenv()

MONGODB_URI = os.environ["MONGODB_URI"]          # required
DB_NAME = os.getenv("MONGODB_DB", "expense_tracker")
API_KEY = os.getenv("MCP_API_KEY", "")           # empty = no auth (local dev only!)
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8000"))

# stateless_http=True : every request is independent, so the server can run
#                       on any host / scale to many instances without session affinity.
# json_response=True  : reply with plain JSON instead of an SSE stream (simpler).
mcp = FastMCP(
    "Expense Tracker",
    host=HOST,
    port=PORT,
    stateless_http=True,
    json_response=True,
)

# --------------------------------------------------------------------------- #
# MongoDB helpers
# --------------------------------------------------------------------------- #
# One shared client for the whole process. (MongoDB clients are meant to be
# long-lived: they manage their own connection pool.) We create it lazily so it
# is born inside the running event loop.
_client: AsyncMongoClient | None = None
_indexed = False


async def expenses_col():
    global _client, _indexed
    if _client is None:
        _client = AsyncMongoClient(MONGODB_URI)
    col = _client[DB_NAME]["expenses"]
    if not _indexed:  # create indexes once; it is a no-op if they already exist
        await col.create_index([("date", DESCENDING)])
        await col.create_index("category")
        _indexed = True
    return col


def _ser(doc: dict) -> dict:
    """Mongo's ObjectId is not JSON-serialisable; expose it as a plain string 'id'."""
    doc["id"] = str(doc.pop("_id"))
    return doc


def _oid(expense_id: str) -> ObjectId:
    try:
        return ObjectId(expense_id)
    except (InvalidId, TypeError):
        raise ValueError(f"'{expense_id}' is not a valid expense id")


def _date(value: str) -> str:
    """Validate YYYY-MM-DD and return it normalised. Dates are stored as ISO strings,
    which sort and compare correctly in MongoDB range queries."""
    try:
        return dt.date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError(f"'{value}' is not a valid date, use YYYY-MM-DD")


def _range_filter(start_date: str | None, end_date: str | None, category: str | None = None) -> dict:
    q: dict = {}
    if start_date or end_date:
        q["date"] = {}
        if start_date:
            q["date"]["$gte"] = _date(start_date)
        if end_date:
            q["date"]["$lte"] = _date(end_date)
    if category:
        q["category"] = category.strip().lower()
    return q


async def _summary(start_date: str | None, end_date: str | None) -> dict:
    col = await expenses_col()
    pipeline = [
        {"$match": _range_filter(start_date, end_date)},
        {"$group": {"_id": "$category", "total": {"$sum": "$amount"}, "count": {"$sum": 1}}},
        {"$sort": {"total": -1}},
    ]
    rows = [r async for r in await col.aggregate(pipeline)]
    by_category = [
        {"category": r["_id"], "total": round(r["total"], 2), "count": r["count"]} for r in rows
    ]
    return {
        "start_date": start_date,
        "end_date": end_date,
        "grand_total": round(sum(r["total"] for r in by_category), 2),
        "expense_count": sum(r["count"] for r in by_category),
        "by_category": by_category,
    }


# --------------------------------------------------------------------------- #
# TOOLS  (the docstring + type hints become the schema the model sees)
# --------------------------------------------------------------------------- #
@mcp.tool()
async def add_expense(
    amount: float,
    category: str,
    description: str = "",
    date: str | None = None,
) -> dict:
    """Record a new expense.

    Args:
        amount: Positive amount spent, e.g. 349.50
        category: Short category such as food, transport, rent, fun
        description: Optional note, e.g. "Lunch with team"
        date: Date as YYYY-MM-DD. Defaults to today.
    """
    if amount <= 0:
        raise ValueError("amount must be greater than 0")
    doc = {
        "amount": round(amount, 2),
        "category": category.strip().lower(),
        "description": description.strip(),
        "date": _date(date) if date else dt.date.today().isoformat(),
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    col = await expenses_col()
    result = await col.insert_one(doc)
    doc["_id"] = result.inserted_id
    return _ser(doc)


@mcp.tool()
async def list_expenses(
    start_date: str | None = None,
    end_date: str | None = None,
    category: str | None = None,
    limit: int = 20,
) -> list[dict]:
    """List expenses, newest first. All filters are optional.

    Args:
        start_date: Include expenses on/after this date (YYYY-MM-DD)
        end_date: Include expenses on/before this date (YYYY-MM-DD)
        category: Only this category
        limit: Max rows to return (1-100, default 20)
    """
    limit = max(1, min(limit, 100))
    col = await expenses_col()
    cursor = col.find(_range_filter(start_date, end_date, category)).sort(
        [("date", DESCENDING), ("created_at", DESCENDING)]
    ).limit(limit)
    return [_ser(d) async for d in cursor]


@mcp.tool()
async def update_expense(
    expense_id: str,
    amount: float | None = None,
    category: str | None = None,
    description: str | None = None,
    date: str | None = None,
) -> dict:
    """Change fields of an existing expense. Only the fields you pass are updated.

    Args:
        expense_id: The 'id' returned by add_expense / list_expenses
        amount: New amount (> 0)
        category: New category
        description: New description
        date: New date (YYYY-MM-DD)
    """
    changes: dict = {}
    if amount is not None:
        if amount <= 0:
            raise ValueError("amount must be greater than 0")
        changes["amount"] = round(amount, 2)
    if category is not None:
        changes["category"] = category.strip().lower()
    if description is not None:
        changes["description"] = description.strip()
    if date is not None:
        changes["date"] = _date(date)
    if not changes:
        raise ValueError("nothing to update: pass at least one field")

    col = await expenses_col()
    updated = await col.find_one_and_update(
        {"_id": _oid(expense_id)}, {"$set": changes}, return_document=True
    )
    if updated is None:
        raise ValueError(f"no expense found with id {expense_id}")
    return _ser(updated)


@mcp.tool()
async def delete_expense(expense_id: str) -> str:
    """Permanently delete an expense by its id."""
    col = await expenses_col()
    result = await col.delete_one({"_id": _oid(expense_id)})
    if result.deleted_count == 0:
        raise ValueError(f"no expense found with id {expense_id}")
    return f"Deleted expense {expense_id}"


@mcp.tool()
async def summarize_expenses(
    start_date: str | None = None, end_date: str | None = None
) -> dict:
    """Total spending per category (and overall) for a date range. Dates are YYYY-MM-DD."""
    return await _summary(start_date, end_date)


# --------------------------------------------------------------------------- #
# RESOURCES  (read-only data addressed by URI)
# --------------------------------------------------------------------------- #
@mcp.resource("expenses://categories")
async def categories() -> str:
    """All categories you have used so far."""
    col = await expenses_col()
    cats = sorted(await col.distinct("category"))
    return json.dumps(cats)


@mcp.resource("expenses://recent")
async def recent() -> str:
    """The 10 most recent expenses."""
    col = await expenses_col()
    cursor = col.find().sort([("date", DESCENDING), ("created_at", DESCENDING)]).limit(10)
    return json.dumps([_ser(d) async for d in cursor], indent=2)


@mcp.resource("expenses://summary/{month}")
async def month_summary(month: str) -> str:
    """Spending summary for one month. {month} looks like 2026-12."""
    dt.datetime.strptime(month, "%Y-%m")  # validates the format
    data = await _summary(f"{month}-01", f"{month}-31")
    return json.dumps(data, indent=2)


# --------------------------------------------------------------------------- #
# PROMPTS  (templates a user can trigger from the client UI)
# --------------------------------------------------------------------------- #
@mcp.prompt()
def monthly_review(month: str) -> str:
    """Review one month of spending. month looks like 2026-12."""
    return (
        f"Use the summarize_expenses tool for {month}-01 to {month}-31, then list the "
        f"largest expenses with list_expenses. Give me a short review: where the money went, "
        f"anything unusual, and two concrete suggestions to spend less next month."
    )


# --------------------------------------------------------------------------- #
# HTTP app: MCP endpoint at /mcp, plus /health and optional bearer-token auth
# --------------------------------------------------------------------------- #
@mcp.custom_route("/health", methods=["GET"])
async def health(_request) -> PlainTextResponse:
    return PlainTextResponse("ok")


class BearerAuth:
    """Tiny ASGI middleware: require 'Authorization: Bearer <MCP_API_KEY>'."""

    def __init__(self, app, token: str):
        self.app, self.token = app, token

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and self.token and scope["path"] != "/health":
            auth = dict(scope["headers"]).get(b"authorization", b"").decode()
            if auth != f"Bearer {self.token}":
                resp = JSONResponse({"error": "unauthorized"}, status_code=401)
                return await resp(scope, receive, send)
        await self.app(scope, receive, send)


def build_app():
    return BearerAuth(mcp.streamable_http_app(), API_KEY)


if __name__ == "__main__":
    import uvicorn

    if not API_KEY:
        print("WARNING: MCP_API_KEY is not set - the server is open to anyone who can reach it.")
    uvicorn.run(build_app(), host=HOST, port=PORT)
