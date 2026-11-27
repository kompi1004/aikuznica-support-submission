"""Bind the three search tools to the consultation engine."""

from dataclasses import dataclass
from typing import Awaitable, Callable

from .schemas import ToolInputError

@dataclass(frozen=True)
class SearchTools:
    search_products: Callable[..., Awaitable[dict]]
    get_product_options: Callable[..., Awaitable[dict]]
    search_knowledge: Callable[..., Awaitable[dict]]

    async def execute(self, name: str, arguments: dict, *, license_conditions=None) -> dict:
        if name == "search_products":
            return await self.search_products(**arguments, filters=None)
        if name == "get_product_options":
            arguments = {key: None if key in {"group_id", "offer_id"}
                         and isinstance(value, str) and value.strip().casefold() in {"null", "none"} else value
                         for key, value in arguments.items()}
            if (arguments["group_id"] is None) == (arguments["offer_id"] is None):
                raise ToolInputError("provide_exactly_one_product_identifier")
            filters = {"license_conditions": license_conditions} if license_conditions else None
            return await self.get_product_options(**arguments, filters=filters)
        if name == "search_knowledge":
            return await self.search_knowledge(**arguments)
        raise ToolInputError("unknown_tool")
