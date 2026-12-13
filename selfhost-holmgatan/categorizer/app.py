"""Kategoriserar inköpslisteposter efter avdelningar i butiken med Claude.

Ersätter RecipeSages grocery-categorizer (samma API):
POST /categorize {"items": ["2 tsk sesamolja", ...]} -> {"results": [{"category": "..."}]}
Svarar med en avdelning ur sektioner.txt, eller "uncategorized".
"""
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import anthropic
import psycopg

HERE = Path(__file__).parent
SECTIONS = [s.strip() for s in (HERE / "sektioner.txt").read_text().splitlines() if s.strip()]
INGREDIENTS_FILE = Path(os.environ.get("INGREDIENTS_FILE", "/config/ingredienser.md"))
CACHE_FILE = Path(os.environ.get("CACHE_FILE", "/data/cache.json"))
MODEL = os.environ.get("CATEGORIZER_MODEL", "claude-opus-5-5")
STORE = os.environ.get("STORE_NAME", "ICA Maxi")
DATABASE_URL = os.environ.get("DATABASE_URL")

client = anthropic.Anthropic()
lock = threading.Lock()
cache: dict[str, str] = json.loads(CACHE_FILE.read_text()) if CACHE_FILE.exists() else {}

# Mängd och enhet i början av raden påverkar inte avdelningen.
LEADING = re.compile(
    r"^[\d\s.,/½¼¾⅓⅔-]*(st|g|kg|hg|dl|cl|ml|l|msk|tsk|krm|krm\.|förp|paket|burk|burkar|påse|klyftor|knippe)?\s+",
    re.I,
)


def key(item: str) -> str:
    s = re.sub(r"\(.*?\)", "", item.lower()).strip()
    return LEADING.sub("", s).strip() or s


def system_prompt() -> str:
    text = (
        f"Du sorterar varor på en svensk inköpslista efter avdelning i butiken {STORE}.\n"
        "Om varan (eller ett av dess andra skrivsätt) finns i hushållets ingrediensregister nedan, "
        "välj registrets kategori. Annars väljer du den avdelning där varan normalt står i en stor svensk ICA-butik. "
        "Använd 'uncategorized' bara när ingen avdelning passar alls.\n\n"
        "Avdelningar:\n" + "\n".join(f"- {s}" for s in SECTIONS)
    )
    if INGREDIENTS_FILE.exists():
        text += (
            "\n\nHushållets ingrediensregister (namn och kategori). Använd det som stöd för vad varorna är:\n\n"
            + INGREDIENTS_FILE.read_text()
        )
    return text


def ask_claude(items: list[str]) -> list[str]:
    schema = {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "index": {"type": "integer"},
                        "section": {"type": "string", "enum": SECTIONS + ["uncategorized"]},
                    },
                    "required": ["index", "section"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["results"],
        "additionalProperties": False,
    }
    numbered = "\n".join(f"{i}: {it}" for i, it in enumerate(items))
    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        cache_control={"type": "ephemeral"},
        system=system_prompt(),
        messages=[{"role": "user", "content": f"Kategorisera varje rad (index: vara):\n{numbered}"}],
    )
    if response.stop_reason != "end_turn":
        raise RuntimeError(f"stop_reason={response.stop_reason}")
    text = next(b.text for b in response.content if b.type == "text")
    by_index = {r["index"]: r["section"] for r in json.loads(text)["results"]}
    return [by_index.get(i, "uncategorized") for i in range(len(items))]


def manual_choices() -> dict[str, str]:
    """Avdelningar som någon har valt för hand i en inköpslista (senaste valet vinner).

    RecipeSage sparar automatiska kategorier som "::namn" och manuella som "namn".
    """
    if not DATABASE_URL:
        return {}
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=5) as conn:
            rows = conn.execute(
                'select title, "categoryTitle" from "ShoppingListItems" '
                'where "categoryTitle" is not null and "categoryTitle" not like \'::%\' '
                'order by "updatedAt"'
            ).fetchall()
        return {key(title): category for title, category in rows}
    except Exception as e:
        print("Databasfel:", repr(e))
        return {}


def categorize(items: list[str]) -> list[str]:
    keys = [key(i) for i in items]
    manual = manual_choices()
    missing = sorted({k for k in keys if k not in cache and k not in manual})
    if missing:
        try:
            for k, section in zip(missing, ask_claude(missing)):
                if section != "uncategorized":
                    cache[k] = section
            with lock:
                CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                tmp = CACHE_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True))
                tmp.replace(CACHE_FILE)
        except Exception as e:  # RecipeSage ska inte krascha om Claude inte svarar
            print("Claude-fel:", repr(e))
    return [manual.get(k) or cache.get(k, "uncategorized") for k in keys]


from veckans import handle_veckans  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("content-length", 0))
        if self.path.startswith("/veckans/"):
            return self._send(*handle_veckans("POST", self.path, self.headers, self.rfile.read(length)))
        if self.path.rstrip("/") != "/categorize":
            return self._send(404, b"{}")
        body = json.loads(self.rfile.read(length) or b"{}")
        items = [str(i) for i in body.get("items", [])]
        self._send(200, json.dumps({"results": [{"category": c} for c in categorize(items)]}).encode())

    def do_GET(self):
        if self.path.startswith("/veckans"):
            return self._send(*handle_veckans("GET", self.path, self.headers, b""))
        self._send(200, b"ok", "text/plain")


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
