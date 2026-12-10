"""AstrBot lifecycle for the independently enabled Yingying tools plugin."""

import time

from astrbot.api.star import Context, Star, StarTools, register

from .service import Delegations


@register("astrbot_plugin_yingying_tools", "Local", "盈盈笔记、订阅与定时委托", "0.1.0")
class YingyingTools(Star):
    delegation_api_version = 1

    def __init__(self, context: Context):
        super().__init__(context)
        self.delegations = None

    async def initialize(self):
        directory = StarTools.get_data_dir("astrbot_plugin_yingying_tools")
        self.delegations = Delegations(directory / "delegations.sqlite3", lambda: time.time_ns() // 1_000_000)

    async def terminate(self):
        service, self.delegations = self.delegations, None
        if service is not None:
            service.close()
