"""Agent tools shared by every backend: expressions, head movement, camera, web search, and goodbyes."""

import asyncio
import base64
import json
import logging
import secrets

from .camera import CAMERA


HEAD = "self.robot.set_head_angles"
NATIVE_GESTURES = {"nod": "self.robot.nod", "shake_head": "self.robot.shake_head"}
MAX_QUERY = 400  # Tavily's query limit, and ample for a spoken question

SEARCH_INSTRUCTIONS = (
    "Use 'search_web' before answering questions about current or changing public facts, such as news, forecasts, "
    "scores, release versions or prices, and when asked to look something up. Ask for a location if needed. "
    "For ordinary conversation or stable facts, answer directly. Before searching, say a few words such as "
    "\"Let me look that up\", then call it right away. After searching, briefly answer in the user's "
    "language and name the source aloud. If the lookup fails, state the reason. Do not guess or automatically retry."
)
CAMERA_INSTRUCTIONS = (
    "When the user asks what you see or asks you to inspect an object, call 'take_photo' once and answer from "
    "the returned image. If asked just to turn or look left or right, use look alone. If capture fails or the "
    "image is unclear, tell the user."
)
GOODBYE_INSTRUCTIONS = (
    "When the user says goodbye or good night, or asks you to sleep, call 'end_conversation' tool, "
    "then say a short goodbye."
)


def spec(name, description, properties):
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties,
                           "required": list(properties), "additionalProperties": False}}


def system_prompt(prompts, search, spoken=False):
    """The personality, then guidance for the tools; spoken adds the plain-speech rule a synthesizer needs."""
    return "\n\n".join([prompts["personality"], *([SEARCH_INSTRUCTIONS] if search else []),
                        CAMERA_INSTRUCTIONS, GOODBYE_INSTRUCTIONS,
                        *([prompts["system/spoken"]] if spoken else [])])


class Toolbox:
    """Runs the model's tool calls against one device. search is an async (query) -> dict, or None."""

    FACES = ["neutral", "happy", "angry", "sad", "sleepy", "doubtful"]
    YAW, PITCH = (-128, 128), (5, 85)  # head limits in degrees
    # set_head_angles returns as soon as the servos start. At this speed the firmware's critically damped
    # spring brings even a 90° turn within about 2° of its target in HEAD_SETTLE seconds.
    HEAD_SPEED, HEAD_SETTLE = 150, 1.2
    GESTURE_POLL, GESTURE_TIMEOUT = 0.1, 6.0  # seconds between status reads and maximum time per gesture
    GESTURE_SETTLE = 0.2  # "done" can arrive with the servo still easing its last 2° into place

    def __init__(self, device, prompts, search=None):
        self.device = device
        self.prompts = prompts
        self.search = search
        self.photo_taken = False
        self.head = asyncio.Lock()  # movements and photos take turns, in the order the model asked for them
        self.head_still_at = 0.0  # event loop time when the last head turn has settled, for the next to wait for
        self.gestures = set()  # tasks holding the head until a started gesture ends
        self.looked_up = False  # a lookup has returned, and its doubtful face waits for the answer to start
        self.faces = 0  # faces the model has picked, so a lookup can tell if one was picked while it ran

    async def speaking(self):
        """Call before playing reply audio: the answer to a lookup clears its doubtful face."""
        if self.looked_up:
            self.looked_up = False
            await self.device.send("llm", emotion="neutral")

    def instructions(self, spoken=False):
        return system_prompt(self.prompts, self.search is not None, spoken)

    @classmethod
    def tool_specs(cls, search, head, camera, *, native_tools=()):
        """The tools a session offers: search when a backend has it, head, gestures and camera when the robot does."""
        face = {"emotion": {"type": "string", "enum": cls.FACES}}
        tools = [spec("show_emotion", "Change the expression on your screen.", face),
                 spec("end_conversation", "Stop listening after your goodbye, when the user says goodbye or "
                      "good night or asks you to sleep.", {})]
        if search:
            tools.append(spec("search_web", "Look up current public facts and return a sourced answer.", {
                "query": {"type": "string", "description": "A standalone question with relevant place and date."}}))
        if head:
            tools.append(spec("look", "Set your head position in degrees. Negative yaw is your left.", {
                "yaw": {"type": "integer", "minimum": cls.YAW[0], "maximum": cls.YAW[1]},
                "pitch": {"type": "integer", "minimum": cls.PITCH[0], "maximum": cls.PITCH[1]},
            }))
        # Saying when to call each gesture took the local model from about two in three requested gestures to
        # over nine in ten; without it, a sassy reply often claims the gesture instead of making it.
        for name, description in (("nod", "Use this whenever you agree with the user or you are saying yes."),
                                  ("shake_head", "Use this whenever you disagree with the user or you are saying no.")):
            if NATIVE_GESTURES[name] in native_tools:
                tools.append(spec(name, description, {}))
        if camera:
            tools.append(spec("take_photo", "Capture one new photo when the user asks to see, identify, read, "
                              "or describe something in front of the robot.", {}))
        return tools

    def specs(self):
        return self.tool_specs(self.search is not None, HEAD in self.device.tools, CAMERA in self.device.tools,
                               native_tools=self.device.tools)

    async def _move(self, name, **angles):
        """Look or start a gesture once the movements asked for before it have finished and settled."""
        await self.head.acquire()
        watching = False  # a started gesture keeps the head until it ends
        try:
            # The firmware would retarget a look that is still moving, or stop it short to start a gesture.
            settling = self.head_still_at - asyncio.get_running_loop().time()
            if settling > 0:
                await asyncio.sleep(settling)
            if name != "look":
                result, watching = await self._gesture(NATIVE_GESTURES[name])
                return result
            try:
                return await self.device.rpc("tools/call", {"name": HEAD, "arguments": {
                    **angles, "speed": self.HEAD_SPEED}})
            finally:  # a timed-out or interrupted command may also have started moving the head
                self.head_still_at = asyncio.get_running_loop().time() + self.HEAD_SETTLE
        finally:
            if not watching:
                self.head.release()

    async def _gesture(self, tool):
        """Start a gesture; return (result, watching). The reply goes on once the robot confirms the start, so
        StackChan talks while its head moves, and a task keeps the head until the gesture ends."""
        # A caller-owned ID lets us stop this gesture, on a timeout or cancellation, even if its start
        # acknowledgement was lost.
        request_id = secrets.randbelow(2**31 - 1) + 1
        deadline = asyncio.get_running_loop().time() + self.GESTURE_TIMEOUT
        state = None
        try:
            async with asyncio.timeout_at(deadline):
                state = (await self.device.read(tool, id=request_id))["state"]
        finally:
            if state != "running":
                await self._end_gesture(tool, request_id, state)
        if state != "running":
            return {"success": True} if state == "done" else {"error": f"Device gesture reported {state}"}, False
        watcher = asyncio.create_task(self._watch_gesture(tool, request_id, deadline))
        self.gestures.add(watcher)  # asyncio keeps only a weak reference to a task
        watcher.add_done_callback(self.gestures.discard)
        return {"success": True}, True

    async def _watch_gesture(self, tool, request_id, deadline):
        """Hold the head until a started gesture ends, so the next movement waits for it."""
        state = "running"
        try:
            async with asyncio.timeout_at(deadline):
                while state == "running":
                    await asyncio.sleep(self.GESTURE_POLL)
                    state = (await self.device.read(tool, id=request_id, action="status"))["state"]
            if state != "done":
                logging.warning("%s ended early: %s", tool, state)
        except Exception as exc:  # nothing awaits this task, so say here what ended it
            logging.warning("Stopping %s: %r", tool, exc)
        finally:
            await self._end_gesture(tool, request_id, state)
            self.head.release()

    async def _end_gesture(self, tool, request_id, state):
        """Let the head settle after a gesture, first stopping it on the robot if it may still be running."""
        settle = self.GESTURE_SETTLE if state == "done" else self.HEAD_SETTLE
        self.head_still_at = asyncio.get_running_loop().time() + settle
        if state in (None, "running"):
            try:
                await self.device.rpc("tools/call", {"name": tool, "arguments": {"id": request_id, "action": "cancel"}},
                                      wait_for_reply=False)
            except (OSError, RuntimeError) as exc:
                logging.debug("Could not deliver gesture cancellation: %r", exc)

    async def call(self, name, arguments):
        """Return (result dict, JPEG data URL or None). The photo is for the backend to show the model.

        To stop a call, cancel its task. A gesture's call returns once the robot starts it, and the gesture runs
        to its end; one cancelled before the robot confirms it is stopped there."""
        try:
            args = json.loads(arguments or "{}")
            if not isinstance(args, dict):
                return {"error": "Tool arguments must be a JSON object."}, None
            if name == "show_emotion" and args.get("emotion") in self.FACES:
                self.looked_up = False  # the model's choice outlasts the lookup's face
                self.faces += 1
                await self.device.send("llm", emotion=args["emotion"])
                return {"sent": args["emotion"]}, None
            if name == "end_conversation":
                self.device.goodbye = True
                self.device.note_activity()  # the goodbye may come in a follow-up reply
                return {"success": True, "message": "Say a short goodbye now. You stop listening after it."}, None
            if name == "search_web" and self.search:
                query = args["query"]
                if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY:
                    return {"error": "Provide a short, specific search question."}, None
                faces = self.faces
                await self.device.send("llm", emotion="doubtful")
                try:
                    return await self.search(query.strip()), None
                finally:  # flagged only now, so words said before the lookup still play with the face up
                    if self.faces == faces:  # a face picked in the same reply, so while it ran, stays up
                        self.looked_up = True
            if name == "look" and HEAD in self.device.tools:
                yaw, pitch = args["yaw"], args["pitch"]
                if (type(yaw) is int and self.YAW[0] <= yaw <= self.YAW[1]
                        and type(pitch) is int and self.PITCH[0] <= pitch <= self.PITCH[1]):
                    return await self._move(name, yaw=yaw, pitch=pitch), None
            if name in NATIVE_GESTURES and args == {} and NATIVE_GESTURES[name] in self.device.tools:
                return await self._move(name), None
            if name == "take_photo" and CAMERA in self.device.tools:
                if self.photo_taken:
                    return {"error": "A capture was already requested for this turn. Use the previous result."}, None
                self.photo_taken = True
                async with self.head:  # after the movements asked for before it; the firmware waits for them to stop
                    jpeg = await self.device.camera.take_photo(self.device.rpc)
                image = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
                return {"success": True, "message": "Answer the user's visual question from the attached photo."}, image
            return {"error": "Unavailable action or out-of-range arguments"}, None
        except TimeoutError:
            return {"error": "Device did not acknowledge the requested action in time"}, None
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            logging.debug("Tool %s failed: %r", name, exc)
            return {"error": str(exc)}, None
