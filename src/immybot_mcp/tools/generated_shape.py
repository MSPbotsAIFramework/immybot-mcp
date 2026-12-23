"""Paging text and withheld-field checks for generated ImmyBot tools."""
import json
import re
from typing import Any

from . import generated as G

SECRET_TOOLS = frozenset(G._gops.SECRET_TOOLS)
_PAGING = ("filter", "filters", "sort", "sorts", "group", "select", "pre_select", "total_summary", "group_summary", "search",
           "include", "query", "default_sort", "p_filter", "p_sort", "p_select", "p_group", "p_group_summary",
           "p_total_summary", "remote_select", "primary_key", "search_filter", "body")
_WITHHELD = re.compile(G.DROP_PATTERN.pattern + "|" + "|".join(re.escape(k.lower()) for k in sorted(G.DROP_FIELDS)), re.IGNORECASE)


async def guard(op: dict, kw: dict, _client: Any) -> str | None:
    """A filter, sort, grouping, selection or include must not name a withheld field: it would reveal it by matching."""
    for name in _PAGING:
        v = kw.get(name)
        if v is not None and _WITHHELD.search(re.sub(r"[\s_-]+", "", json.dumps(v) if not isinstance(v, str) else v)):
            return G.error_envelope("invalid_argument", f"{name} may not refer to a field that is withheld (password, secret, token or license value).")
    return None


def _rows(data: Any) -> list | None:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in ("data", "items", "results", "value"):
            if isinstance(data.get(k), list):
                return data[k]
    return None


def shape(op: dict, kw: dict, data: Any) -> str | None:
    if op["name"] in SECRET_TOOLS:  # the one place a secret is returned as the vendor sent it
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        if len(text) > G.MAX_CHARS:
            return json.dumps({"truncated": True, "partial": text[:G.MAX_CHARS], "note": "Cut at the size limit; ask for fewer rows with take and skip."}, ensure_ascii=False)
        return text
    if isinstance(data, dict) and "content_base64" in data and "sha256" in data:  # a small file: whole, or the hash would not match
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if op["method"] != "GET" and not any(p["py"] in ("take", "page_size") for p in op["params"]):
        return None
    rows = _rows(data)
    names = {p["py"] for p in op["params"]}
    out = json.loads(G.render(data))
    cut = (isinstance(out, dict) and out.get("truncated") is True and "partial" in out) or (rows is not None and len(rows) > G.MAX_ITEMS)
    notes = []
    if "take" in names:
        take, skip = kw.get("take"), kw.get("skip") or 0
        if cut:
            notes.append("This page was cut to fit. Repeat the same call with a smaller take (for example 25), keeping the same skip, to see every row.")
        total = data.get("totalCount") if isinstance(data, dict) else None
        more = (isinstance(total, int) and take and skip + len(rows or []) < total) or (take and rows is not None and len(rows) >= take)
        if more and take:
            notes.append(f"More rows may exist. For the next page repeat the same call with skip={skip + take}.")
    elif "page_size" in names:
        size, page = kw.get("page_size"), kw.get("page") or 1
        if cut:
            notes.append("This page was cut to fit. Repeat the same call with a smaller page_size (for example 25) to see every row.")
        if size and rows is not None and len(rows) >= size:
            notes.append(f"More rows may exist. For the next page repeat the same call with page={page + 1}.")
    elif cut:
        notes.append("This answer was cut to fit. Narrow it with the filters.")
    if not notes:
        return None
    if not isinstance(out, dict):
        out = {"data": out}
    out["paging"] = " ".join(notes)
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))
