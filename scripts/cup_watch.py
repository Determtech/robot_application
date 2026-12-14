"""Is the table clear? A local vision model boxes every cup in the head camera picture; plain geometry then decides
whether each one stands on the table or in the robot's tray.

The model is not asked to count or to say where a cup is: on a picture with 1 cup on the table and 2 in the tray it
answered 2 and 1, while its boxes were right. The tray is fixed to the robot, like the camera, so it is always at
the same place in the picture (TRAY, for the Femto Bolt at 1280x720).

Try it on a picture:  ~/determ/XLeRobot/.venv/bin/python scripts/cup_watch.py picture.png
"""

import base64
import json
import re
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass

TRAY = (570, 245, 880, 520)  # left, top, right, bottom: where the base of a cup in the tray can be
PICTURE = (1280, 720)
# Enlarged views of the table, after the whole picture. A clear cup lying next to the gripper was missed in 4 of 5
# looks at the whole picture and in none of 18 at the left half (2026-12-14).
VIEWS = ((0, 0, 1280, 720, 1), (310, 0, 650, 480, 2), (570, 0, 980, 300, 2))  # left, top, right, bottom, zoom
PROMPT = (
    "Detect every drinking cup in this image: paper cups, clear plastic cups and mugs, standing or lying down, with "
    "or without a lid or straw, also when partly hidden. Clear plastic cups are hard to see, look carefully. Do not "
    "report the white cube with black markers, the robot arm, the grey tray or the storage boxes. Answer with JSON "
    'only: a list of {"box_2d": [ymin, xmin, ymax, xmax], "label": "cup"} with coordinates from 0 to 1000. '
    "Answer [] when there is no cup."
)


class LookFailed(RuntimeError):
    """The picture or the answer is unusable. Never to be read as 'no cups'."""


@dataclass(frozen=True)
class Look:
    table: int
    tray: int
    time: float = 0.0

    @property
    def clear(self) -> bool:
        return self.table == 0

    def __str__(self) -> str:
        return f"{self.table} on the table, {self.tray} in the tray"


def parse_boxes(answer: str) -> list[tuple[float, float, float, float]]:
    """[(left, top, right, bottom)] from 0 to 1. Anything but a well-formed list is a failed look."""
    match = re.search(r"\[.*\]", answer, re.S)
    try:
        boxes = []
        for item in json.loads(match.group(0)):
            top, left, bottom, right = (float(v) / 1000 for v in item["box_2d"])
            if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
                raise ValueError("box outside the picture")
            boxes.append((left, top, right, bottom))
        return boxes
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        raise LookFailed(f"unusable answer from the vision model: {answer[:120]!r}") from e


def in_tray(box: tuple[float, float, float, float]) -> bool:
    x, base = (box[0] + box[2]) / 2 * PICTURE[0], box[3] * PICTURE[1]
    return TRAY[0] <= x <= TRAY[2] and TRAY[1] <= base <= TRAY[3]


class CupDetector:
    def __init__(self, model: str, url: str = "http://127.0.0.1:11434", timeout_s: float = 20.0) -> None:
        self.model, self.url, self.timeout_s = model, url, timeout_s

    def load(self, timeout_s: float = 180.0) -> None:
        """Bring the model into memory; the first answer is slow otherwise."""
        self._chat({"messages": []}, timeout_s)

    def _chat(self, body: dict, timeout_s: float) -> dict:
        body = {"model": self.model, "stream": False, "keep_alive": "10m", **body}
        request = urllib.request.Request(
            f"{self.url}/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"}
        )
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(request, timeout=timeout_s) as reply:
                return json.load(reply)
        except (OSError, ValueError) as e:
            raise LookFailed(f"vision model {self.model} did not answer: {e}") from e

    def __call__(self, rgb) -> Look:
        """Every view must be free of cups on the table for the look to be clear."""
        if (rgb.shape[1], rgb.shape[0]) != PICTURE:
            raise LookFailed(f"expected a {PICTURE[0]}x{PICTURE[1]} picture, got {rgb.shape[1]}x{rgb.shape[0]}")
        if rgb.mean() < 25 or rgb.std() < 15:
            raise LookFailed("the head camera picture is dark or blank")
        taken, tray = time.monotonic(), 0
        for view in VIEWS:
            boxes = self.boxes(rgb, view)
            inside = sum(map(in_tray, boxes))
            tray = max(tray, inside)
            if len(boxes) > inside:
                return Look(len(boxes) - inside, tray, taken)
        return Look(0, tray, taken)

    def boxes(self, rgb, view) -> list[tuple[float, float, float, float]]:
        """The cups in one view, as boxes in the whole picture from 0 to 1."""
        import cv2

        left, top, right, bottom, zoom = view
        part = cv2.cvtColor(rgb[top:bottom, left:right], cv2.COLOR_RGB2BGR)
        part = cv2.resize(part, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC) if zoom != 1 else part
        _, png = cv2.imencode(".png", part)
        reply = self._chat({
            "think": False, "options": {"temperature": 0, "num_predict": 800},
            "messages": [{"role": "user", "content": PROMPT, "images": [base64.b64encode(png).decode()]}],
        }, self.timeout_s)
        width, height = PICTURE
        return [
            ((left + b[0] * (right - left)) / width, (top + b[1] * (bottom - top)) / height,
             (left + b[2] * (right - left)) / width, (top + b[3] * (bottom - top)) / height)
            for b in parse_boxes((reply.get("message") or {}).get("content", ""))
        ]


def in_background(work) -> None:
    threading.Thread(target=work, daemon=True).start()


class TableWatcher:
    """Looks every few seconds without holding up the arm. ``clear_since`` is set by two clear looks in a row."""

    def __init__(self, look, every_s: float = 4.0, clock=time.monotonic, start=in_background) -> None:
        self._look, self._every_s, self._clock, self._start = look, every_s, clock, start
        self.reset()

    def reset(self) -> None:
        """Forget what was seen; a look still under way is ignored when it arrives."""
        self._round = object()
        self._busy, self._next, self._streak = False, 0.0, 0
        self.clear_since: float | None = None

    def update(self, image) -> None:
        if self._busy or self._clock() < self._next:
            return
        self._busy, self._next = True, self._clock() + self._every_s
        this_round = self._round

        def work():
            try:
                look, problem = self._look(image), None
            except Exception as e:
                look, problem = None, e
            if this_round is not self._round:
                return
            if look is not None and look.clear:
                self._streak += 1
                if self._streak >= 2 and self.clear_since is None:
                    self.clear_since = self._clock()
            else:  # cups, or no usable answer
                self._streak, self.clear_since = 0, None
            print(f"cups: {look}" if look is not None else f"cups: could not look ({problem})", flush=True)
            self._busy = False

        self._start(work)


if __name__ == "__main__":
    import cv2

    for path in sys.argv[1:]:
        print(path, CupDetector("gemma4:26b", timeout_s=120)(cv2.cvtColor(cv2.imread(path), cv2.COLOR_BGR2RGB)))
