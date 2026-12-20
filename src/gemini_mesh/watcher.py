import asyncio
import logging
import os
import time
import uuid
from datetime import date
from pathlib import Path

import yaml
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .protocol import parse


def stamp(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def destination(folder, name):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    return path if not path.exists() else folder / (uuid.uuid4().hex + "-" + name)


class Watcher(FileSystemEventHandler):
    def __init__(self, store, wake):
        self.store, self.wake = store, wake
        self.cfg = store.cfg
        self.bus = self.cfg.bus_dir
        self.outbox = self.bus / "outbox"
        self.tasks = {}
        self.observer = Observer()

    def on_any_event(self, event):
        if not event.is_directory and event.event_type in ("created", "modified", "moved"):
            self.loop.call_soon_threadsafe(self.schedule, Path(event.dest_path or event.src_path))

    def schedule(self, path):
        if path.name == '.wake':
            self.wake.set()
            return
        if path.suffix.lower() == ".md" and path not in self.tasks:
            self.tasks[path] = asyncio.create_task(self.process(path))

    def finish(self, path):
        if path.exists():
            m, _ = parse(path.read_text("utf-8-sig"), self.cfg)
            if self.store.enqueue_message(m, path):
                self.wake.set()
        with self.store.db as db:
            db.execute("DELETE FROM imports WHERE path=?", (str(path),))

    async def process(self, path, timeout=10):
        moved = False
        deadline = time.monotonic() + timeout
        try:
            while True:
                before = stamp(path)
                await asyncio.sleep(.3)
                try:
                    if before != stamp(path):
                        raise ValueError("文件持续写入")
                    m, _ = parse(path.read_text("utf-8-sig"), self.cfg)
                    if before != stamp(path):
                        raise ValueError("内容变动")
                except (ValueError, yaml.YAMLError, PermissionError) as exc:
                    if time.monotonic() < deadline:
                        continue
                    dest = destination(self.bus / "deadletter", path.name)
                    os.replace(path, dest)
                    dest.with_suffix(".error.txt").write_text(str(exc), encoding="utf8")
                    self.store.notify("toast", "格式错误，请检查异常队列")
                    return
                dest = destination(self.bus / "archive" / date.today().isoformat() /
                                   m["conversation"], path.name)
                # Persist intent before crossing the filesystem/SQLite boundary.
                with self.store.db as db:
                    db.execute("INSERT OR IGNORE INTO imports VALUES(?)", (str(dest),))
                os.replace(path, dest)
                moved = True
                self.finish(dest)
                return
        except FileNotFoundError:
            return
        except Exception:
            logging.exception("导入失败 %s", path)
        finally:
            self.tasks.pop(path, None)
            if moved and path.exists() and not asyncio.current_task().cancelling():
                self.schedule(path)

    async def run(self):
        self.loop = asyncio.get_running_loop()
        self.observer.schedule(self, str(self.outbox), recursive=False)
        self.observer.start()
        try:
            while True:
                for row in self.store.db.execute("SELECT path FROM imports").fetchall():
                    try:
                        self.finish(Path(row[0]))
                    except Exception:
                        logging.exception("恢复导入失败 %s", row[0])
                for path in self.outbox.glob("*.md"):
                    self.schedule(path)
                await asyncio.sleep(self.cfg.fallback_scan_interval_sec)
        finally:
            self.observer.stop()
            self.observer.join()
            await asyncio.sleep(0)
            tasks = list(self.tasks.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


