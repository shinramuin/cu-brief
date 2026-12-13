"""Shared Handlog routes and directory entries for the two reader formats."""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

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


# A handbook article is also a link directory. Only fetch known file routes.
RESOURCE_MATCH = 'body : ("cuhandlog ru attachments" OR "static centraluniversity ru")'
RESOURCE = re.compile(
    rf"https://(?:(?:note\.)?cuhandlog\.ru/attachments/{UUID}"
    r"|static\.centraluniversity\.ru/[^\s<>()?#]+?\.pdf)"
    r"(?=$|[\s)\]>])",
    re.IGNORECASE,
)


def resources(body):
    links = {}
    for line in body.splitlines():
        for match in RESOURCE.finditer(line):
            # Keep the original URL identity so existing saved blobs and links still match.
            url = match[0].replace(READER + "/", BASE + "/", 1)
            filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
            prefix = line[: match.start()].rstrip(" (")
            if "📎" in prefix:
                label = prefix.rsplit("📎", 1)[-1].strip()
                if label:
                    filename = PurePosixPath(label.replace("\\", "/")).name
            links.setdefault(url, filename)
    return links
