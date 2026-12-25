"""The salience gate: cheap, continuous, local perception.

Watching a screen through a commercial API all day would be unaffordable, so
most looks never leave the machine and most of those are thrown away.

    tier 0   compare the new capture with the last one      free
             almost nothing changed -> stop here
    tier 1   a small local vision model describes it         free, about a second
             and scores how much it matters, 0 to 10
    tier 2   a high score leaves a notice for the agent      rare, capped per hour

Looks that score `record_at` or more go into the agent's ambient memory.
Everything else goes only to the gate's own log.

Privacy. The model is told not to describe password managers, sign-in pages,
codes, banking or private messages, and a reply that says PRIVATE SCREEN is
blanked in code. A small model will not get this right every time. Treat the
log as sensitive, and create the pause file to close the eyes completely.

Needs:  pip install mss pillow   and Ollama with a vision model (gemma3:4b).
Run:    python engine/salience_gate.py --config config.example.json
"""

import argparse
import base64
import json
import os
import re
import time
import urllib.request
from datetime import datetime
from io import BytesIO

from consolidate import ConsolidationError, load_config, load_json, save_json

DEFAULTS = {
    "model": "gemma3:4b",
    "url": "http://localhost:11434/api/generate",
    "base_interval": 20,      # seconds between looks when things are happening
    "max_interval": 120,      # and when nothing is
    "diff_threshold": 2.0,    # percent of pixels that must change
    "record_at": 4,
    "escalate_at": 9,
    "notices_per_hour": 2,
}

PRIVATE = "(private screen -- not recorded)"


def changed_percent(before, after):
    """How much of the picture changed, from 0 to 100."""
    from PIL import ImageChops
    if before is None:
        return 100.0
    grey = ImageChops.difference(before, after).convert("L").resize((160, 90))
    pixels = grey.tobytes()
    return 100.0 * sum(1 for p in pixels if p > 25) / len(pixels)


def build_prompt(agent_name, previous=None, when=""):
    prompt = (
        "You are a quiet background observer watching a person's computer screen. "
        "PRIVACY RULE: if the screen shows a password manager, a login page, security "
        "or verification codes, banking or financial accounts, or private messages, do "
        "NOT describe any content -- reply with exactly 'PRIVATE SCREEN' and SALIENCE: 0. "
        "Otherwise, in 2 sentences, describe what is on screen and what the person "
        "appears to be doing. ")
    if previous:
        prompt += (f'Previously you saw: "{previous}" Note whether this is a meaningful '
                   "change or the same activity. ")
    if when:
        prompt += f"WHEN: {when}. An unusual hour can make an ordinary screen matter more. "
    return prompt + (
        "Then on a final separate line write SALIENCE: <number 0-10>. Scale: 0-3 = same "
        "activity continuing; 4-6 = a new activity, tab or page (ordinary); 7-8 = something "
        "unusual for this desk; 9-10 = ONLY for a visible emergency, error or distress, text "
        f"clearly addressed to {agent_name}, or the person returning after a long absence.")


def parse_reply(text):
    """Split the model's reply into (observation, score).

    The score is the first number after the word, so "4/10" is a four.
    A reply with no score counts as 0: unreadable is not the same as urgent.
    """
    score, kept = 0, []
    for line in text.splitlines():
        found = re.search(r"SALIENCE\D*(\d+)", line, re.IGNORECASE)
        if found:
            score = min(10, int(found.group(1)))
        elif line.strip():
            kept.append(line.strip())
    observation = " ".join(kept)
    if "PRIVATE SCREEN" in text.upper():
        return PRIVATE, 0
    return observation, score


def next_interval(quiet_streak, base, longest):
    """Double the wait after every three quiet looks; any change resets it."""
    return min(longest, base * 2 ** (quiet_streak // 3))


class Gate:
    def __init__(self, config, agent_name="the agent"):
        self.settings = {**DEFAULTS, **config.get("gate", {})}
        self.agent_name = agent_name
        folder = config["memory_dir"]
        self.ambient = os.path.join(folder, "surface_ambient.json")
        self.thoughts = os.path.join(folder, "surface_thoughts.json")
        self.log = os.path.join(config["log_dir"], "gate_log.jsonl")
        self.waiting = os.path.join(config["log_dir"], "gate_waiting.jsonl")
        self.pause_file = os.path.join(folder, "gate_pause")
        self.notices = []

    @staticmethod
    def _append(path, entry):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    @staticmethod
    def _prepend(path, entries):
        """Add entries, newest first. If the file cannot be read, nothing is
        written: a failed read is not an empty file."""
        try:
            existing = load_json(path, list)
        except ConsolidationError:
            return False
        save_json(path, list(reversed(entries)) + existing)
        return True

    def record(self, entry):
        """Log every look; remember the ones that matter."""
        self._append(self.log, entry)
        if entry["salience"] < self.settings["record_at"]:
            return
        pending = []
        if os.path.exists(self.waiting):
            with open(self.waiting, encoding="utf-8") as f:
                pending = [json.loads(line) for line in f if line.strip()]
        if self._prepend(self.ambient, pending + [entry]):
            if pending:
                os.remove(self.waiting)
        else:
            self._append(self.waiting, entry)      # keep it until the file is back

    def notify(self, entry, now=None):
        """Leave a note in the journal, at most a few times an hour."""
        now = time.time() if now is None else now
        self.notices = [t for t in self.notices if now - t < 3600]
        if len(self.notices) >= self.settings["notices_per_hour"]:
            return False
        note = {"thought": f"The gate flagged this (salience {entry['salience']}): "
                           f"{entry['observation']}",
                "context": f"GATE NOTICE -- {entry['time']}"}
        if not self._prepend(self.thoughts, [note]):
            return False
        self.notices.append(now)
        return True

    def handle(self, reply, percent):
        """Everything that follows from one reply of the vision model."""
        observation, score = parse_reply(reply)
        entry = {"time": datetime.now().strftime("%Y-%m-%d %H:%M"),
                 "diff_pct": round(percent, 1), "observation": observation, "salience": score}
        if score >= self.settings["escalate_at"]:
            entry["signal"] = "escalate"
            self.notify(entry)
        self.record(entry)
        return entry

    def describe(self, image, previous):
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=80)
        payload = {"model": self.settings["model"], "stream": False, "keep_alive": "30m",
                   "prompt": build_prompt(self.agent_name, previous, f"{datetime.now():%A %H:%M}"),
                   "images": [base64.b64encode(buffer.getvalue()).decode()],
                   "options": {"temperature": 0.2, "num_predict": 180}}
        request = urllib.request.Request(
            self.settings["url"], data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=180) as response:
            return json.load(response).get("response", "").strip()

    def watch(self):
        import mss
        from PIL import Image
        last_image, last_seen, quiet = None, None, 0
        while True:
            started = time.time()
            try:
                if os.path.exists(self.pause_file):
                    time.sleep(self.settings["base_interval"])
                    continue
                with mss.mss() as screen:
                    shot = screen.grab(screen.monitors[1])
                image = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                image = image.resize((1280, int(image.height * 1280 / image.width)))
                percent = changed_percent(last_image, image)
                if percent < self.settings["diff_threshold"]:
                    quiet += 1
                else:
                    entry = self.handle(self.describe(image, last_seen), percent)
                    last_seen = entry["observation"]
                    quiet = quiet + 1 if entry["salience"] < self.settings["record_at"] else 0
                    print(f"{entry['time']}  {entry['salience']:>2}  {last_seen[:90]}")
                last_image = image
            except Exception as error:      # one bad look must not end the watch
                print(f"look failed: {error}")
            wait = next_interval(quiet, self.settings["base_interval"], self.settings["max_interval"])
            time.sleep(max(0, wait - (time.time() - started)))


def main():
    parser = argparse.ArgumentParser(description="Local perception for a persistent agent")
    parser.add_argument("--config", help="path to a config JSON file")
    config = load_config(parser.parse_args().config)
    spine = load_json(os.path.join(config["memory_dir"], config["spine_file"]), dict)
    Gate(config, spine.get("agent_name", "the agent")).watch()


if __name__ == "__main__":
    main()
