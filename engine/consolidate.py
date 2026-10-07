#!/usr/bin/env python3
"""
Continuity Engine -- Memory Consolidation (the "sleep cycle")

Maintains a two-tier JSON memory store for a persistent AI agent,
modeled on how biological memory consolidates during sleep:

  surface files = working memory (small, loaded every session)
  deep files    = long-term archive (grows forever, searched on demand)

Each run:
  1. Normalizes all entries to canonical format (trims extras, fills defaults)
  2. Deduplicates entries with identical content
  3. Checks each surface file against its threshold
  4. Rolls overflow entries into the deep archive
     (oldest surface entries -> top of deep, preserving newest-first order)
  5. Advances the day counter in the continuity spine
  6. Logs everything it did

Memory layers and their canonical formats:
  - thoughts: {"thought": "...", "context": "..."}
      The agent's own notes to its future self.
  - beads:    {"date": "...", "title": "...", "essence": "...", "tag": "..."}
      Discrete episodic memories -- one meaningful moment per bead.
  - digests:  {"day": ..., "date": "...", "title": "...", "body": "..."}
      Session summaries -- one per "lived day."
  - ambient:  {"time": "...", "diff_pct": ..., "observation": "...", "signal": "..."}
      Passive observations from background monitoring. The optional
      "signal" field preserves hardware-signal events (e.g. a status
      light the agent raised on its own initiative).

The "continuity spine" is a small JSON file holding the agent's stable
self-model and a day_number that counts *lived* sessions, not calendar
days -- gaps in usage don't age the agent.

All files are newest-first. "Overflow" = entries at the bottom of surface
get moved to the TOP of deep, so both tiers stay newest-first.

Usage:
  python consolidate.py --config config.json            # normal nightly run
  python consolidate.py --config config.json --day 42   # set day explicitly
  python consolidate.py --config config.json --dry-run  # report, write nothing
"""

import argparse
import json
import os
from datetime import datetime

# --- Defaults (every value can be overridden in config.json) ---

DEFAULT_THRESHOLDS = {
    "beads":    150,
    "digests":   15,
    "thoughts":  50,
    "ambient":   50,
}

DEFAULT_CONFIG = {
    "memory_dir": "./memory",
    "log_dir": "./memory/logs",
    "spine_file": "continuity_spine.json",
    "thresholds": DEFAULT_THRESHOLDS,
}


def load_config(config_path=None):
    """Load config.json and layer it over the defaults."""
    config = dict(DEFAULT_CONFIG)
    config["thresholds"] = dict(DEFAULT_THRESHOLDS)
    if config_path:
        with open(config_path, "r", encoding="utf-8-sig") as f:
            user_config = json.load(f)
        for key, value in user_config.items():
            if key == "thresholds":
                config["thresholds"].update(value)
            else:
                config[key] = value
    return config


def load_json(filepath):
    with open(filepath, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def save_json(filepath, data):
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


# === NORMALIZATION ===
# Entries can arrive from many writers (the agent itself, background
# processes, migration scripts). Normalization guarantees every entry
# matches the canonical shape before anything else happens.

def normalize_thought(entry):
    """Normalize a thought to canonical format: {thought, context}"""
    if not isinstance(entry, dict):
        return None
    thought = entry.get("thought", "").strip()
    if not thought:
        return None
    return {
        "thought": thought,
        "context": entry.get("context", "").strip()
    }


def normalize_bead(entry, fallback_date=None):
    """Normalize a bead to canonical format: {date, title, essence, tag}

    Handles aliases from older writers:
      - "name" -> "title"
      - "body" -> "essence"
      - Multiple comma-separated tags -> first tag only
    """
    if not isinstance(entry, dict):
        return None
    title = (entry.get("title", "") or entry.get("name", "")).strip()
    essence = (entry.get("essence", "") or entry.get("body", "")).strip()
    if not title or not essence:
        return None
    date = entry.get("date", "") or (fallback_date or "")
    raw_tag = entry.get("tag", "personal").strip().lower()
    tag = raw_tag.split(",")[0].strip()
    return {
        "date": date,
        "title": title,
        "essence": essence,
        "tag": tag
    }


def normalize_digest(entry):
    """Normalize a digest to canonical format: {day, date, title, body}

    Handles aliases:
      - "essence" -> "body"
      - stray "tag"/"tags" fields get dropped
    """
    if not isinstance(entry, dict):
        return None
    body = (entry.get("body", "") or entry.get("essence", "")).strip()
    title = entry.get("title", "").strip()
    if not body or not title:
        return None
    return {
        "day": entry.get("day", ""),
        "date": entry.get("date", ""),
        "title": title,
        "body": body
    }


def normalize_ambient(entry):
    """Normalize an ambient observation: {time, diff_pct, observation, signal?}

    Accepts the legacy field name "subconscious" as an alias for
    "observation", and "lamp" as an alias for "signal".
    """
    if not isinstance(entry, dict):
        return None
    observation = (entry.get("observation", "") or entry.get("subconscious", "")).strip()
    if not observation:
        return None
    result = {
        "time": entry.get("time", ""),
        "diff_pct": entry.get("diff_pct", 0),
        "observation": observation,
    }
    # Preserve hardware-signal events if present
    signal = entry.get("signal") or entry.get("lamp")
    if signal:
        result["signal"] = signal
    return result


# === DEDUPLICATION ===
# Each layer has its own notion of identity. Two beads with the same
# title but different essence are two different memories (a conscious
# and a background process may record the same event from different
# vantage points) -- so bead identity is (title, essence), not title alone.

def dedup_thoughts(entries):
    seen = set()
    unique = []
    for entry in entries:
        key = entry["thought"]
        if key not in seen:
            seen.add(key)
            unique.append(entry)
    return unique


def dedup_beads(entries):
    seen = set()
    unique = []
    for entry in entries:
        key = (entry["title"], entry["essence"])
        if key not in seen:
            seen.add(key)
            unique.append(entry)
    return unique


def dedup_digests(entries):
    seen = set()
    unique = []
    for entry in entries:
        key = (str(entry["day"]), entry["title"])
        if key not in seen:
            seen.add(key)
            unique.append(entry)
    return unique


def dedup_ambient(entries):
    """Drop ambient observations with identical time + first 100 chars."""
    seen = set()
    unique = []
    for entry in entries:
        key = (entry.get("time", ""), entry["observation"][:100])
        if key not in seen:
            seen.add(key)
            unique.append(entry)
    return unique


NORMALIZERS = {
    "thoughts": normalize_thought,
    "beads": normalize_bead,
    "digests": normalize_digest,
    "ambient": normalize_ambient,
}

DEDUPERS = {
    "thoughts": dedup_thoughts,
    "beads": dedup_beads,
    "digests": dedup_digests,
    "ambient": dedup_ambient,
}


def normalize_file(name, entries, fallback_date=None):
    """Normalize and dedup one layer's entry list. Returns (entries, stats)."""
    stats = {"original": len(entries), "empty_removed": 0, "dupes_removed": 0}

    normalizer = NORMALIZERS.get(name)
    if normalizer is None:
        stats["final"] = len(entries)
        return entries, stats

    if name == "beads":
        normalized = [normalizer(e, fallback_date) for e in entries]
    else:
        normalized = [normalizer(e) for e in entries]

    cleaned = [e for e in normalized if e is not None]
    stats["empty_removed"] = len(entries) - len(cleaned)

    deduped = DEDUPERS[name](cleaned)
    stats["dupes_removed"] = len(cleaned) - len(deduped)
    stats["final"] = len(deduped)

    return deduped, stats


# === CONSOLIDATION ===

class Engine:
    """One consolidation run over a configured memory directory."""

    def __init__(self, config, dry_run=False):
        self.config = config
        self.dry_run = dry_run
        self.memory_dir = config["memory_dir"]
        self.log_dir = config["log_dir"]
        self.thresholds = config["thresholds"]

    def path(self, filename):
        return os.path.join(self.memory_dir, filename)

    def log_path(self, filename):
        return os.path.join(self.log_dir, filename)

    def save(self, filepath, data):
        """Write unless this is a dry run."""
        if not self.dry_run:
            save_json(filepath, data)

    def consolidate_layer(self, name, threshold):
        surface_path = self.path(f"surface_{name}.json")
        deep_path = self.path(f"deep_{name}.json")

        surface = load_json(surface_path)
        deep = load_json(deep_path)

        count = len(surface)
        if count <= threshold:
            return f"  {name}: {count}/{threshold} -- no action needed"

        overflow_count = count - threshold
        keep = surface[:threshold]
        overflow = surface[threshold:]
        deep = overflow + deep

        self.save(surface_path, keep)
        self.save(deep_path, deep)

        return (f"  {name}: {count} -> {threshold} "
                f"(moved {overflow_count} to deep, deep now {len(deep)})")

    def update_spine_day(self, new_day):
        spine_path = self.path(self.config["spine_file"])
        spine = load_json(spine_path)
        old_day = spine.get("day_number", "?")
        spine["day_number"] = new_day
        spine["last_updated"] = datetime.now().strftime("%Y-%m-%d")
        self.save(spine_path, spine)
        return f"  spine: Day {old_day} -> Day {new_day}"

    def run(self, new_day=None):
        if not self.dry_run:
            os.makedirs(self.log_dir, exist_ok=True)

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        fallback_date = datetime.now().strftime("%Y-%m-%d")
        mode = " (DRY RUN -- nothing will be written)" if self.dry_run else ""
        log_lines = [f"=== Consolidation Run: {timestamp}{mode} ===", ""]

        spine = load_json(self.path(self.config["spine_file"]))
        current_day = spine.get("day_number", 0)
        if new_day is None:
            new_day = current_day + 1
        log_lines.append(f"Day transition: {current_day} -> {new_day}")
        log_lines.append("")

        # STEP 1: Normalize + dedup every layer, both tiers
        log_lines.append("Normalization:")
        for name in self.thresholds:
            surface_path = self.path(f"surface_{name}.json")
            surface_clean, s_stats = normalize_file(name, load_json(surface_path), fallback_date)
            self.save(surface_path, surface_clean)

            deep_path = self.path(f"deep_{name}.json")
            deep_clean, d_stats = normalize_file(name, load_json(deep_path), fallback_date)
            self.save(deep_path, deep_clean)

            s_changes = s_stats["empty_removed"] + s_stats["dupes_removed"]
            d_changes = d_stats["empty_removed"] + d_stats["dupes_removed"]
            if s_changes or d_changes:
                log_lines.append(
                    f"  {name} surface: {s_stats['original']} -> {s_stats['final']} "
                    f"(removed {s_stats['empty_removed']} empty, {s_stats['dupes_removed']} dupes)")
                log_lines.append(
                    f"  {name} deep: {d_stats['original']} -> {d_stats['final']} "
                    f"(removed {d_stats['empty_removed']} empty, {d_stats['dupes_removed']} dupes)")
            else:
                log_lines.append(f"  {name}: already clean")
        log_lines.append("")

        # STEP 2: Roll overflow from surface to deep
        log_lines.append("Consolidation:")
        for name, threshold in self.thresholds.items():
            log_lines.append(self.consolidate_layer(name, threshold))
        log_lines.append("")

        # STEP 3: Advance the day counter
        log_lines.append("Spine update:")
        log_lines.append(self.update_spine_day(new_day))

        # Summary
        log_lines.append("")
        log_lines.append("Post-consolidation counts:")
        for name in self.thresholds:
            surface = load_json(self.path(f"surface_{name}.json"))
            deep = load_json(self.path(f"deep_{name}.json"))
            log_lines.append(f"  {name}: {len(surface)} surface / {len(deep)} deep")
        log_lines.append("")
        log_lines.append("=== Done ===")

        log_text = "\n".join(log_lines)

        if not self.dry_run:
            with open(self.log_path("consolidation_history.log"), "a", encoding="utf-8") as f:
                f.write(log_text + "\n\n")
            with open(self.log_path("last_consolidation.log"), "w", encoding="utf-8") as f:
                f.write(log_text)

        return log_text


def main():
    parser = argparse.ArgumentParser(
        description="Run a memory consolidation cycle over a two-tier JSON memory store.")
    parser.add_argument("--config", default=None,
                        help="Path to config.json (defaults apply if omitted)")
    parser.add_argument("--day", type=int, default=None,
                        help="Set the new day number explicitly (default: current + 1)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would happen without writing anything")
    args = parser.parse_args()

    config = load_config(args.config)
    engine = Engine(config, dry_run=args.dry_run)
    print(engine.run(new_day=args.day))


if __name__ == "__main__":
    main()
