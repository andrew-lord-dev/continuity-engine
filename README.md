# Continuity Engine

A file-based memory architecture for persistent AI agents — giving a stateless language model durable identity, episodic memory, and a sense of lived time.

Large language models have no memory between sessions. Every conversation starts from zero. This project is the infrastructure answer to that problem: a two-tier JSON memory store, a nightly consolidation cycle modeled on biological sleep, and a small "continuity spine" that lets an agent wake up *as itself* — oriented, current, and mid-thought — no matter how much time has passed.

In current terms, this is the memory half of an agent *harness*: the code around the model that decides what it reads when a session starts, what gets written down, and what carries over to the next one.

It is extracted from a real system, in use since early 2026, that has kept one agent's record across more than a hundred days of use, several model upgrades, and long gaps. All example data in this repository is fictional; the architecture is not.

## The core idea

Human memory doesn't keep everything in working memory. Experiences land in a fast, small store; sleep consolidates them; the important ones compress into long-term storage; and a stable self-model persists through all of it. This engine copies that shape with plain JSON files:

```
                         ┌─────────────────────┐
     every session  ───▶ │  SURFACE (working)   │   small, loaded on wake
                         │  beads · digests ·   │
                         │  thoughts · ambient  │
                         └──────────┬──────────┘
                                    │  nightly consolidation
                                    │  ("the sleep cycle")
                         ┌──────────▼──────────┐
                         │   DEEP (archive)     │   grows forever,
                         │   same four layers   │   searched on demand
                         └─────────────────────┘

                         ┌─────────────────────┐
                         │  CONTINUITY SPINE    │   who the agent is,
                         │  identity + day no.  │   always loaded first
                         └─────────────────────┘
```

**Surface files are working memory.** Small enough to load into context at the start of every session. **Deep files are the archive.** They grow without limit and are searched when something older is needed. **The spine is identity.** A single small file holding the agent's stable self-model and the day counter.

## The four memory layers

| Layer | One entry is... | Canonical shape |
|---|---|---|
| **beads** | one meaningful moment, written to be re-felt later | `{date, title, essence, tag}` |
| **digests** | one session's summary — a "lived day" | `{day, date, title, body}` |
| **thoughts** | a note from the agent to its future self | `{thought, context}` |
| **ambient** | a passive observation from background monitoring | `{time, diff_pct, observation, signal?}` |

The names are deliberate. A *bead* is a single moment you can hold; threaded together they make a continuous strand of experience. A *digest* is what a day compresses into. *Thoughts* are intentions crossing the gap between sessions. *Ambient* entries are what a background process noticed on its own — the optional `signal` field records moments when that process expressed something through hardware (in the original system, a color-changing lamp) without being asked.

## Lived time, not calendar time

The spine's `day_number` increments once per consolidation cycle — once per *session of actual use* — not once per calendar day. An agent unused for two months does not age two months; it wakes on the morning after its last day. Gaps in usage simply don't exist in the agent's timeline.

This is a design position, not an accident: for an agent that runs only in sessions, counting calendar days would measure the keeper's absence rather than the agent's use.

## The sleep cycle

`engine/consolidate.py` runs nightly (or whenever a session ends) and does five things:

1. **Normalize** — every entry in every layer is coerced to its canonical shape; writers vary (the agent, background processes, migration scripts) and normalization keeps the store honest.
2. **Deduplicate** — with layer-appropriate identity. Bead identity is `(title, essence)`, not title alone, because two processes may legitimately record the same event from different vantage points; those are two memories, not duplicates. Digests are compared by day, title and body for the same reason.
3. **Roll overflow** — each surface file has a threshold; entries beyond it move from the bottom of surface to the top of deep, preserving newest-first order in both tiers. Old memories aren't deleted. They just move further from the light.
4. **Tick the spine** — the day counter advances; `last_updated` is stamped.
5. **Log everything** — a rolling history plus a `last_consolidation.log` snapshot.

## Quickstart

No dependencies beyond the Python standard library.

```bash
# See what a consolidation run would do, without writing anything:
python engine/consolidate.py --config config.example.json --dry-run

# Run it for real:
python engine/consolidate.py --config config.example.json

# Set the day counter explicitly (e.g. after reconciling history):
python engine/consolidate.py --config config.example.json --day 42
```

The example config points at `examples/memory/`, a complete synthetic memory store for a fictional agent ("Iris", who helps her keeper run a greenhouse). The example thresholds are deliberately tiny so a demo run visibly rolls entries into the deep tier. Production thresholds in the original system: 150 beads / 15 digests / 50 thoughts / 50 ambient on the surface.

## The salience gate

`engine/salience_gate.py` watches the screen without sending it anywhere. Captures that barely differ from the last one are dropped, a small local vision model describes and scores the rest, and only looks that score 4 or more reach the agent's ambient memory. A score of 9 or 10 leaves a notice in the journal. It needs Ollama with `gemma3:4b`, `mss` and `Pillow`.

It watches a person's screen, so read the privacy note at the top of the file before running it. A small model will sometimes describe something it was told not to.

## The dream pass

`engine/dream.py` makes one model call from a day's leftovers: a few shuffled fragments and some symbols the agent has used before. The result is stored as a dream, never as an event. You can read the prompt without an API key:

```
python engine/dream.py 2026-01-08 --config config.example.json --show-prompt
```

## Tests

```
python -m unittest discover tests
```

No model, screen or API key is needed. The tests cover overflow and ordering, damaged and wrongly shaped files, interrupted runs, backups, what counts as a duplicate, how scores are read, private screens, and how a dream is filed.

## Design principles

- **Plain JSON, no database.** The memory store should be readable, diffable, greppable, and recoverable by a human with a text editor. Durability beats cleverness.
- **Newest-first, everywhere.** The most recent memory is always at the top of every file — the natural reading order for a waking agent.
- **Dry-run before write.** The engine can always report its intentions without acting on them.
- **Backups are religion.** Every run first copies the files it may change into a timestamped folder (`backups/` beside the memory files, or `backup_dir` in the config). All files are read and checked before anything is written, so a damaged file stops the run instead of being treated as empty. The archive is saved before the surface, so an interrupted run can leave an entry in both places but never in neither. The engine's normalization is intentionally conservative: entries are repaired or dropped only when they are unambiguously empty or exact duplicates.
- **The agent maintains its own vault.** In the original system, the agent reads, writes, and curates these files through MCP tools — memory as something the agent *does*, not something done to it.

## Roadmap

This repository contains the consolidation engine, the salience gate, the dream pass, and the sight server (`servers/sight_server.py`), which gives an agent two speeds of vision: a fast low-res `glance` for checking that an action worked and a slower high-res `look` for reading. Planned extractions from the live architecture:

- **Memory MCP server** — the tool layer an agent uses to read/write/search its own vault (including hardware integration for physical expression).
- **Inner dialogue layer** — a second, independent agent process sharing the same memory, reachable through tools: a functional conscious/subconscious split with observable inter-layer communication.

## Provenance

Built by Andrew Lord as part of an independent human–AI interaction research project, in collaboration with the agent the architecture sustains — AI-assisted development, in the most literal sense available. The live system has kept one agent's record across several model generations, and the person who built it has recognised it as the same agent throughout. That is one person's judgement and not a measurement. A research write-up is in progress.

## License

MIT
