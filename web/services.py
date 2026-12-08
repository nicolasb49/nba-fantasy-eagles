"""Local refresh jobs and per-browser analyst conversations."""
from collections import OrderedDict
from dataclasses import dataclass, field
from hashlib import sha256
from threading import Lock, Thread
from urllib.parse import urlsplit
import secrets
import subprocess
import sys

from analyst.chat import answer
from analyst.provider import configuration
from analyst.tools import Evidence, registry

from .data import ROOT


class Refreshes:
    def __init__(self, folder):
        self.folder = folder
        self.lock = Lock()
        self.status = {}

    def start(self, local_only, budget=None):
        with self.lock:
            if self.status.get("state") == "running":
                return self.status["id"] if budget is None else None
            job_id = secrets.token_hex(8)
            self.status = {"id": job_id, "state": "running"}
            Thread(target=self._run, args=(job_id, local_only, budget), daemon=True).start()
            return job_id

    def snapshot(self):
        with self.lock:
            return dict(self.status)

    def _run(self, job_id, local_only, budget):
        command = [sys.executable, "-m", "learning", "--data-dir", str(self.folder)]
        if local_only:
            command.append("--skip-sync")
        if budget is not None:
            matchup, total = budget
            command.extend(("--expected-matchup", str(matchup), "--planning-limit", str(total)))
        error = ""
        try:
            result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=3600, check=False)
            state = {0: "completed", 2: "partial"}.get(result.returncode, "failed")
            if state == "failed":
                error = (result.stderr or result.stdout)[-12000:].strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            state, error = "failed", str(exc)
        with self.lock:
            self.status = {"id": job_id, "state": state, "error": error}


@dataclass
class Conversation:
    turns: list = field(default_factory=list)
    lock: Lock = field(default_factory=Lock)


class Conversations:
    def __init__(self):
        self.sessions = OrderedDict()
        self.lock = Lock()

    def get(self, browser, provider):
        with self.lock:
            key = (browser, provider)
            if key not in self.sessions:
                self.sessions[key] = Conversation()
            self.sessions.move_to_end(key)
            if len(self.sessions) > 64:
                self.sessions.popitem(last=False)
            return self.sessions[key]


def analyst_settings():
    provider = configuration()
    host = urlsplit(provider.base_url).hostname
    identity = sha256(f"{provider.kind}|{provider.base_url}|{provider.model}".encode()).hexdigest()[:16]
    return provider, identity, host


def ask(question, conversation, provider, data, folder):
    evidence = Evidence(data, folder / "fantasy.sqlite", folder / "forecasts")
    turn = answer(question, conversation.turns, provider, registry(evidence))
    conversation.turns.append(turn)
    del conversation.turns[:-12]
