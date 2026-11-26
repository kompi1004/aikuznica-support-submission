"""Bind Matvey's existing search functions. This module contains no search index."""

from dataclasses import dataclass
from typing import Awaitable, Callable

from .schemas import ToolInputError

@dataclass(frozen=True)
class SearchTools:
    search_products: Callable[..., Awaitable[dict]]
    get_product_options: Callable[..., Awaitable[dict]]
    search_knowledge: Callable[..., Awaitable[dict]]

    async def execute(self, name: str, arguments: dict) -> dict:
        if name == "search_products":
            return await self.search_products(**arguments, filters=None)
        if name == "get_product_options":
            if (arguments["group_id"] is None) == (arguments["offer_id"] is None):
                raise ToolInputError("provide_exactly_one_product_identifier")
            return await self.get_product_options(**arguments, filters=None)
        if name == "search_knowledge":
            return await self.search_knowledge(**arguments)
        raise ToolInputError("unknown_tool")
