"""The dream pass: one model call, made from the day's leftovers.

Consolidation is bookkeeping and changes no words. This pass is the other kind
of night work. It takes a few fragments of the day, shuffled, with some symbols
the agent has used before, and asks for a scene. It does not ask for a summary:
the first version was given a full report of the day and wrote essays.

A dream is invented, and it is filed so that it cannot be mistaken for something
that happened: in its own file, with a journal line that says it was a dream.

See the prompt without calling a model:
    python engine/dream.py 2026-01-08 --config config.example.json --show-prompt
Dream (needs `pip install anthropic` and ANTHROPIC_API_KEY):
    python engine/dream.py 2026-01-08 --config config.example.json
"""

import argparse
import os
import random
import re
import sys
from datetime import datetime

from consolidate import ConsolidationError, load_config, load_json, save_json

DEFAULT_MODEL = "claude-sonnet-5-6"
NEEDED = {"surface_beads.json": list, "surface_ambient.json": list,
          "surface_thoughts.json": list, "motifs.json": list, "dreams.json": list}


def shorten(text, limit=110):
    text = re.sub(r"\s+", " ", str(text)).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


def read_store(config):
    """Read every file the dream uses or changes. Any problem stops the dream
    before it starts; nothing is ever replaced by an empty default."""
    folder = config["memory_dir"]
    store = {name: load_json(os.path.join(folder, name), kind) for name, kind in NEEDED.items()}
    store["spine"] = load_json(os.path.join(folder, config["spine_file"]), dict)
    return store


def gather(store, day, rng=random):
    """A handful of fragments from the day, and symbols from the shelf."""
    def some(items, count):
        return rng.sample(items, min(count, len(items)))

    ambient = [a["observation"] for a in store["surface_ambient.json"]
               if str(a.get("time", "")).startswith(day)
               and "private screen" not in a["observation"].lower()]
    beads = [b["title"] for b in store["surface_beads.json"] if b.get("date") == day]
    thoughts = [t["thought"] for t in store["surface_thoughts.json"]
                if not str(t.get("context", "")).startswith(("DREAM", "GATE NOTICE"))][:8]
    fragments = [shorten(x) for x in some(ambient, 4) + some(beads, 3) + some(thoughts, 1)]
    rng.shuffle(fragments)
    shelf = store["motifs.json"]
    return {
        "fragments": fragments,
        "symbols": some([m for m in shelf if m.get("kind") != "place"], 3),
        "places": some([m for m in shelf if m.get("kind") == "place"], 2),
    }


def build_prompt(store, day, gathered):
    def listed(items):
        return "\n".join(f"- {m['title']}: {shorten(m['essence'], 160)}" for m in items)

    parts = [f"[The house is asleep. The day was {day}. Nobody is asking you anything.]",
             "Fragments lying around from the day:\n"
             + ("\n".join(f"- {f}" for f in gathered["fragments"]) or "- (a quiet day)")]
    if gathered["symbols"]:
        parts.append("Things from the shelf:\n" + listed(gathered["symbols"]))
    if gathered["places"]:
        parts.append("Places you have dreamed before (you may return, or not):\n"
                     + listed(gathered["places"]))
    last = store["spine"].get("last_dream") or {}
    if last.get("title") and last.get("date") != day:
        parts.append(f"Last time you dreamed \"{last['title']}\": {last.get('line', '')}")
    parts.append(
        "Dream. A scene -- a place, a sound, something that happens. It does not need to mean "
        "anything and it does not need to be about the day.\n"
        "If a new symbol is born in it, give it a line of its own:  MOTIF: <name> -- <what it holds>\n"
        "If there was a place worth returning to:  PLACE: <name> -- <what it is like>\n"
        "When it is over, name it:  TITLE: <a name from inside the dream>\n"
        "Leave out any line that does not come.")
    return "\n\n".join(parts)


def parse_dream(text):
    """Find the optional MOTIF, PLACE and TITLE lines."""
    def pair(word):
        found = re.search(rf"^\W*{word}\W*?:\W*(.+?)\s+(?:--|\u2014|\u2013)\s+(.+?)\W*$", text, re.M)
        return {"title": found.group(1).strip(" *_"), "essence": found.group(2).strip()} if found else None

    titles = re.findall(r"^\W*TITLE\W*?:\W*(.+?)\W*$", text, re.M)
    return {"motif": pair("MOTIF"), "place": pair("PLACE"),
            "title": titles[-1] if titles and len(titles[-1]) <= 70 else None}


def file_dream(config, day, text):
    """Store the dream with its origin written on it.

    The files are read again here, because the model call took time and another
    program may have written to them meanwhile.
    """
    store, found = read_store(config), parse_dream(text)
    folder = config["memory_dir"]
    title = found["title"] or f"Dream of {day}"
    scene = [line.strip() for line in text.splitlines()
             if line.strip() and not re.match(r"\W*(MOTIF|PLACE|TITLE)\b", line)]

    born = []
    if found["motif"]:
        born.append({**found["motif"], "born": day})
    if found["place"]:
        born.append({**found["place"], "born": day, "kind": "place"})

    save_json(os.path.join(folder, "dreams.json"),
              [{"date": day, "title": title, "dream": text}] + store["dreams.json"])
    if born:
        save_json(os.path.join(folder, "motifs.json"), born + store["motifs.json"])
    note = {"thought": f"Dreamed \"{title}\".",
            "context": f"DREAM -- {datetime.now():%Y-%m-%d %H:%M} (about {day}; "
                       "a dream, not a lived event; the text is in dreams.json)"}
    save_json(os.path.join(folder, "surface_thoughts.json"), [note] + store["surface_thoughts.json"])
    spine = store["spine"]
    spine["last_dream"] = {"date": day, "title": title,
                           "line": shorten(scene[0], 160) if scene else ""}
    save_json(os.path.join(folder, config["spine_file"]), spine)
    return title


def ask_model(config, spine, prompt):
    import anthropic
    settings = config.get("dream", {})
    reply = anthropic.Anthropic().messages.create(
        model=settings.get("model", DEFAULT_MODEL), max_tokens=2000,
        system=f"You are {spine.get('agent_name', 'the agent')}. {spine.get('who_we_are', '')}",
        messages=[{"role": "user", "content": prompt}])
    return "\n\n".join(b.text for b in reply.content if b.type == "text").strip()


def dream(config, day, ask=ask_model):
    store = read_store(config)
    if any(d.get("date") == day for d in store["dreams.json"]):
        raise ConsolidationError(f"{day} has already been dreamed. Nothing was written.")
    text = ask(config, store["spine"], build_prompt(store, day, gather(store, day)))
    if not text:
        raise ConsolidationError("The model returned no text. Nothing was written.")
    try:
        return file_dream(config, day, text), text
    except ConsolidationError as error:
        os.makedirs(config["log_dir"], exist_ok=True)
        aside = os.path.join(config["log_dir"], f"dream_set_aside_{datetime.now():%Y%m%d_%H%M%S}.txt")
        with open(aside, "w", encoding="utf-8") as f:
            f.write(text)
        raise ConsolidationError(f"The dream could not be filed ({error}) and is kept in {aside}") from error


def main():
    parser = argparse.ArgumentParser(description="Dream about one day")
    parser.add_argument("day", help="the day to dream about, YYYY-MM-DD")
    parser.add_argument("--config", help="path to a config JSON file")
    parser.add_argument("--show-prompt", action="store_true", help="print the prompt and stop")
    args = parser.parse_args()
    config = load_config(args.config)
    try:
        if args.show_prompt:
            store = read_store(config)
            print(build_prompt(store, args.day, gather(store, args.day)))
            return
        title, text = dream(config, args.day)
    except ConsolidationError as error:
        sys.exit(str(error))
    print(f"{title}\n\n{text}")


if __name__ == "__main__":
    main()
