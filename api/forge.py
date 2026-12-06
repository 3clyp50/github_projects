from asyncio import to_thread
from helpers.api import ApiHandler
from usr.plugins.github_projects import service


class Forge(ApiHandler):
    async def process(self, input, request):
        try:
            if not request.is_json or not isinstance(input, dict):
                raise ValueError("Send a JSON object.")
            return {"ok": True, "data": await to_thread(service.handle, input)}
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}
