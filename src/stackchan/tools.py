"""Agent tools shared by every backend: expressions, head movement, camera, web search, and goodbyes."""

import asyncio
import base64
import json
import logging

from .camera import CAMERA


HEAD = "self.robot.set_head_angles"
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

    def __init__(self, device, prompts, search=None):
        self.device = device
        self.prompts = prompts
        self.search = search
        self.photo_taken = False
        self.head_still_at = 0.0  # event loop time when the last head turn has settled
        self.looked_up = False  # a lookup has returned, and its doubtful face waits for the answer to start

    async def speaking(self):
        """Call before playing reply audio: the answer to a lookup clears its doubtful face."""
        if self.looked_up:
            self.looked_up = False
            await self.device.send("llm", emotion="neutral")

    def instructions(self, spoken=False):
        return system_prompt(self.prompts, self.search is not None, spoken)

    @classmethod
    def tool_specs(cls, search, head, camera):
        """The tools a session offers: search when a backend has it, head and camera when the robot does."""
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
        if camera:
            tools.append(spec("take_photo", "Capture one new photo when the user asks to see, identify, read, "
                              "or describe something in front of the robot.", {}))
        return tools

    def specs(self):
        return self.tool_specs(self.search is not None, HEAD in self.device.tools, CAMERA in self.device.tools)

    async def call(self, name, arguments):
        """Return (result dict, JPEG data URL or None). The photo is for the backend to show the model."""
        try:
            args = json.loads(arguments or "{}")
            if name == "show_emotion" and args.get("emotion") in self.FACES:
                self.looked_up = False  # the model's choice outlasts the lookup's face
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
                await self.device.send("llm", emotion="doubtful")
                try:
                    return await self.search(query.strip()), None
                finally:  # flagged only now, so words said before the lookup still play with the face up
                    self.looked_up = True
            if name == "look" and HEAD in self.device.tools:
                yaw, pitch = args["yaw"], args["pitch"]
                if (type(yaw) is int and self.YAW[0] <= yaw <= self.YAW[1]
                        and type(pitch) is int and self.PITCH[0] <= pitch <= self.PITCH[1]):
                    result = await self.device.rpc("tools/call", {"name": HEAD, "arguments": {
                        "yaw": yaw, "pitch": pitch, "speed": self.HEAD_SPEED}})
                    self.head_still_at = asyncio.get_running_loop().time() + self.HEAD_SETTLE
                    return result, None
            if name == "take_photo" and CAMERA in self.device.tools:
                if self.photo_taken:
                    return {"error": "A capture was already requested for this turn. Use the previous result."}, None
                self.photo_taken = True
                await asyncio.sleep(self.head_still_at - asyncio.get_running_loop().time())
                jpeg = await self.device.camera.take_photo(self.device.rpc)
                image = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
                return {"success": True, "message": "Answer the user's visual question from the attached photo."}, image
            return {"error": "Unavailable action or out-of-range arguments"}, None
        except TimeoutError:
            return {"error": "Device did not acknowledge the requested action in time"}, None
        except (KeyError, ValueError, TypeError) as exc:
            logging.debug("Tool %s failed: %r", name, exc)
            return {"error": str(exc)}, None
