#!/usr/bin/env python3
"""ops_message.py — one readable layout for every message in the nauroLabs ops channel.

About twenty senders write to the ops chat: workflows, Azure jobs, the idea
flow, the PR janitor and agent sessions. Each one used to format its own text.
Some sent HTML. Some sent plain text, so `**` and raw URLs showed literally.
Some sent one line of counts, such as "2 re-run, 1 need attention, 0 errors",
which says that something is wrong but not what, where, or what to do. The
owner reads these messages on a phone, in a second language (PLATFORM.md
§15.4). So every sender now uses this one layout:

    ⚠️ <b>Daily monitor: 1 check needs attention</b>   status + the news itself
    <i>Azure job · 2026-12-13 06:03 UTC</i>            where it came from

    • Site uptime: era: HTTP 503                       one fact on each line

    👉 <b>What to do</b>                                only when the reader must act
    • Open the uptime issue for each site.

    <blockquote expandable>raw tool output</blockquote> collapsed until tapped

    🔗 Open the run · Open the issue                    links, never raw URLs

Rules for the fixed text (ASD-STE100, PLATFORM.md §15.4):
  - one topic in each sentence, active voice, simple tenses
  - at most 20 words in an instruction and 25 words in a description
  - instructions are commands, with the condition first ("If X, do Y.")
  - no contractions and no semicolon joins
  - names, IDs, paths and tool output are forwarded exactly, not rewritten

Everything is escaped when it is rendered. Text is clipped at a word boundary
before it is escaped, and a message that is too long loses whole lines, never
part of a tag. A cut tag makes Telegram refuse the complete message ("can't
parse entities"), which is the worst result: the reader gets nothing at all.

Library use:

    from ops_message import Link, OpsMessage, send
    text = OpsMessage(title="Two sites are down", status="attention",
                      facts=["era: HTTP 503"], links=[Link("Open the run", url)]).render()
    delivery = send(text, token=token, chat_id=chat_id)

Command line (workflows and Azure jobs):

    python scripts/ops_message.py --status failed --title "atlas deploy failed" \\
        --context "master · 1a2b3c4" --fact "The build step failed." \\
        --action "Open the run and read the error." --link "Open the commit|$URL"

  --fact and --action accept **bold** and `code` marks. In GitHub Actions an
  "Open the run" link is added unless --no-run-link is given. --dry-run prints
  the HTML and sends nothing. --html-file sends a message that a script has
  already rendered with this module (autopilot-briefing.py does this).

Environment:
  NAURO_BOT_TOKEN / NAURO_CHAT_ID   the ops bot. The command line also reads the
                                    git-ignored config/ops-bot.local.env.

Exit codes (command line):
  0  sent, printed (--dry-run), or credentials not configured. The last case
     prints a notice: forks and local runs have no bot secret, and
     telegram-health.py reports a channel that is configured but broken.
     --require-credentials makes it exit 1 instead.
  1  Telegram did not accept the message. The reason is printed.
  2  bad arguments
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCAL_CREDS = REPO_ROOT / "config" / "ops-bot.local.env"
TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"

# Telegram refuses text over 4096 characters after it parses the entities. This
# limit is measured on the HTML, which is always longer, so it keeps a margin.
LIMIT = 3900

STATUS_EMOJI = {
    "done": "✅",
    "info": "🧾",
    "attention": "⚠️",
    "failed": "❌",
    "decision": "🟡",
}

# The title is the notification preview on the lock screen. Past this it is cut.
TITLE_CHARS = 90
CONTEXT_CHARS = 160
# One fact on a phone is two or three lines. Longer text belongs in `details`.
ITEM_CHARS = 300
DETAILS_CHARS = 1500

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# Control characters show as boxes on a phone, or make Telegram refuse the text.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WORKFLOW_COMMAND = re.compile(r"^::(?:error|warning|notice|debug)[^:]*::", re.MULTILINE)
_BOLD_MARK = re.compile(r"\*\*(.+?)\*\*")
_CODE_MARK = re.compile(r"`([^`]+)`")


# ----- text helpers ----------------------------------------------------------


class Html(str):
    """Telegram HTML that is already escaped.

    Build it only with the helpers in this module. A plain `str` is always
    escaped when it is rendered, so a PR title that contains `<` or `&` cannot
    break the message.
    """


def _printable(text: object) -> str:
    return _CONTROL.sub("", _ANSI.sub("", str(text)))


def esc(text: object) -> Html:
    return Html(html.escape(_printable(text), quote=False))


def _as_html(value: object) -> str:
    return value if isinstance(value, Html) else esc(value)


def concat(*parts: object) -> Html:
    """Join plain text and Html parts. Plain parts are escaped."""
    return Html("".join(_as_html(part) for part in parts))


def bold(text: object) -> Html:
    return Html(f"<b>{_as_html(text)}</b>")


def italic(text: object) -> Html:
    return Html(f"<i>{_as_html(text)}</i>")


def code(text: object) -> Html:
    return Html(f"<code>{esc(text)}</code>")


def is_web_url(url: str) -> bool:
    parts = urllib.parse.urlsplit(url or "")
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def link(label: object, url: str) -> Html:
    """A named link. An unusable URL keeps the label as plain text."""
    if not is_web_url(url):
        return Html(_as_html(label))
    return Html(f'<a href="{html.escape(url, quote=True)}">{_as_html(label)}</a>')


def inline(text: str) -> Html:
    """Escape, then turn **bold** and `code` marks into tags."""
    escaped = html.escape(_printable(text), quote=False)
    escaped = _BOLD_MARK.sub(r"<b>\1</b>", escaped)
    return Html(_CODE_MARK.sub(r"<code>\1</code>", escaped))


def clip(text: object, limit: int) -> str:
    """Shorten to `limit` characters at a word boundary, with an ellipsis.

    Collapses all whitespace, so one fact cannot become several lines.
    """
    flat = " ".join(_printable(text).split())
    if len(flat) <= limit:
        return flat
    cut = flat[: max(1, limit - 1)]
    space = cut.rfind(" ")
    if space >= limit * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,;:.-–—") + "…"


def clean_log(text: str) -> str:
    """Tool output, made fit to quote: no colour codes and no ::error:: prefixes."""
    text = _printable(text or "")
    text = _WORKFLOW_COMMAND.sub("", text)
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    lines = [line for line in lines
             if not line.startswith(("::group::", "::endgroup::"))]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def first_line(text: str, limit: int = 160) -> str:
    """The first line of tool output that says something."""
    for line in clean_log(text).split("\n"):
        stripped = line.strip(" -•*=#>")
        if stripped:
            return clip(stripped, limit)
    return ""


def key_line(text: str, limit: int = 160) -> str:
    """The line of tool output that names the problem.

    That is the first line, except in a Python traceback, where the error is
    the last line: "Traceback (most recent call last):" says nothing.
    """
    cleaned = clean_log(text)
    if "Traceback (most recent call last)" in cleaned:
        lines = [line.strip() for line in cleaned.split("\n") if line.strip()]
        return clip(lines[-1], limit) if lines else ""
    return first_line(cleaned, limit)


def tail(text: str, limit: int) -> str:
    """The end of a log, because that is where the error is."""
    text = clean_log(text)
    if len(text) <= limit:
        return text
    cut = text[-(limit - 1):]
    newline = cut.find("\n")
    if 0 <= newline < limit * 0.4:
        cut = cut[newline + 1:]
    return "…" + cut


def plural(count: int, singular: str, plural_form: str | None = None) -> str:
    """'1 check', '2 checks'. Used in place of 'check(s)'."""
    word = singular if count == 1 else (plural_form or singular + "s")
    return f"{count} {word}"


def utc_stamp(now: datetime | None = None) -> str:
    """An unambiguous time: 2026-12-13 06:03 UTC."""
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M UTC")


def run_url() -> str:
    """The GitHub Actions run that is sending, or "" outside Actions."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return ""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if not (repo and run_id):
        return ""
    server = os.environ.get("GITHUB_SERVER_URL") or "https://github.com"
    return f"{server}/{repo}/actions/runs/{run_id}"


def source_label() -> str:
    """Where this message comes from, in two or three words."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return "GitHub Actions"
    if os.environ.get("CONTAINER_APP_JOB_NAME"):
        return f"Azure job {os.environ['CONTAINER_APP_JOB_NAME']}"
    return "Local run"


def azure_execution() -> str:
    """The Azure Container Apps job execution name, which finds its log."""
    return os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", "")


# ----- the message -----------------------------------------------------------


@dataclass
class Link:
    label: str
    url: str


@dataclass
class Section:
    heading: str
    items: list = field(default_factory=list)


@dataclass
class OpsMessage:
    """One ops-channel message. Items are plain `str` (escaped) or `Html`."""

    title: str
    status: str = "info"
    context: str = ""
    facts: list = field(default_factory=list)
    sections: list = field(default_factory=list)
    actions: list = field(default_factory=list)
    action_heading: str = "What to do"
    details: str = ""
    links: list = field(default_factory=list)

    def render(self, limit: int = LIMIT) -> str:
        """Telegram HTML that fits in `limit` characters and never cuts a tag."""
        if self.status not in STATUS_EMOJI:
            raise ValueError(f"unknown status {self.status!r}; "
                             f"use one of {', '.join(sorted(STATUS_EMOJI))}")
        lists = [list(self.facts), *(list(s.items) for s in self.sections),
                 list(self.actions)]
        details = clean_log(self.details)
        item_chars = ITEM_CHARS

        while True:
            text = self._compose(lists, details, item_chars)
            if len(text) <= limit:
                return text
            # Give up space in the order a reader misses it least: the raw
            # details first, then items from the end of the longest list, then
            # the length of each item.
            if details:
                details = details[: len(details) // 2] if len(details) > 200 else ""
                continue
            longest = max(lists, key=_droppable)
            if _droppable(longest) > 0:
                _drop_last(longest)
                continue
            if item_chars > 80:
                item_chars = max(80, item_chars // 2)
                continue
            return self._compose([[], *([] for _ in self.sections), []], "", 80,
                                 note="The full message is too long for Telegram. "
                                      "Use the links below.")

    def _compose(self, lists: list, details: str, item_chars: int, note: str = "") -> str:
        facts, *section_items, actions = lists
        lines = [f"{STATUS_EMOJI[self.status]} <b>{esc(clip(self.title, TITLE_CHARS))}</b>"]
        if self.context:
            lines.append(f"<i>{esc(clip(self.context, CONTEXT_CHARS))}</i>")
        if note:
            lines += ["", esc(note)]

        def bullets(items: list) -> list[str]:
            return [f"• {_item(item, item_chars)}" for item in items if _present(item)]

        if bullets(facts):
            lines += ["", *bullets(facts)]
        for section, items in zip(self.sections, section_items):
            if bullets(items):
                lines += ["", f"<b>{esc(section.heading)}</b>", *bullets(items)]
        if bullets(actions):
            lines += ["", f"👉 <b>{esc(self.action_heading)}</b>", *bullets(actions)]
        quoted = clip_block(details, DETAILS_CHARS)
        if quoted:
            lines += ["", f"<blockquote expandable>{esc(quoted)}</blockquote>"]
        usable = [link(item.label, item.url) for item in self.links
                  if isinstance(item, Link) and is_web_url(item.url)]
        if usable:
            lines += ["", "🔗 " + " · ".join(usable)]
        return "\n".join(lines)


class _More(Html):
    """The line that replaces dropped items, so the reader knows they exist."""

    def __new__(cls, count: int) -> "_More":
        instance = super().__new__(cls, f"<i>… and {plural(count, 'more item')}</i>")
        instance.count = count
        return instance


def _present(item: object) -> bool:
    return bool(str(item).strip())


def _item(item: object, limit: int) -> str:
    return item if isinstance(item, Html) else esc(clip(item, limit))


def _droppable(items: list) -> int:
    """How many real items can still be dropped (the last one always stays)."""
    real = [item for item in items if not isinstance(item, _More)]
    return max(0, len(real) - 1)


def _drop_last(items: list) -> None:
    hidden = 1
    if items and isinstance(items[-1], _More):
        hidden += items.pop().count
    items.pop()
    items.append(_More(hidden))


def clip_block(text: str, limit: int) -> str:
    """Shorten multi-line text, keeping its line breaks."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    newline = cut.rfind("\n")
    if newline >= limit * 0.6:
        cut = cut[:newline]
    return cut.rstrip() + "…"


# ----- delivery --------------------------------------------------------------


@dataclass
class Delivery:
    ok: bool
    detail: str
    message_id: int | None = None


_HTTP_HINTS = {
    400: "Telegram refused the chat id or the message text",
    401: "NAURO_BOT_TOKEN is not a valid bot token",
    403: "the bot is blocked, or it is not a member of the chat",
    404: "NAURO_BOT_TOKEN is malformed or revoked",
}


def credentials(*, local_file: bool = False) -> tuple[str, str]:
    """(token, chat_id) for the ops bot. Empty strings when not configured.

    The local file is opt-in. A library caller, such as the PR janitor, must
    not start to send messages only because a developer has the file.
    """
    local: dict[str, str] = {}
    if local_file:
        try:
            for line in LOCAL_CREDS.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    local[key.strip()] = value.strip().strip('"').strip("'")
        except OSError:
            pass
    token = (os.environ.get("NAURO_BOT_TOKEN") or local.get("NAURO_BOT_TOKEN") or "").strip()
    chat = (os.environ.get("NAURO_CHAT_ID") or local.get("NAURO_CHAT_ID") or "").strip()
    return token, chat


def send(text: str, *, token: str, chat_id: str, reply_markup: dict | None = None,
         silent: bool = False, timeout: float = 30, html_mode: bool = True) -> Delivery:
    """Send HTML text. Never raises, and never puts the token in the result.

    If Telegram cannot parse the HTML, the same words go again as plain text.
    A message without bold is a small loss. A message that never arrives is
    the failure this module exists to prevent.
    """
    delivery = _send_once(text, token=token, chat_id=chat_id, html_mode=html_mode,
                          reply_markup=reply_markup, silent=silent, timeout=timeout)
    if (delivery.ok or not html_mode
            or "can't parse entities" not in delivery.detail.lower()):
        return delivery
    plain_delivery = _send_once(html_to_plain(text), token=token, chat_id=chat_id,
                                html_mode=False, reply_markup=reply_markup,
                                silent=silent, timeout=timeout)
    if plain_delivery.ok:
        plain_delivery.detail = f"sent as plain text, because the HTML failed: {delivery.detail}"
    return plain_delivery


def _send_once(text: str, *, token: str, chat_id: str, html_mode: bool,
               reply_markup: dict | None, silent: bool, timeout: float) -> Delivery:
    fields = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": "true",
    }
    if html_mode:
        fields["parse_mode"] = "HTML"
    if reply_markup is not None:
        fields["reply_markup"] = json.dumps(reply_markup)
    if silent:
        fields["disable_notification"] = "true"
    request = urllib.request.Request(
        TELEGRAM_API.format(token=token, method="sendMessage"),
        data=urllib.parse.urlencode(fields).encode())
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            return Delivery(False, _scrub(f"HTTP {exc.code}: {describe_http_error(exc)}", token))
        finally:
            exc.close()
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return Delivery(False, _scrub(f"Telegram is not reachable: {exc}", token))
    if not body.get("ok", False):
        return Delivery(False, _scrub(str(body.get("description") or "Telegram said not ok"),
                                      token))
    return Delivery(True, "sent", (body.get("result") or {}).get("message_id"))


_A_TAG = re.compile(r'<a href="([^"]*)">(.*?)</a>', re.DOTALL)
_ANY_TAG = re.compile(r"<[^>]+>")


def html_to_plain(text: str) -> str:
    """The same message without markup. Links keep their address."""
    text = _A_TAG.sub(lambda m: f"{m.group(2)}: {html.unescape(m.group(1))}", text)
    return html.unescape(_ANY_TAG.sub("", text))


# ----- checks (used by the tests of every sender) ----------------------------

# The subset of tags and attributes that Telegram's HTML mode accepts.
_ALLOWED_TAGS: dict[str, set[str]] = {
    "b": set(), "strong": set(), "i": set(), "em": set(), "u": set(), "ins": set(),
    "s": set(), "strike": set(), "del": set(), "pre": set(), "tg-spoiler": set(),
    "code": {"class"}, "span": {"class"}, "a": {"href"}, "blockquote": {"expandable"},
    "tg-emoji": {"emoji-id"},
}
_TAG = re.compile(r"<(/?)([A-Za-z][\w-]*)((?:\s+[A-Za-z-]+(?:=\"[^\"<>]*\")?)*)\s*>")
_ATTRIBUTE = re.compile(r"\s+([A-Za-z-]+)(?:=\"([^\"]*)\")?")
_ENTITY = re.compile(r"&(?:lt|gt|amp|quot|#\d+|#x[0-9A-Fa-f]+);")


def telegram_html_problems(text: str) -> list[str]:
    """Why Telegram's HTML parser would refuse this text. Empty when it is fine."""
    problems: list[str] = []
    stack: list[str] = []
    position = 0
    for match in _TAG.finditer(text):
        problems += _text_problems(text[position:match.start()])
        position = match.end()
        closing, name, attributes = match.group(1), match.group(2).lower(), match.group(3)
        if name not in _ALLOWED_TAGS:
            problems.append(f"<{name}> is not a Telegram tag")
            continue
        if closing:
            if stack and stack[-1] == name:
                stack.pop()
            else:
                problems.append(f"</{name}> does not close the open tag")
            continue
        found = dict(_ATTRIBUTE.findall(attributes))
        unknown = set(found) - _ALLOWED_TAGS[name]
        if unknown:
            problems.append(f"<{name}> has unsupported attributes {sorted(unknown)}")
        if name == "a" and not is_web_url(html.unescape(found.get("href", ""))):
            problems.append("<a> has no usable href")
        stack.append(name)
    problems += _text_problems(text[position:])
    if stack:
        problems.append(f"tags left open: {stack}")
    if len(text) > 4096:
        problems.append(f"{len(text)} characters, Telegram allows 4096")
    return problems


def _text_problems(segment: str) -> list[str]:
    problems = []
    if "<" in segment or ">" in segment:
        problems.append(f"unescaped < or > in {segment[:40]!r}")
    for match in re.finditer("&", segment):
        if not _ENTITY.match(segment, match.start()):
            problems.append(f"unescaped & in {segment[max(0, match.start() - 10):][:40]!r}")
    return problems


_CONTRACTION = re.compile(
    r"\b(?:\w+n['’]t|\w+['’](?:re|ll|ve|m|d)|(?:let|it|that|what|here|there|who|he|she)['’]s)\b",
    re.IGNORECASE)
_SEMICOLON_JOIN = re.compile(r";\s+\S")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_WORD = re.compile(r"[A-Za-z0-9][\w'’/.#:-]*")
_QUOTE_BLOCK = re.compile(r"<blockquote[^>]*>.*?</blockquote>", re.DOTALL)
_CODE_SPAN = re.compile(r"<code>.*?</code>", re.DOTALL)
_LINK_LINE = re.compile(r"^🔗 ")


def ste_problems(rendered: str, *, max_words: int = 25,
                 max_instruction_words: int = 20) -> list[str]:
    """ASD-STE100 rules that a test can measure, on a rendered message.

    Checked: contractions, semicolon joins and sentence length. Quoted tool
    output and link lines are not checked, because they forward text exactly.
    Code spans count as one word. Render the message with each data value
    set to "X", so that only the fixed text is measured.
    """
    text = _QUOTE_BLOCK.sub(" ", rendered)
    text = _CODE_SPAN.sub(" X ", text)
    problems: list[str] = []
    in_actions = False
    for raw in text.split("\n"):
        plain = html.unescape(_ANY_TAG.sub("", raw)).strip()
        if not plain:
            in_actions = False
            continue
        if plain.startswith("👉"):
            in_actions = True
            continue
        if _LINK_LINE.match(plain):
            continue
        if _CONTRACTION.search(plain):
            problems.append(f"contraction in {plain!r}")
        if _SEMICOLON_JOIN.search(plain):
            problems.append(f"semicolon join in {plain!r}")
        limit = max_instruction_words if in_actions else max_words
        for sentence in _SENTENCE_END.split(plain.lstrip("•").strip()):
            words = _WORD.findall(sentence)
            if len(words) > limit:
                problems.append(f"{len(words)} words (limit {limit}): {sentence!r}")
    return problems


def describe_http_error(exc: urllib.error.HTTPError) -> str:
    """Telegram's own reason, and the usual cause of that status."""
    try:
        detail = str(json.loads(exc.read().decode("utf-8", "replace"))
                     .get("description") or "").strip()
    except (ValueError, OSError):
        detail = ""
    parts = [part for part in (detail, _HTTP_HINTS.get(exc.code, "")) if part]
    return " | ".join(parts) or "Telegram gave no reason"


def _scrub(text: str, token: str) -> str:
    return text.replace(token, "<token>") if token else text


# ----- command line ----------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--title", help="the news, in one short sentence")
    parser.add_argument("--html-file", type=Path,
                        help="send this already rendered ops message (from a script "
                             "that uses this module) in place of the parts below")
    parser.add_argument("--status", choices=sorted(STATUS_EMOJI), default="info")
    parser.add_argument("--context", default="", help="where the message comes from")
    parser.add_argument("--fact", action="append", default=[],
                        help="one fact (repeatable). Empty values are skipped")
    parser.add_argument("--action", action="append", default=[],
                        help="one instruction for the reader (repeatable)")
    parser.add_argument("--action-heading", default="What to do")
    parser.add_argument("--details", default="", help="raw text, shown collapsed")
    parser.add_argument("--details-file", type=Path, help="read the details from a file")
    parser.add_argument("--link", action="append", default=[], metavar="LABEL|URL",
                        help="a named link (repeatable)")
    parser.add_argument("--no-run-link", action="store_true",
                        help="do not add the 'Open the run' link in GitHub Actions")
    parser.add_argument("--silent", action="store_true",
                        help="deliver without a sound on the phone")
    parser.add_argument("--require-credentials", action="store_true",
                        help="exit 1, not 0, when the bot secrets are missing")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the HTML and send nothing")
    return parser


def message_from_args(args: argparse.Namespace) -> OpsMessage:
    links: list[Link] = []
    for raw in args.link:
        label, separator, url = raw.partition("|")
        if not separator or not label.strip():
            raise ValueError(f"--link needs LABEL|URL, got {raw!r}")
        if url.strip():
            links.append(Link(label.strip(), url.strip()))
    current_run = run_url()
    if current_run and not args.no_run_link:
        links.append(Link("Open the run", current_run))
    details = args.details
    if args.details_file:
        try:
            details = args.details_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            details = ""
    return OpsMessage(
        title=args.title, status=args.status, context=args.context,
        facts=[inline(fact) for fact in args.fact if fact.strip()],
        actions=[inline(action) for action in args.action if action.strip()],
        action_heading=args.action_heading,
        details=clean_log(details), links=links)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    html_mode = True
    if args.html_file:
        try:
            text = args.html_file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            parser.error(f"cannot read --html-file: {exc}")
        if not text:
            parser.error("--html-file is empty")
        problems = telegram_html_problems(text)
        if problems:
            # Deliver the words, without the markup that Telegram would refuse.
            print(f"ops_message: the HTML has problems ({problems[0]}). "
                  "It is sent as plain text.", file=sys.stderr)
            text, html_mode = html_to_plain(text)[:4096], False
    elif not args.title:
        parser.error("--title is required, unless --html-file is given")
    else:
        try:
            text = message_from_args(args).render()
        except ValueError as exc:
            parser.error(str(exc))
    if args.dry_run:
        print(text)
        return 0
    token, chat_id = credentials(local_file=True)
    if not (token and chat_id):
        print("ops_message: NAURO_BOT_TOKEN or NAURO_CHAT_ID is not set. "
              "Nothing was sent.", file=sys.stderr)
        return 1 if args.require_credentials else 0
    delivery = send(text, token=token, chat_id=chat_id, silent=args.silent,
                    html_mode=html_mode)
    if not delivery.ok:
        print(f"ops_message: Telegram did not accept the message. {delivery.detail}",
              file=sys.stderr)
        return 1
    print("ops_message: sent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
