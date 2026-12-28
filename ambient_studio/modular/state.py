"""Persist completed steps and resume only unchanged work."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from ambient_studio.modular.manifest import Job
from ambient_studio.modular.process import display_command, execute, partial_path

VERSION = 1


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temp, path)


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def digest(data) -> str:
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class Context:
    def __init__(self, job: Job, *, dry_run: bool = False, force: bool = False):
        self.job = job
        self.dry_run = dry_run
        self.force = force
        name = "resume_state.swap.json" if job.swap_video else "resume_state.json"
        self.path = job.work_dir / name
        self.state = {"version": VERSION, "job": job.id, "steps": {}}
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Could not read {self.path}: {exc}. Move or delete this state file to start over.") from exc
            if not isinstance(loaded, dict) or not isinstance(loaded.get("steps"), dict):
                raise ValueError(f"Invalid resume state: {self.path}")
            self.state = loaded
        self.fingerprints: dict[str, str] = {}
        self._hashes: dict[Path, str] = {}

    def input_hash(self, path: Path) -> str:
        if path not in self._hashes:
            self._hashes[path] = file_hash(path)
        return self._hashes[path]

    def save(self) -> None:
        if not self.dry_run:
            self.state["updated_at"] = datetime.now(timezone.utc).isoformat()
            write_json(self.path, self.state)

    def record(self, name: str) -> dict:
        return self.state["steps"].get(name, {})

    def valid(self, name: str, fingerprint: str) -> bool:
        record = self.record(name)
        if record.get("status") != "completed" or record.get("fingerprint") != fingerprint:
            return False
        files = record.get("files") or []
        if not files:
            return False
        for item in files:
            path = Path(item["path"])
            if not path.is_file():
                return False
            stat = path.stat()
            if stat.st_size != item["size"] or stat.st_mtime_ns != item["mtime_ns"]:
                return False
        return True

    def step(
        self,
        name: str,
        settings: dict,
        outputs: Callable[[], list[Path]],
        action: Callable[[], dict | None],
        *,
        require: bool = False,
    ) -> dict:
        fingerprint = digest({"version": VERSION, **settings})
        previous = self.fingerprints.get(name)
        self.fingerprints[name] = fingerprint
        if not self.force and self.valid(name, fingerprint):
            print(f"[{self.job.id}] Resume: {name} already completed", flush=True)
            return self.record(name).get("data", {})
        if require:
            raise ValueError(f"[{self.job.id}] {name} is missing or out of date. Run the earlier stage first.")
        if self.dry_run:
            print(f"[{self.job.id}] Dry run: {name}", flush=True)
            return action() or {}

        print(f"[{self.job.id}] Starting {name}", flush=True)
        self.state["status"] = "running"
        self.state["steps"][name] = {"status": "running", "fingerprint": fingerprint}
        self.save()
        try:
            data = action() or {}
            files = []
            for path in outputs():
                if not path.is_file() or path.stat().st_size == 0:
                    raise ValueError(f"[{self.job.id}] {name} did not produce {path}")
                stat = path.stat()
                files.append({"path": str(path), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns})
        except BaseException as exc:
            self.state["status"] = "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
            self.state["steps"][name] = {
                "status": self.state["status"],
                "fingerprint": fingerprint,
                "error": str(exc) or type(exc).__name__,
            }
            self.save()
            raise
        self.state["steps"][name] = {
            "status": "completed",
            "fingerprint": fingerprint,
            "files": files,
            "data": data,
        }
        self.save()
        return data

    def command(self, command: list[str], *, live: bool = False) -> str:
        print(display_command(command), flush=True)
        if self.dry_run:
            return ""
        return execute(command, live=live)

    def encode(self, arguments: list[str], output: Path) -> None:
        temp = partial_path(output)
        command = [*arguments, str(temp)]
        if self.dry_run:
            self.command(command, live=True)
            return
        output.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.command(command, live=True)
            if not temp.is_file() or temp.stat().st_size == 0:
                raise ValueError(f"FFmpeg finished without producing {temp}")
            os.replace(temp, output)
        finally:
            temp.unlink(missing_ok=True)
