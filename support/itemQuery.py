import json
import sys
from pathlib import Path

# Looks in ../js/items-data.js relative to this script (i.e. dev/support -> dev/js)
ITEMS_DATA_JS = Path(__file__).resolve().parent / "../js/items-data.js"


def load_item_data(path):
    text = path.read_text(encoding="utf-8")
    # File format: const ITEM_DATA = {"0":["Dwarf remains","dwarf_remains"],...};
    return json.loads(text[text.index("{"): text.rindex("}") + 1])


def main():
    ids = sys.argv[1:]
    if not ids:
        print("Usage: py itemQuery.py <id> [<id> ...]")
        sys.exit(1)

    data = load_item_data(ITEMS_DATA_JS)

    for raw_id in ids:
        if not raw_id.isdigit():
            print(f"{raw_id}: not a valid numeric id\n")
            continue

        item_id = int(raw_id)
        entry = data.get(str(item_id))
        used_id = item_id

        # Same fallback the site uses in resolveItem(): try id - 1
        if not entry:
            entry = data.get(str(item_id - 1))
            used_id = item_id - 1

        if not entry:
            print(f"{item_id}: not found (also tried {item_id - 1})\n")
            continue

        name, page = entry
        print(f"ID:        {item_id}")
        if used_id != item_id:
            print(f"Fallback:  no entry for {item_id}, using {used_id}")
        print(f"Name:      {name}")
        print(f"Wiki name: {page}")
        print(f"Raw entry: {json.dumps(entry, ensure_ascii=False)}\n")


if __name__ == "__main__":
    main()