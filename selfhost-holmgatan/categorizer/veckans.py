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


def ask(system: str, content: list, schema: dict, tools: list | None = None) -> dict:
    messages = [{"role": "user", "content": content}]
    extra = {"tools": tools} if tools else {}
    for _ in range(5):  # webbsökning kan pausa svaret (pause_turn); fortsätt då
        with client.beta.messages.stream(
            model=MODEL,
            max_tokens=32000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
            system=system,
            messages=messages,
            **extra,
        ) as stream:
            response = stream.get_final_message()
        if response.stop_reason == "pause_turn":
            messages = messages + [{"role": "assistant", "content": response.content}]
            continue
        break
    if response.stop_reason != "end_turn":
        raise RuntimeError(f"Claude avbröt (stop_reason={response.stop_reason})")
    return json.loads([b.text for b in response.content if b.type == "text"][-1])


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
                    "url": {"type": "string"},
                    "title": {"type": "string"},
                    "why": {"type": "string"},
                    "offers_used": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["recipe_id", "url", "title", "why", "offers_used"],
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
        "Lägg sedan till 2-3 nya idéer som inte finns bland recepten, med recipe_id som tom sträng. "
        "För varje ny idé: sök upp ett riktigt svenskt recept på webben och ange receptsidans adress i 'url' "
        "(en sida med ett enda recept, inte en lista eller kategori). Titeln ska vara receptets namn på sidan. "
        "För familjens egna recept är 'url' tom sträng. "
        "'why' är en mening om vilket erbjudande som gör rätten prisvärd just nu. "
        "'offers_used' är erbjudandenas namn exakt som i listan. 'summary' är en eller två meningar om veckan.\n\n"
        "Ingrediensregister (hur familjen skriver varor):\n" + registry
    )
    content = [{"type": "text", "text": "Veckans erbjudanden:\n" + json.dumps(offers, ensure_ascii=False)
                + "\n\nFamiljens recept:\n" + recipe_text}]
    tools = [{"type": "web_search_20260318", "name": "web_search", "max_uses": 8,
              "allowed_domains": RECIPE_SITES, "user_location": {"type": "approximate", "country": "SE"}}]
    result = ask(system, content, SUGGESTIONS_SCHEMA, tools)
    ids = {r["id"] for r in recipes}
    for s in result["suggestions"]:
        if s["recipe_id"] not in ids:
            s["recipe_id"] = ""
        if s["recipe_id"]:
            s["url"] = ""
    return result


# Svenska receptsajter som RecipeSage kan importera från (ica.se spärrar servern).
RECIPE_SITES = ["koket.se", "arla.se", "tasteline.com", "recepten.se", "zeta.nu",
                "godare.se", "mittkok.expressen.se", "zeinaskitchen.se", "lindahls.se"]


def api(method: str, path: str, auth: str, body=None, timeout=90):
    req = urllib.request.Request(
        RECIPESAGE_API + path, method=method, headers={"authorization": auth, "content-type": "application/json"},
        data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    return data["result"]["data"] if "result" in data else data


REVIEW_FIELDS = ["title", "description", "yield", "activeTime", "totalTime", "ingredients", "instructions", "notes"]


def fetch_html(url: str) -> str:
    if not url.startswith(("http://", "https://")):
        raise ValueError("Ogiltig länk.")
    req = urllib.request.Request(url, headers={"user-agent": "Mozilla/5.0 (RecipeSage Holmgatan)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read(5_000_000).decode(r.headers.get_content_charset() or "utf-8", "replace")


def page_images(url: str, first: str = "") -> list[str]:
    """Bilder på sidan som kan illustrera receptet: delningsbilden och stora bilder,
    utan ikoner, avatarer och liknande."""
    from html.parser import HTMLParser
    from urllib.parse import urljoin
    found = [first] if first else []
    skip_words = ("avatar", "gravatar", "logo", "icon", "pinit", "pidgets", "emoji", "badge", "sprite",
                  "instagram-feed", "yummly", "/plugins/", "pixel", "spinner", "placeholder")

    def add(src: str | None, width: str | None = None):
        if not src or src.startswith("data:"):
            return
        src = urljoin(url, src.strip().split(" ")[0])
        low = src.lower()
        if any(w in low for w in skip_words) or low.split("?")[0].endswith((".svg", ".gif")):
            return
        if width and width.isdigit() and int(width) < 300:
            return
        if src not in found:
            found.append(src)

    class Images(HTMLParser):
        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == "meta" and a.get("property") in ("og:image", "og:image:url") or a.get("name") == "twitter:image":
                add(a.get("content"))
            elif tag == "img":
                srcset = a.get("data-lazy-srcset") or a.get("data-srcset") or a.get("srcset")
                best = None
                if srcset:  # största varianten
                    parts = [p.strip().split() for p in srcset.split(",") if p.strip()]
                    parts = [p for p in parts if len(p) == 2 and p[1].endswith("w") and p[1][:-1].isdigit()]
                    if parts:
                        best = max(parts, key=lambda p: int(p[1][:-1]))[0]
                add(best or a.get("data-lazy-src") or a.get("data-src") or a.get("src"), a.get("width"))

    Images().feed(fetch_html(url))
    return found[:16]


def page_text(url: str) -> str:
    """Sidans synliga text, för sidor där RecipeSage inte hittar något recept."""
    from html.parser import HTMLParser
    html = fetch_html(url)

    class Text(HTMLParser):
        skip_tags = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "iframe"}

        def __init__(self):
            super().__init__()
            self.parts, self.skip = [], 0

        def handle_starttag(self, tag, attrs):
            if tag in self.skip_tags:
                self.skip += 1
            elif tag in ("p", "li", "br", "div", "h1", "h2", "h3", "h4", "tr"):
                self.parts.append("\n")

        def handle_endtag(self, tag):
            if tag in self.skip_tags and self.skip:
                self.skip -= 1

        def handle_data(self, data):
            if not self.skip and data.strip():
                self.parts.append(data.strip() + " ")

    t = Text()
    t.feed(html)
    lines = [ln.strip() for ln in "".join(t.parts).splitlines() if ln.strip()]
    return "\n".join(lines)[:60000]


def review_recipe(recipe: dict) -> dict:
    """Granska ett hämtat recept: likrikta ingredienserna och rätta uppenbara fel.
    Hittade RecipeSage inget recept på sidan läser Claude det ur sidans text.
    Svarar med fälten (ändrade eller inte) och en lista över ändringarna."""
    registry = INGREDIENTS_FILE.read_text() if INGREDIENTS_FILE.exists() else ""
    original = {f: (recipe.get(f) or "") for f in REVIEW_FIELDS}
    content = [{"type": "text", "text": json.dumps(original, ensure_ascii=False)}]
    extract = not original["ingredients"].strip() and not original["instructions"].strip() and recipe.get("url")
    if extract:
        content.append({"type": "text", "text":
            "RecipeSage hittade inget recept på sidan, så fälten ovan är tomma. Läs receptet ur sidans text nedan och "
            "fyll i fälten (sedan likriktat och rättat som vanligt). Skriv först i changes att receptet lästes direkt "
            "från sidans text. Finns inget recept på sidan: lämna ingredients och instructions tomma.\n\n"
            "Sidans text:\n" + page_text(str(recipe["url"]))})
    result = ask(
        "Du granskar recept som en familj just har hämtat från en webbsida till sin receptbok (RecipeSage). "
        "Gör två saker:\n"
        "1. Likrikta ingredienslistan: följ skrivreglerna och använd registrets namn exakt. Finns en vara inte i "
        "registret, skriv den enligt samma regler. En ingrediens per rad. Rubrikrader (t.ex. 'Sås') får stå kvar "
        "som egna rader.\n"
        "2. Rätta uppenbara fel från hämtningen: skräptext (reklam, 'Skriv ut', betyg, kommentarer, länktexter), "
        "dubblerade rader, trasiga tecken, ihopslagna eller avhuggna rader, steg i fel fält, mängder som blivit "
        "fel (t.ex. '1 00 g'), och ingredienser som instruktionerna använder men som saknas i listan om mängden "
        "framgår av texten. Behåll receptets språk och stil, skriv inte om det i onödan och hitta inte på "
        "mängder. Instruktionerna: ett steg per rad.\n"
        "Svara med alla fälten, ändrade eller inte. I changes listar du varje ändring på svenska, kort och "
        "konkret (t.ex. 'Bytte \"vetemjöl special\" mot \"vetemjöl\"', 'Tog bort reklamtext ur instruktionerna'). "
        "Slå ihop många likartade namnbyten till en rad med exempel. Tom lista om inget behövde ändras.\n\n"
        + registry,
        content,
        {"type": "object", "properties": {
            **{f: {"type": "string"} for f in REVIEW_FIELDS},
            "changes": {"type": "array", "items": {"type": "string"}}},
         "required": REVIEW_FIELDS + ["changes"], "additionalProperties": False},
    )
    result["title"] = result["title"][:254]
    return result


def import_recipe(url: str, auth: str) -> str:
    from urllib.parse import quote, urlparse
    clip = api("GET", "clip?url=" + quote(url, safe=""), auth)
    image_ids = []
    if clip.get("imageURL"):
        try:
            image_ids = [api("POST", "trpc/images.createRecipeImageFromUrl", auth, {"url": clip["imageURL"]})["id"]]
        except Exception as e:
            print("Bildfel:", repr(e))
    recipe = {
        "title": clip["title"][:254], "description": clip.get("description") or "", "yield": clip.get("yield") or "",
        "activeTime": clip.get("activeTime") or "", "totalTime": clip.get("totalTime") or "",
        "source": urlparse(url).hostname.removeprefix("www."), "url": url, "notes": clip.get("notes") or "",
        "ingredients": clip.get("ingredients") or "", "instructions": clip.get("instructions") or "",
        "rating": None, "folder": "main", "labelIds": [], "imageIds": image_ids,
    }
    reviewed = review_recipe(recipe)
    changes = reviewed.pop("changes")
    recipe.update(reviewed)
    if not recipe["ingredients"].strip() or not recipe["title"].strip():
        raise ValueError("Receptet gick inte att läsa från sidan.")
    return api("POST", "trpc/recipes.createRecipe", auth, recipe)["id"], changes


ONBOARDED_FILE = Path(os.environ.get("ONBOARDED_FILE", "/data/onboarded.json"))


def onboard_new_users():
    """Nya användare (t.ex. via inbjudningslänken) läggs till på alla befintliga
    inköpslistor och måltidsplaner. Varje användare hanteras en gång, så den som
    senare tas bort från en lista läggs inte tillbaka."""
    with psycopg.connect(DATABASE_URL) as conn:
        users = {str(r[0]) for r in conn.execute(
            """SELECT id FROM "Users" WHERE email <> 'assistant@recipesage.com'""")}
        if not ONBOARDED_FILE.exists():  # första gången: de som finns är redan hanterade
            ONBOARDED_FILE.write_text(json.dumps(sorted(users)))
            return
        done = set(json.loads(ONBOARDED_FILE.read_text()))
        for uid in sorted(users - done):
            for table, col, parent in (("ShoppingList_Collaborators", "shoppingListId", "ShoppingLists"),
                                       ("MealPlan_Collaborators", "mealPlanId", "MealPlans")):
                conn.execute(
                    f'INSERT INTO "{table}" (id, "{col}", "userId", "updatedAt") '
                    f'SELECT gen_random_uuid(), p.id, %s::uuid, now() FROM "{parent}" p WHERE p."userId" <> %s::uuid '
                    f'ON CONFLICT DO NOTHING', (uid, uid))
            conn.commit()
            print("Ny användare tillagd på befintliga listor:", uid, flush=True)
            done.add(uid)
            ONBOARDED_FILE.write_text(json.dumps(sorted(done)))


def onboard_loop():
    import time
    while True:
        try:
            onboard_new_users()
        except Exception as e:
            print("Onboarding-fel:", repr(e), flush=True)
        time.sleep(120)


if DATABASE_URL:
    threading.Thread(target=onboard_loop, daemon=True).start()


def handle_veckans(method: str, path: str, headers, body: bytes) -> tuple[int, bytes, str]:
    path = path.split("?")[0]
    if method == "GET" and path in ("/veckans", "/veckans/"):
        return 200, (HERE / "veckans.html").read_bytes(), "text/html; charset=utf-8"

    uid = user_id(headers)
    if not uid:
        return 401, json.dumps({"error": "Logga in i RecipeSage först."}).encode(), "application/json"

    if method == "GET" and path == "/veckans/api/users":
        # Alla andra användare: nya inköpslistor och måltidsplaner delas med hela familjen.
        with psycopg.connect(DATABASE_URL) as conn:
            ids = [str(r[0]) for r in conn.execute(
                """SELECT id FROM "Users" WHERE id <> %s AND email <> 'assistant@recipesage.com' ORDER BY name""", (uid,))]
        return 200, json.dumps({"ids": ids}).encode(), "application/json"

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

    if method == "POST" and path == "/veckans/api/import":
        req = json.loads(body or b"{}")
        try:
            new_id, changes = import_recipe(str(req["url"]), headers["authorization"])
        except ValueError as e:
            return 400, json.dumps({"error": str(e)}).encode(), "application/json"
        except Exception as e:
            print("Importfel:", repr(e))
            return 500, json.dumps({"error": "Importen misslyckades. Öppna länken och importera receptet för hand."}).encode(), "application/json"
        if RESULT_FILE.exists():
            latest = json.loads(RESULT_FILE.read_text())
            for s in latest.get("suggestions", []):
                if s.get("url") == req["url"]:
                    s["recipe_id"] = new_id
            RESULT_FILE.write_text(json.dumps(latest, ensure_ascii=False, indent=1))
        return 200, json.dumps({"id": new_id, "changes": changes}, ensure_ascii=False).encode(), "application/json"

    if method == "POST" and path == "/veckans/api/images":
        req = json.loads(body or b"{}")
        try:
            images = page_images(str(req.get("url", "")), str(req.get("first") or ""))
        except Exception as e:
            print("Bildlistfel:", repr(e))
            images = [req["first"]] if req.get("first") else []
        return 200, json.dumps({"images": images}).encode(), "application/json"

    if method == "POST" and path == "/veckans/api/review":
        try:
            result = review_recipe(json.loads(body or b"{}"))
        except Exception as e:
            print("Granskningsfel:", repr(e))
            return 500, json.dumps({"error": "Claude kunde inte granska receptet."}).encode(), "application/json"
        return 200, json.dumps(result, ensure_ascii=False).encode(), "application/json"

    return 404, b"{}", "application/json"
