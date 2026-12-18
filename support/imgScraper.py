import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote, unquote

import requests

# ---- Config ----
SCRIPT_DIR = Path(__file__).resolve().parent
DATA_JS = Path(sys.argv[1]) if len(sys.argv) > 1 else SCRIPT_DIR / "../js/data.js"
ITEMS_DATA_JS = SCRIPT_DIR / "../js/items-data.js"
SPELLS_JS = SCRIPT_DIR / "../js/spells-data.js"
OUT_DIR = SCRIPT_DIR / "wikiImgs"  # support/wikiImgs (next to this script)
IMG_BASE = "https://oldschool.runescape.wiki/images/"
DELAY = 0.2  # seconds between image requests

# The OSRS wiki asks API/bot users to send a descriptive User-Agent with contact info,
# and may return 403 for generic ones. Put your own details here.
headers = {"User-Agent": "OSRS-Setup-Site-Image-Scraper/1.0 (personal project; contact: YOUR_EMAIL_OR_DISCORD)"}


# ---- Step 1: collect unique IDs from every "raw" ----
def extract_ids(js_path):
    text = js_path.read_text(encoding="utf-8")
    ids = set()
    for line in text.splitlines():
        if line.lstrip().startswith("//"):  # skip commented-out setups
            continue
        for m in re.finditer(r'\braw:\s*"([^"]*)"', line):
            # "banktaglayoutsplugin:name,25912:1,24664:2,...,banktag:tag,123,456"
            # -> match "<digits>:<digits>" at the start of the string or after a comma
            for id_match in re.finditer(r"(?:^|,)(\d+):\d+", m.group(1)):
                ids.add(int(id_match.group(1)))
    return sorted(ids)


def extract_pref_ids(js_path):
    """IDs from the ITEM_PREFERENCES array: variants, default, aliases, set presets, requires."""
    text = js_path.read_text(encoding="utf-8")
    start = text.index("const ITEM_PREFERENCES")
    end = text.index("const MANUAL_ITEM_SUBSTITUTIONS", start)
    block = text[start:end]

    block = re.sub(r"/\*.*?\*/", "", block, flags=re.DOTALL)  # block comments
    block = re.sub(r"//[^\n]*", "", block)                      # line comments
    # Drop string literals so numbers inside names/icons ("Ghommal's defender 5",
    # "Dragon_pickaxe_(or)_detail.png") aren't picked up. Double-quoted strings are
    # consumed first so apostrophes inside them don't confuse the single-quote case.
    block = re.sub(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'', "", block)

    return {int(n) for n in re.findall(r"\b\d+\b", block)}


def extract_pets(js_path):
    """(boss, pet name, file) for every entry in BOSS_PETS. `file` is the wiki image filename
    exactly as written in data.js (some are already %-encoded, e.g. Pet_Kree%27arra.png)."""
    text = js_path.read_text(encoding="utf-8")
    start = text.index("const BOSS_PETS")
    end = text.index("};", start)
    block = re.sub(r"//[^\n]*", "", text[start:end])
    pat = re.compile(r'"([^"]+)"\s*:\s*\{\s*name\s*:\s*"([^"]*)"\s*,\s*file\s*:\s*"([^"]+)"')
    return pat.findall(block)


def wiki_image_file(name):
    """Python port of wikiImageFile() in spells-data.js: "Wind Strike" -> "Wind_Strike.png"."""
    enc = quote(name.replace(" ", "_"), safe="-_.!~*'()")
    return enc.replace("'", "%27").replace("(", "%28").replace(")", "%29") + ".png"


def extract_spellbooks(js_path):
    """(spellbook name, file) for every entry in SPELLBOOKS in data.js."""
    text = js_path.read_text(encoding="utf-8")
    start = text.index("const SPELLBOOKS")
    block = re.sub(r"//[^\n]*", "", text[start: text.index("};", start)])
    pat = re.compile(r'name\s*:\s*"([^"]*)"\s*,\s*file\s*:\s*"([^"]+)"')
    return pat.findall(block)


def extract_rune_ids(spells_path):
    """Item ids from RUNE_ITEM_IDS in spells-data.js (rune icons reuse the item images)."""
    text = spells_path.read_text(encoding="utf-8")
    start = text.index("const RUNE_ITEM_IDS")
    block = text[start: text.index("};", start)]
    return {int(n) for n in re.findall(r":\s*(\d+)", block)}


def extract_spell_icons(spells_path):
    """(label, wiki file) for every spell icon shown on the Rune Calculator page, plus the
    non-rune items some spells need (SPELL_EXTRA_ITEMS). Files are wiki filenames, %-encoded."""
    text = spells_path.read_text(encoding="utf-8")
    text = re.sub(r"^\s*//.*$", "", text, flags=re.MULTILINE)
    out = {}

    # SPELL_DEFS rows: ["Name", level, "runes", optional icon name | null, optional note]
    start = text.index("const SPELL_DEFS")
    block = text[start: text.index("\n};", start)]
    row = re.compile(
        r'\[\s*"((?:[^"\\]|\\.)*)"\s*,\s*\d+\s*,\s*"[^"]*"'
        r'\s*(?:,\s*(?:"((?:[^"\\]|\\.)*)"|null))?'
    )
    for name, icon_name in row.findall(block):
        out[wiki_image_file(icon_name or name)] = icon_name or name

    # Home teleports (one per spellbook) + the shared Minigame Teleport
    start = text.index("const HOME_TELEPORTS")
    block = text[start: text.index("};", start)]
    for name in re.findall(r'\d+\s*:\s*"([^"]+)"', block) + ["Minigame Teleport"]:
        out[wiki_image_file(name)] = name

    # Extra (non-rune) items, e.g. { name: "Banana", icon: "Banana.png" } - already a filename
    start = text.index("const SPELL_EXTRA_ITEMS")
    block = text[start: text.index("};", start)]
    for fname in re.findall(r'icon\s*:\s*"([^"]+)"', block):
        out[fname] = fname

    return sorted((label, file) for file, label in out.items())


# ---- Step 2: id -> wiki image name, from items-data.js ----
# File format: const ITEM_DATA = {"0":["Dwarf remains","dwarf_remains"],...};
def load_item_data(js_path):
    text = js_path.read_text(encoding="utf-8")
    start = text.index("{")
    end = text.rindex("}") + 1
    return json.loads(text[start:end])


SUFFIX_RE = re.compile(
    r"_?recoil$|_?restored$|_?untrimmed$|_?worn$|_?nightmare_zone$|_?full$|_?locked$"
    r"|_?charged$|_?inventory$|_?normal$|_?assembled$|_?filled$|_?closed|_?open$"
    r"|_?uncharged$|_?active$|_?used$|_?new$",
    re.IGNORECASE,
)


# Special cases applied AFTER the cleanup/capitalisation below.
# Key = what resolve_item() produces, value = the real wiki filename (without ".png").
# Add a line here whenever an image fails because of capitalisation or naming.
NAME_OVERRIDES = {
    "Bronze_arrow(unp)": "Bronze_arrow_5",
    "Dwarven_rock_cakecool": "Dwarven_rock_cake_(cool)",
    "Challenge_scrollelite": "Clue_scroll_(elite)",
    "Achievement_diary_cape(t)": "Achievement_diary_cape_(t)",
    "3rd_age_pickaxe": "3rd_Age_pickaxe",
    "Tome_of_fire": "Tome_of_Fire",
    "Ring_of_wealth_(i)(i5)": "Ring_of_wealth_(i)",
    "Burning_amulet(5)": "Burning_amulet",
    "Burning_amulet(3)": "Burning_amulet",
    "Imbued_saradomin_max_cape": "Imbued_Saradomin_max_cape",
    "Imbued_zamorak_max_cape": "Imbued_Zamorak_max_cape",
    "Imbued_guthix_max_cape": "Imbued_Guthix_max_cape",
    "Imbued_saradomin_cape": "Imbued_Saradomin_cape",
    "Imbued_guthix_cape": "Imbued_Guthix_cape",
    "Imbued_zamorak_cape": "Imbued_Zamorak_cape",
    "Imbued_saradomin_cape_(deadman)": "Imbued_Saradomin_cape_(Deadman)",
    "Imbued_guthix_cape_(deadman)": "Imbued_Guthix_cape_(Deadman)",
    "Imbued_zamorak_cape_(deadman)": "Imbued_Zamorak_cape_(Deadman)",
    "Imbued_ancient_cape_(deadman)": "Imbued_ancient_cape_(Deadman)",
    "Scythe_of_vitur": "Scythe_of_Vitur",
    "Holy_scythe_of_vitur": "Holy_Scythe_of_Vitur",
    "Sanguine_scythe_of_vitur": "Sanguine_Scythe_of_Vitur",
    "Volatile_nightmare_staff": "Volatile_Nightmare_staff",
    "Volatile_nightmare_staff_(deadman)": "Volatile_Nightmare_staff_(Deadman)",
    "Voidwaker_(deadman)": "Voidwaker_(Deadman)",
    "Armadyl_godsword_(deadman)": "Armadyl_godsword_(Deadman)",
    "Book_of_the_dead": "Book_of_the_Dead",
    "Dragon_dagger_(cr)(p++)": "Dragon_dagger_(p++)(cr)",
    "Tonalztics_of_ralos": "Tonalztics_of_Ralos",
    "Dizana's_quiverlocked_+": "Dizana's_quiver",
    "Blessed_dizana's_quiver": "Blessed_Dizana's_quiver",
    "Blood_moon_chestplate": "Blood_Moon_chestplate",
    "Blood_moon_tassets": "Blood_Moon_tassets",
    "Blood_moon_helm": "Blood_Moon_helm",
    "Sunlight_moth_mix2_dose": "Sunlight_moth_mix_(2)",
    "Pendant_of_ates": "Pendant_of_Ates",
    "Eye_of_ayak": "Eye_of_Ayak",
    "Haemostatic_dressing(4)": "Haemostatic_dressing_(4)",
    "Heavy_bonesackopened": "Heavy_bonesack",
    "Harmonised_nightmare_staff": "Harmonised_Nightmare_staff",
    "Eldritch_nightmare_staff": "Eldritch_Nightmare_staff",
    "Book_of_darkness": "Book_of_Darkness",
    "Water_container_(tombs_of_amascut)": "Water_container_(Tombs_of_Amascut)",
    "Blade_of_saeldor_(c)_(iorwerth)": "Blade_of_Saeldor_(c)_(Iorwerth)",
    # Trailblazer pickaxes (match the `icon` overrides in ITEM_PREFERENCES)
    "Dragon_pickaxe_(or)_(trailblazer)trailblazer": "Dragon_pickaxe_(or)_(Trailblazer)_detail",
    "Dragon_pickaxe_(or)_(trailblazer)trailblazer_reloaded": "Dragon_pickaxe_(or)_(Trailblazer_Reloaded)",
    "Infernal_pickaxe_(or)_(trailblazer_reloaded)": "Infernal_pickaxe_(or)_(Trailblazer_Reloaded)_detail",
    # Stack icons (the plain file is huge artwork)
    "Ruby_dragon_bolts_(e)": "Ruby_dragon_bolts_(e)_5",
    "Onyx_ascension_bolts_(e)": "Onyx_ascension_bolts_(e)_5",
    "Diamond_ascension_bolts_(e)": "Diamond_ascension_bolts_(e)_5",
    "Sapphire_dragon_bolts_(e)": "Sapphire_dragon_bolts_(e)_5",
    "Diamond_bolts_(e)": "Diamond_bolts_(e)_5",
    "Seeking_dragon_arrow": "Seeking_dragon_arrow_5",
    "Mokhaiotl_waystone": "Mokhaiotl_waystone_5",
    "Revenant_ether": "Revenant_ether_5",
    "Zulrah's_scales": "Zulrah's_scales_5",
    "Purple_sweets": "Purple_sweets_100",
    "Coins": "Coins_10000",
    "Pharaoh's_sceptre": "Pharaoh's_sceptre_(1)",
}

# Optional: override by item ID instead (wins over NAME_OVERRIDES). Handy when
# several IDs share a page name but need different images.
ID_OVERRIDES = {
    # 21780: "Imbued_Zamorak_max_cape",
}


def resolve_item(item_data, item_id):
    """Python port of the site's resolveItem(): returns (name, image_base) or None."""
    entry = item_data.get(str(item_id)) or item_data.get(str(item_id - 1))
    if not entry:
        return None
    name, page = entry

    clean = page.replace("#", "")
    clean = SUFFIX_RE.sub("", clean, count=1)  # JS version has no /g flag -> first match only
    clean = re.sub(r"trimmed", "(t)", clean, flags=re.IGNORECASE)
    capitalized = clean[:1].upper() + clean[1:]
    capitalized = NAME_OVERRIDES.get(capitalized, capitalized)
    capitalized = ID_OVERRIDES.get(item_id, capitalized)
    return name, capitalized


# ---- Step 3: download images ----
def wiki_filename(base, suffix=""):
    return quote(base.replace(" ", "_") + suffix + ".png", safe="()'!_-.,")


def download(base, dest):
    """Returns (ok, reason). Reason lists every attempt: URL, status, content-type, body snippet."""
    attempts = []
    # Try the normal inventory icon first, then the _detail version.
    for suffix in ("", "_detail"):
        url = IMG_BASE + wiki_filename(base, suffix)
        try:
            r = requests.get(url, headers=headers, timeout=30)
        except requests.RequestException as e:
            attempts.append(f"{url} -> EXCEPTION {type(e).__name__}: {e}")
            time.sleep(DELAY)
            continue

        ctype = r.headers.get("Content-Type", "")
        if r.status_code == 200 and r.content and ctype.startswith("image"):
            dest.write_bytes(r.content)
            return True, ""

        snippet = r.text[:150].replace("\n", " ") if "text" in ctype or "json" in ctype else ""
        attempts.append(
            f"{url} -> HTTP {r.status_code}, content-type='{ctype}'"
            + (f", x-deny-reason='{r.headers['x-deny-reason']}'" if "x-deny-reason" in r.headers else "")
            + (f", body='{snippet}'" if snippet else "")
        )
        time.sleep(DELAY)
    return False, " | ".join(attempts)


def download_url(url, dest):
    """Download one exact URL. Returns (ok, reason). Only writes the file on success."""
    try:
        r = requests.get(url, headers=headers, timeout=30)
    except requests.RequestException as e:
        return False, f"{url} -> EXCEPTION {type(e).__name__}: {e}"
    ctype = r.headers.get("Content-Type", "")
    if r.status_code == 200 and r.content and ctype.startswith("image"):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(r.content)
        return True, ""
    return False, f"{url} -> HTTP {r.status_code}, content-type='{ctype}'"


def main():
    setup_ids = set(extract_ids(DATA_JS))
    pref_ids = extract_pref_ids(DATA_JS)
    rune_ids = extract_rune_ids(SPELLS_JS)
    ids = sorted(setup_ids | pref_ids | rune_ids)
    print(
        f"Found {len(setup_ids)} unique IDs in setups, {len(pref_ids)} in ITEM_PREFERENCES "
        f"({len(pref_ids - setup_ids)} new), {len(rune_ids)} rune ids "
        f"({len(rune_ids - setup_ids - pref_ids)} new) -> {len(ids)} total"
    )

    item_data = load_item_data(ITEMS_DATA_JS)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # sources.json remembers which wiki filename each <id>.png was downloaded from,
    # so a changed link (NAME_OVERRIDES, suffix rules, etc.) triggers a re-download.
    manifest_path = OUT_DIR / "sources.json"
    manifest = {}
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    missing = []
    skipped = 0
    try:
        for i, item_id in enumerate(ids, 1):
            dest = OUT_DIR / f"{item_id}.png"
            have_file = dest.exists() and dest.stat().st_size > 0

            resolved = resolve_item(item_data, item_id)
            if not resolved:
                if have_file:
                    skipped += 1
                    continue
                missing.append((item_id, "no entry in items-data.js (also tried id-1)"))
                print(f"[{i}/{len(ids)}] {item_id}: no entry found")
                continue
            name, base = resolved

            # Skip only if the file exists AND was downloaded from the same link.
            # (No manifest entry = unknown source, so it's re-downloaded once.)
            if have_file and manifest.get(str(item_id)) == base:
                skipped += 1
                print(f"[{i}/{len(ids)}] {item_id}: up to date, skipping")
                continue
            if have_file:
                print(f"[{i}/{len(ids)}] {item_id}: link changed/unknown (was {manifest.get(str(item_id))}), re-downloading")

            ok, reason = download(base, dest)  # only writes the file on success
            if ok:
                manifest[str(item_id)] = base
                print(f"[{i}/{len(ids)}] {item_id}: {name} -> {base}.png")
            else:
                missing.append((item_id, f"{name} ({base}): {reason}"))
                print(f"[{i}/{len(ids)}] {item_id}: FAILED ({name})\n    {reason}")
            time.sleep(DELAY)

        # ---- Boss pets (BOSS_PETS in data.js) -> <OUT_DIR>/pets/<decoded filename> ----
        pets = extract_pets(DATA_JS)
        print(f"\nFound {len(pets)} boss pets")
        for i, (boss, pet_name, file) in enumerate(pets, 1):
            dest = OUT_DIR / "pets" / unquote(file)
            key = f"pet:{boss}"
            have_file = dest.exists() and dest.stat().st_size > 0
            if have_file and manifest.get(key) == file:
                skipped += 1
                print(f"[pet {i}/{len(pets)}] {boss}: up to date, skipping")
                continue
            url = IMG_BASE + quote(file, safe="%()'!_-.,")  # keep existing %XX escapes
            ok, reason = download_url(url, dest)
            if ok:
                manifest[key] = file
                print(f"[pet {i}/{len(pets)}] {boss}: {pet_name} -> pets/{unquote(file)}")
            else:
                missing.append((f"pet:{boss}", f"{pet_name} ({file}): {reason}"))
                print(f"[pet {i}/{len(pets)}] {boss}: FAILED ({pet_name})\n    {reason}")
            time.sleep(DELAY)

        # ---- Spell icons (spells-data.js) -> <OUT_DIR>/spells/<decoded filename> ----
        spells = extract_spell_icons(SPELLS_JS)
        print(f"\nFound {len(spells)} spell icons")
        for i, (label, file) in enumerate(spells, 1):
            dest = OUT_DIR / "spells" / unquote(file)
            key = f"spell:{file}"
            have_file = dest.exists() and dest.stat().st_size > 0
            if have_file and manifest.get(key) == file:
                skipped += 1
                print(f"[spell {i}/{len(spells)}] {label}: up to date, skipping")
                continue
            url = IMG_BASE + quote(file, safe="%()'!_-.,")  # keep existing %XX escapes
            ok, reason = download_url(url, dest)
            if ok:
                manifest[key] = file
                print(f"[spell {i}/{len(spells)}] {label} -> spells/{unquote(file)}")
            else:
                missing.append((f"spell:{label}", f"{file}: {reason}"))
                print(f"[spell {i}/{len(spells)}] {label}: FAILED\n    {reason}")
            time.sleep(DELAY)

        # ---- Spellbook icons (SPELLBOOKS in data.js) -> <OUT_DIR>/spellbooks/<filename> ----
        books = extract_spellbooks(DATA_JS)
        print(f"\nFound {len(books)} spellbook icons")
        for i, (book, file) in enumerate(books, 1):
            dest = OUT_DIR / "spellbooks" / unquote(file)
            key = f"spellbook:{file}"
            have_file = dest.exists() and dest.stat().st_size > 0
            if have_file and manifest.get(key) == file:
                skipped += 1
                print(f"[spellbook {i}/{len(books)}] {book}: up to date, skipping")
                continue
            url = IMG_BASE + quote(file, safe="%()'!_-.,")
            ok, reason = download_url(url, dest)
            if ok:
                manifest[key] = file
                print(f"[spellbook {i}/{len(books)}] {book} -> spellbooks/{unquote(file)}")
            else:
                missing.append((f"spellbook:{book}", f"{file}: {reason}"))
                print(f"[spellbook {i}/{len(books)}] {book}: FAILED\n    {reason}")
            time.sleep(DELAY)
    finally:
        # Saved even on Ctrl+C so progress isn't lost.
        manifest_path.write_text(json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8")

    if missing:
        (OUT_DIR / "missing.txt").write_text(
            "\n".join(f"{i}\t{why}" for i, why in missing), encoding="utf-8"
        )
        print(f"\n{len(missing)} items failed - see {OUT_DIR / 'missing.txt'}")
    print(f"Done. {skipped} up to date and skipped. Images saved to {OUT_DIR}")


if __name__ == "__main__":
    main()