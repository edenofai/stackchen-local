"""Agent tools shared by every backend: expressions, head movement, camera, web search, and goodbyes."""

import asyncio
import base64
import json
import logging

from .camera import CAMERA


HEAD = "self.robot.set_head_angles"
MAX_QUERY = 400  # Tavily's query limit, and ample for a spoken question


def spec(name, description, properties):
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties,
                           "required": list(properties), "additionalProperties": False}}


def system_prompt(prompts, search, spoken=False):
    """The personality, then guidance for the tools; spoken adds the plain-speech rule a synthesizer needs."""
    return "\n\n".join([prompts["personality"], *([prompts["system/search"]] if search else []),
                        prompts["system/camera"], prompts["system/goodbye"],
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

    def instructions(self, spoken=False):
        return system_prompt(self.prompts, self.search is not None, spoken)

    @classmethod
    def tool_specs(cls, prompts, search, head, camera):
        """The tools a session offers: search when a backend has it, head and camera when the robot does."""
        face = {"emotion": {"type": "string", "enum": cls.FACES}}
        tools = [spec("show_emotion", prompts["tools/show_emotion"], face),
                 spec("end_conversation", prompts["tools/end_conversation"], {})]
        if search:
            tools.append(spec("search_web", prompts["tools/search_web"], {
                "query": {"type": "string", "description": prompts["tools/search_web-query"]}}))
        if head:
            tools.append(spec("look", prompts["tools/look"], {
                "yaw": {"type": "integer", "minimum": cls.YAW[0], "maximum": cls.YAW[1]},
                "pitch": {"type": "integer", "minimum": cls.PITCH[0], "maximum": cls.PITCH[1]},
            }))
        if camera:
            tools.append(spec("take_photo", prompts["tools/take_photo"], {}))
        return tools

    def specs(self):
        return self.tool_specs(self.prompts, self.search is not None, HEAD in self.device.tools,
                               CAMERA in self.device.tools)

    async def call(self, name, arguments):
        """Return (result dict, JPEG data URL or None). The photo is for the backend to show the model."""
        try:
            args = json.loads(arguments or "{}")
            if name == "show_emotion" and args.get("emotion") in self.FACES:
                await self.device.send("llm", emotion=args["emotion"])
                return {"sent": args["emotion"]}, None
            if name == "end_conversation":
                self.device.goodbye = True
                self.device.note_activity()  # the goodbye may come in a follow-up reply
                return {"success": True, "message": self.prompts["tools/end_conversation-result"]}, None
            if name == "search_web" and self.search:
                query = args["query"]
                if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY:
                    return {"error": "Provide a short, specific search question."}, None
                return await self.search(query.strip()), None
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
                return {"success": True, "message": self.prompts["tools/take_photo-result"]}, image
            return {"error": "Unavailable action or out-of-range arguments"}, None
        except TimeoutError:
            return {"error": "Device did not acknowledge the requested action in time"}, None
        except (KeyError, ValueError, TypeError) as exc:
            logging.debug("Tool %s failed: %r", name, exc)
            return {"error": str(exc)}, None
