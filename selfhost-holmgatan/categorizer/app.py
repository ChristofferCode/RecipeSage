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

HERE = Path(__file__).parent
SECTIONS = [s.strip() for s in (HERE / "sektioner.txt").read_text().splitlines() if s.strip()]
INGREDIENTS_FILE = Path(os.environ.get("INGREDIENTS_FILE", "/config/ingredienser.md"))
CACHE_FILE = Path(os.environ.get("CACHE_FILE", "/data/cache.json"))
MODEL = os.environ.get("CATEGORIZER_MODEL", "claude-opus-5-5")
STORE = os.environ.get("STORE_NAME", "ICA Maxi")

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
        "Välj för varje vara den avdelning där den normalt står i en stor svensk ICA-butik. "
        "Tänk på var varan faktiskt säljs: ingefära, chili och färska örter är frukt & grönt; "
        "sesamolja och vinäger är oljor, vinäger & såser; soja, kokosmjölk, tortillas och currypasta är världens mat; "
        "torkade kryddor är kryddor; vatten från kranen och annat som inte köps väljer du 'uncategorized'.\n\n"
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


def categorize(items: list[str]) -> list[str]:
    keys = [key(i) for i in items]
    missing = sorted({k for k in keys if k not in cache})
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
    return [cache.get(k, "uncategorized") for k in keys]


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path.rstrip("/") != "/categorize":
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        items = [str(i) for i in body.get("items", [])]
        out = json.dumps({"results": [{"category": c} for c in categorize(items)]}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
