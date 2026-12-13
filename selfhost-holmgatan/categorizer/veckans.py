"""Veckans förslag: läser butikens erbjudanden (skärmbild eller PDF) med Claude
och föreslår rätter ur hushållets recept i RecipeSage.

GET  /veckans/              sidan
GET  /veckans/api/latest    senaste analysen
POST /veckans/api/analyze   kropp = bilden eller PDF:en (content-type anger vilket)

Kräver inloggning i RecipeSage: sidan skickar användarens token, som kontrolleras
mot RecipeSages API (users.getMe).
"""
import base64
import io
import json
import os
import threading
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import anthropic
import psycopg
from PIL import Image

HERE = Path(__file__).parent
MODEL = os.environ.get("CATEGORIZER_MODEL", "claude-opus-5-5")
STORE = os.environ.get("STORE_NAME", "ICA Maxi")
DATABASE_URL = os.environ.get("DATABASE_URL")
RECIPESAGE_API = os.environ.get("RECIPESAGE_API", "http://api:3000/")
INGREDIENTS_FILE = Path(os.environ.get("INGREDIENTS_FILE", "/config/ingredienser.md"))
RESULT_FILE = Path(os.environ.get("VECKANS_FILE", "/data/veckans.json"))
MAX_UPLOAD = 150 * 1024 * 1024
TILE_W, TILE_H, OVERLAP = 1200, 2000, 150

client = anthropic.Anthropic()
busy = threading.Lock()


def user_id(headers) -> str | None:
    auth = headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return None
    req = urllib.request.Request(RECIPESAGE_API + "trpc/users.getMe", headers={"authorization": auth})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)["result"]["data"]["id"]
    except Exception:
        return None


def image_tiles(data: bytes) -> list[dict]:
    """Skärmbilder av hela sidan är mycket höga: dela dem i bitar Claude kan läsa."""
    Image.MAX_IMAGE_PIXELS = None
    im = Image.open(io.BytesIO(data)).convert("RGB")
    if im.width > TILE_W:
        im = im.resize((TILE_W, round(im.height * TILE_W / im.width)))
    blocks, y = [], 0
    while y < im.height:
        tile = im.crop((0, y, im.width, min(im.height, y + TILE_H)))
        buf = io.BytesIO()
        tile.save(buf, "JPEG", quality=85)
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                    "data": base64.b64encode(buf.getvalue()).decode()}})
        y += TILE_H - OVERLAP
    if len(blocks) > 90:
        raise ValueError("Bilden är för lång. Filtrera på matkategorierna på ica.se och ta en ny skärmbild.")
    return blocks


def ask(system: str, content: list, schema: dict) -> dict:
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=32000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
        system=system,
        messages=[{"role": "user", "content": content}],
    ) as stream:
        response = stream.get_final_message()
    if response.stop_reason != "end_turn":
        raise RuntimeError(f"Claude avbröt (stop_reason={response.stop_reason})")
    return json.loads(next(b.text for b in response.content if b.type == "text"))


OFFERS_SCHEMA = {
    "type": "object",
    "properties": {
        "valid": {"type": "string"},
        "offers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "details": {"type": "string"},
                    "price": {"type": "string"},
                },
                "required": ["name", "details", "price"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["valid", "offers"],
    "additionalProperties": False,
}

SUGGESTIONS_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "recipe_id": {"type": "string"},
                    "title": {"type": "string"},
                    "why": {"type": "string"},
                    "offers_used": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["recipe_id", "title", "why", "offers_used"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "suggestions"],
    "additionalProperties": False,
}


def read_offers(data: bytes, ctype: str) -> dict:
    if ctype == "application/pdf":
        content = [{"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                   "data": base64.b64encode(data).decode()}}]
    else:
        content = image_tiles(data)
    content.append({"type": "text", "text": (
        "Bilderna är bitar av samma sida, uppifrån och ned, och kan överlappa. "
        "Lista varje erbjudande på mat och dryck en gång. Hoppa över allt som inte är livsmedel "
        "(leksaker, julpynt, hushållsartiklar, hygien). 'details' är märke, vikt, ursprung och villkor "
        "som Stammis, Max 1 köp eller ordinarie pris. 'price' är erbjudandepriset som det står, t.ex. "
        "'2 för 40 kr' eller '59 kr/kg'. 'valid' är perioden om den syns, annars tom sträng.")})
    return ask(f"Du läser veckans erbjudanden från {STORE} och svarar på svenska.", content, OFFERS_SCHEMA)


def recipes_for(uid: str) -> list[dict]:
    with psycopg.connect(DATABASE_URL, connect_timeout=5) as conn:
        rows = conn.execute(
            'select id, title, ingredients, rating, "lastMadeAt" from "Recipes" '
            'where "userId" = %s and folder = %s order by title', (uid, "main")
        ).fetchall()
    return [{"id": str(r[0]), "title": r[1], "ingredients": r[2], "rating": r[3],
             "lastMadeAt": r[4].date().isoformat() if r[4] else None} for r in rows]


def suggest(offers: dict, recipes: list[dict]) -> dict:
    recipe_text = "\n\n".join(
        f"id={r['id']} | {r['title']}"
        + (f" | betyg {r['rating']}" if r["rating"] else "")
        + (f" | senast lagad {r['lastMadeAt']}" if r["lastMadeAt"] else "")
        + "\n" + (r["ingredients"].strip() or "(inga ingredienser inlagda)")
        for r in recipes
    )
    registry = INGREDIENTS_FILE.read_text() if INGREDIENTS_FILE.exists() else ""
    system = (
        "Du hjälper en familj att planera veckans middagar utifrån butikens erbjudanden. Svara på svenska.\n"
        "Föreslå 6-8 rätter ur familjens egna recept där en eller flera huvudingredienser är på erbjudande; "
        "prioritera rätter där erbjudandet är en stor del av rätten (kött, fisk, grönsaker), och sprid ut "
        "proteinerna. Recept utan inlagda ingredienser kan föreslås om titeln visar att de passar. "
        "Lägg sedan till högst 2 nya idéer som inte finns bland recepten, med recipe_id som tom sträng. "
        "'why' är en mening om vilket erbjudande som gör rätten prisvärd just nu. "
        "'offers_used' är erbjudandenas namn exakt som i listan. 'summary' är en eller två meningar om veckan.\n\n"
        "Ingrediensregister (hur familjen skriver varor):\n" + registry
    )
    content = [{"type": "text", "text": "Veckans erbjudanden:\n" + json.dumps(offers, ensure_ascii=False)
                + "\n\nFamiljens recept:\n" + recipe_text}]
    result = ask(system, content, SUGGESTIONS_SCHEMA)
    ids = {r["id"] for r in recipes}
    for s in result["suggestions"]:
        if s["recipe_id"] not in ids:
            s["recipe_id"] = ""
    return result


def handle_veckans(method: str, path: str, headers, body: bytes) -> tuple[int, bytes, str]:
    path = path.split("?")[0]
    if method == "GET" and path in ("/veckans", "/veckans/"):
        return 200, (HERE / "veckans.html").read_bytes(), "text/html; charset=utf-8"

    uid = user_id(headers)
    if not uid:
        return 401, json.dumps({"error": "Logga in i RecipeSage först."}).encode(), "application/json"

    if method == "GET" and path == "/veckans/api/latest":
        latest = json.loads(RESULT_FILE.read_text()) if RESULT_FILE.exists() else None
        return 200, json.dumps(latest, ensure_ascii=False).encode(), "application/json"

    if method == "POST" and path == "/veckans/api/analyze":
        if not body or len(body) > MAX_UPLOAD:
            return 400, json.dumps({"error": "Ingen fil, eller filen är för stor."}).encode(), "application/json"
        if not busy.acquire(blocking=False):
            return 409, json.dumps({"error": "En analys pågår redan. Vänta en stund."}).encode(), "application/json"
        try:
            offers = read_offers(body, headers.get("content-type", "").split(";")[0])
            result = suggest(offers, recipes_for(uid))
            result["offers"] = offers["offers"]
            result["valid"] = offers["valid"]
            result["created"] = datetime.now(ZoneInfo("Europe/Stockholm")).strftime("%Y-%m-%d %H:%M")
            RESULT_FILE.parent.mkdir(parents=True, exist_ok=True)
            RESULT_FILE.write_text(json.dumps(result, ensure_ascii=False, indent=1))
            return 200, json.dumps(result, ensure_ascii=False).encode(), "application/json"
        except ValueError as e:
            return 400, json.dumps({"error": str(e)}).encode(), "application/json"
        except Exception as e:
            print("Veckans-fel:", repr(e))
            return 500, json.dumps({"error": "Något gick fel när Claude läste erbjudandena."}).encode(), "application/json"
        finally:
            busy.release()

    return 404, b"{}", "application/json"
