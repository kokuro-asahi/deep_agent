"""Clean model-authored file links and repair legacy messages."""
import re

from app.sandbox.delivery import ARTIFACT_PATH, is_sandbox_artifact_url

# Match the reserved route even if a model prepended a foreign origin.
_ROUTE = r"(?:(?:https?:)?//[^\s/()<>]+)?(?:/_ui)?/v1/artifacts/sandbox/[^\s)<>]+"
_LINK = re.compile(r"!?\[([^\]\n]*)\]\((" + _ROUTE + r")\)|(" + _ROUTE + r")", re.I)
_MARKDOWN = re.compile(r"!?\[([^\]\n]+)\]\(([^\s)]+)\)")


def downloads(artifacts):
    files = {}
    for item in artifacts:
        if item.get("type") != "file":
            continue
        meta = item.get("metadata") or {}
        url = meta.get("url")
        if is_sandbox_artifact_url(url):
            files[url] = meta.get("file_name") or "文件"
    return files


def clean_line(text, files):
    # Keep external research citations. Remove model-authored download targets.
    text = _LINK.sub(lambda match: match[1] or "见交付文件", text)

    def clean_markdown(match):
        label, target = match.groups()
        if ("下载" in label or target.startswith(("sandbox:", "/workspace/"))
                or any(name in label for name in files.values())):
            return label
        return match[0]

    return _MARKDOWN.sub(clean_markdown, text)


class DeliveryText:
    """Hold only potential links until a line is complete, including split SSE tokens."""

    def __init__(self):
        self.files = {}
        self.pending = ""

    def feed(self, text):
        if not self.files:
            return text
        lines = (self.pending + text).split("\n")
        self.pending = lines.pop()
        output = "".join(clean_line(line, self.files) + "\n" for line in lines)
        # Keep a possible URL scheme, relative path or Markdown opener.
        start = re.search(r"[\[!/]|https?:|(?:h|ht|htt|http|https)$", self.pending, re.I)
        end = start.start() if start else len(self.pending)
        output += self.pending[:end]
        self.pending = self.pending[end:]
        return output

    def finish(self):
        text = clean_line(self.pending, self.files) if self.files else ""
        self.pending = ""
        return text


def delivered_message(message, artifacts):
    stream = DeliveryText()
    stream.files.update(downloads(artifacts))
    return stream.feed(message) + stream.finish()


def repair_links(text, files):
    """For legacy messages trust only exact descriptors from the same run."""
    if not text or not files or ARTIFACT_PATH not in text:
        return text
    by_token = {url.split("/")[-2]: url for url in files}

    def replace(match):
        raw = match[2] or match[3]
        token = raw.split(ARTIFACT_PATH, 1)[-1].split("/", 1)[0]
        url = by_token.get(token)
        if not url:
            return match[1] or "见交付文件"
        if match[1] is None:
            return url
        return f"[{match[1]}]({url})"

    return _LINK.sub(replace, text)


def repaired_deltas(rows, files):
    """Repair across persisted chunk boundaries without changing SSE sequence IDs."""
    deltas = [row for row in rows if row["event"] == "message.delta"]
    text = "".join(row["data"]["text"] for row in deltas)
    fixed = repair_links(text, files)
    if fixed == text:
        return {}
    # Repartition only the affected spans. The replacement goes in the last
    # chunk of each span so a reconnect cannot lose the end of a signed path.
    result = {}
    matches = iter(_LINK.finditer(text))
    match = next(matches, None)
    offset = 0
    for row in deltas:
        original = row["data"]["text"]
        end = offset + len(original)
        parts = []
        while match and match.start() < end:
            if offset < match.start():
                parts.append(text[offset:match.start()])
            offset = min(end, match.end())
            if match.end() > end:
                break
            parts.append(repair_links(match.group(), files))
            match = next(matches, None)
        parts.append(text[offset:end])
        offset = end
        value = "".join(parts)
        if value != original:
            result[row["sequence"]] = value
    return result
