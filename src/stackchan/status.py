"""What the console's Home page shows: the robots the bridge has talked to, and its latest log lines."""

import asyncio
import logging
import time
from collections import deque

from .camera import CAMERA
from .tools import HEAD


LOG_LINES = 300  # log lines Home keeps; the terminal has the rest
REFRESH = 60  # seconds between battery and Wi-Fi reads while a robot is connected
# xiaozhi firmware tools. tools/list leaves out INFO, a "user-only" tool, but tools/call runs it all the same.
STATUS, INFO = "self.get_device_status", "self.get_system_info"
TOOLS = {HEAD: "head", CAMERA: "camera"}  # the robot tools the agent uses, as Home names them


def row(label, value, note=None, problem=False):
    """One row of a table on Home. A problem row is shown as a warning."""
    return {"label": label, "value": value, "note": note, "problem": problem}


def announce(item):
    """Log a row the way every part of the bridge reports in at startup: "Label: value — note", a problem as a
    warning."""
    text = f"{item['label']}: {item['value']}" + (f" — {item['note']}" if item["note"] else "")
    logging.log(logging.WARNING if item["problem"] else logging.INFO, "%s", text)


class Terminal(logging.Formatter):
    """The terminal's log lines: warnings in yellow and errors in red when color is on."""

    def __init__(self, color):
        super().__init__("%(levelname)s %(message)s")
        self.color = color

    def format(self, record):
        text = super().format(record)
        if not self.color or record.levelno < logging.WARNING:
            return text
        return f"\033[{31 if record.levelno >= logging.ERROR else 33}m{text}\033[0m"


def about(info):
    """The parts of self.get_system_info that Home shows."""
    application, board = info.get("application") or {}, info.get("board") or {}
    return {"firmware": application.get("version"), "board": board.get("name"), "ip": board.get("ip")}


def condition(status):
    """The parts of self.get_device_status that Home shows."""
    battery, network = status.get("battery") or {}, status.get("network") or {}
    return {"battery": battery.get("level"), "charging": battery.get("charging"),
            "volume": (status.get("audio_speaker") or {}).get("volume"),
            "wifi": network.get("ssid"), "signal": network.get("signal"),
            "temperature": (status.get("chip") or {}).get("temperature")}


class Robots:
    """Each robot seen since the bridge started: its details while connected, and the last ones read after."""

    def __init__(self):
        self.known = {}  # device id -> details

    def connected(self, device):
        robot = self.known.setdefault(device.id, {"id": device.id})
        robot.update(connected=True, session=device.session_id, since=time.time(), seen=time.time())

    def left(self, device):
        robot = self.known.get(device.id)
        if robot and robot["session"] == device.session_id:  # not when a newer session of this robot is open
            robot.update(connected=False, seen=time.time())

    def report(self):
        """The robots, connected ones first, then the most recently seen."""
        robots = sorted(self.known.values(), key=lambda robot: (not robot["connected"], -robot["seen"]))
        return [{key: value for key, value in robot.items() if key != "session"} for robot in robots]

    async def watch(self, device):
        """Once the robot's tools are known, read its firmware, then its battery and Wi-Fi every REFRESH seconds."""
        await device.discovered.wait()
        robot = self.known[device.id]
        robot.update(tools=[name for tool, name in TOOLS.items() if tool in device.tools],
                     reports=STATUS in device.tools)
        if not robot["reports"]:  # not xiaozhi firmware, or too old to report its status
            return
        try:
            robot.update(about(await device.read(INFO)))
        except Exception as exc:  # reading details for Home must never disturb the conversation
            logging.info("StackChan did not report its firmware (%s)", str(exc) or type(exc).__name__)
        failed = False
        while True:
            try:
                robot.update(condition(await device.read(STATUS)), checked=time.time())
            except Exception as exc:
                if not failed:
                    logging.info("StackChan did not report its status (%s)", str(exc) or type(exc).__name__)
                failed = True
            await asyncio.sleep(REFRESH)


class Log(logging.Handler):
    """The latest log lines, numbered so the console can ask for just the ones it has not shown."""

    def __init__(self, size=LOG_LINES):
        super().__init__(logging.INFO)
        self.lines = deque(maxlen=size)
        self.count = 0

    def emit(self, record):
        try:
            text = self.format(record)  # the message, and the traceback for logging.exception
        except Exception:
            self.handleError(record)
            return
        self.count += 1
        self.lines.append({"id": self.count, "time": record.created, "level": record.levelname.lower(), "text": text})

    def since(self, after):
        """The kept lines numbered above after, oldest first."""
        with self.lock:  # emit() runs under the same lock, from any thread
            return [line for line in self.lines if line["id"] > after]
