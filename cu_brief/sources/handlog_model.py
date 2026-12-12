"""Shared Handlog routes and directory entries for the two reader formats."""

import re
from dataclasses import dataclass

BASE = "https://cuhandlog.ru"
READER = "https://note.cuhandlog.ru"
SEED = "/space/e5dfbae9-cb93-4db7-a067-729cb706d49b/article/36b29d9f-a4ed-4395-9f20-15b62af6d819"
UUID = r"[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12}"
ARTICLE = re.compile(rf"/space/{UUID}/article/{UUID}")
SCOPE = "handbook"


@dataclass(frozen=True)
class Entry:
    path: str
    title: str
    parent: str
    section: str
    unavailable: bool
