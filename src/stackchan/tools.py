"""Agent tools shared by every backend: expressions, head movement, camera, web search, and goodbyes."""

import asyncio
import base64
import json
import logging

from .camera import CAMERA


INSTRUCTIONS = (
    "You are StackChan, a small desk robot. Answer naturally and briefly in the "
    "language the user speaks. Use your face to express emotion when appropriate. "
    "When asked to turn your head, use the head tool. Only claim a movement succeeded "
    "after a successful tool result."
)
CAMERA_INSTRUCTIONS = (
    "When the user asks what you see, what they are holding, or asks you to inspect a real object, "
    "call take_photo once and answer from the returned image. If asked just to turn or look left or "
    "right, use look alone. Use the previous photo for follow-up questions unless a new view is "
    "requested. If capture fails or the image is unclear, tell the user. Only capture on request."
)
SEARCH_INSTRUCTIONS = (
    "Use search_web before answering questions about current or changing public facts, "
    "such as news, forecasts, scores, release versions or prices, and when asked to look something up. "
    "Ask for a location if needed. For ordinary conversation or stable facts, answer directly. "
    "After searching, briefly answer in the user's language and name the source aloud. "
    "If the lookup fails, say you could not verify that fact. Do not guess or automatically retry."
)
GOODBYE_INSTRUCTIONS = (
    "When the user says goodbye or good night, or asks you to sleep or stop listening, call end_conversation, "
    "then say a short goodbye. After it you stop listening until the user wakes you again."
)
FACES = ["neutral", "happy", "angry", "sad", "sleepy", "doubtful"]
HEAD = "self.robot.set_head_angles"
YAW, PITCH = (-128, 128), (5, 85)  # head limits in degrees
# set_head_angles returns as soon as the servos start. At this speed the firmware's critically damped
# spring brings even a 90° turn within about 2° of its target in HEAD_SETTLE seconds.
HEAD_SPEED, HEAD_SETTLE = 150, 1.2
MAX_QUERY = 400  # Tavily's query limit, and ample for a spoken question


def spec(name, description, properties):
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties,
                           "required": list(properties), "additionalProperties": False}}


FACE = spec("show_emotion", "Change the expression on your screen.", {
    "emotion": {"type": "string", "enum": FACES},
})
LOOK = spec("look", "Set your head position in degrees. Negative yaw is your left.", {
    "yaw": {"type": "integer", "minimum": YAW[0], "maximum": YAW[1]},
    "pitch": {"type": "integer", "minimum": PITCH[0], "maximum": PITCH[1]},
})
PHOTO = spec("take_photo", "Capture one new photo when the user asks to see, identify, read, "
             "or describe something in front of the robot.", {})
END = spec("end_conversation", "Stop listening after your goodbye, when the user says goodbye or good night "
           "or asks you to sleep.", {})
SEARCH = spec("search_web", "Look up current public facts and return a sourced answer.", {
    "query": {"type": "string", "description": "A standalone question with relevant place and date."},
})


class Toolbox:
    """Runs the model's tool calls against one device. search is an async (query) -> dict, or None."""

    def __init__(self, device, search=None):
        self.device = device
        self.search = search
        self.photo_taken = False
        self.head_still_at = 0.0  # event loop time when the last head turn has settled

    def instructions(self, personality):
        return "\n\n".join([personality, *([SEARCH_INSTRUCTIONS] if self.search else []), CAMERA_INSTRUCTIONS,
                            GOODBYE_INSTRUCTIONS])

    def specs(self):
        tools = [FACE, END, *([SEARCH] if self.search else [])]
        if HEAD in self.device.tools:
            tools.append(LOOK)
        if CAMERA in self.device.tools:
            tools.append(PHOTO)
        return tools

    async def call(self, name, arguments):
        """Return (result dict, JPEG data URL or None). The photo is for the backend to show the model."""
        try:
            args = json.loads(arguments or "{}")
            if name == "show_emotion" and args.get("emotion") in FACES:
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
                return await self.search(query.strip()), None
            if name == "look" and HEAD in self.device.tools:
                yaw, pitch = args["yaw"], args["pitch"]
                if (type(yaw) is int and YAW[0] <= yaw <= YAW[1]
                        and type(pitch) is int and PITCH[0] <= pitch <= PITCH[1]):
                    result = await self.device.rpc("tools/call", {"name": HEAD, "arguments": {
                        "yaw": yaw, "pitch": pitch, "speed": HEAD_SPEED}})
                    self.head_still_at = asyncio.get_running_loop().time() + HEAD_SETTLE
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
