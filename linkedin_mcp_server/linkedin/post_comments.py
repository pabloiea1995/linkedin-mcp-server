"""Read a person's own posts and comment on one of them through the rendered page.

The person's "Posts" activity tab (``/in/<id>/recent-activity/shares/``) renders
each post as a block that starts with a visually hidden ``h2`` ("Feed post",
"Publicación en el feed"). The current UI carries no stable class names and,
for most posts, no URN or permalink, so a post is identified by its position
and the opening of its text. Its own "Comment" action opens a TipTap editor
(``role=textbox``) inside the block; typing reveals a submit button next to the
editor whose visible text is "Comment" ("Comentar"). Nothing here uses a
private API: the page is read and driven as a person would.

A comment is only typed with ``confirm_send`` and only into the editor of the
one block whose text contains the requested excerpt. Any doubt fails closed and
removes what was typed.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from urllib.parse import unquote
from typing import Any

import anyio

from linkedin_mcp_server.linkedin.identifiers import (
    normalize_person_identifier,
    person_profile_url,
)
from linkedin_mcp_server.linkedin.navigation import PageNavigator
from linkedin_mcp_server.linkedin.session import PageSession

logger = logging.getLogger(__name__)

MAX_COMMENT_CHARS = 1250
_POST_HEADINGS = ("feed post", "publicación en el feed")
_OPEN_COMMENT_LABELS = ("comment", "comentar")
_SUBMIT_TEXTS = ("comment", "comentar", "post", "publicar")
_EXPAND_TEXTS = ("…more", "… more", "…más", "… más", "...more", "... más")
_CONFIRM_TIMEOUT_SECONDS = 20.0
_EDITOR_TIMEOUT_SECONDS = 8.0

_MARK_POSTS_JS = r"""(headings) => {
    for (const old of document.querySelectorAll('[data-linkedin-mcp-post]')) {
        old.removeAttribute('data-linkedin-mcp-post');
    }
    const isHeading = h => headings.includes((h.textContent || '').trim().toLowerCase());
    const URN = /urn:li:(?:activity|share|ugcPost):\d+/;
    // The post's own URN: on the block or just above it, else on a node or link inside it, else anywhere in its markup.
    const postUrn = box => {
        const read = el => {
            for (const name of ['data-urn', 'data-id', 'data-activity-urn']) {
                const m = (el.getAttribute(name) || '').match(URN);
                if (m) return m[0];
            }
            return null;
        };
        for (let el = box, depth = 0; el && el !== document.body && depth < 3; el = el.parentElement, depth++) {
            const found = read(el);
            if (found) return found;
        }
        for (const el of box.querySelectorAll('[data-urn], [data-id], [data-activity-urn]')) {
            const found = read(el);
            if (found) return found;
        }
        for (const a of box.querySelectorAll('a[href*="urn:li:"], a[href*="/feed/update/"]')) {
            const m = decodeURIComponent(a.getAttribute('href') || '').match(URN);
            if (m) return m[0];
        }
        const m = (box.innerHTML || '').match(URN);
        return m ? m[0] : null;
    };
    const all = [...document.querySelectorAll('main h2')].filter(isHeading);
    const posts = [];
    all.forEach((heading, index) => {
        let box = heading.parentElement;
        while (
            box && box.parentElement && box.parentElement !== document.body &&
            [...box.parentElement.querySelectorAll('h2')].filter(isHeading).length === 1
        ) {
            box = box.parentElement;
        }
        if (!box) return;
        box.setAttribute('data-linkedin-mcp-post', String(index));
        const author = [...box.querySelectorAll('a[href*="/in/"]')]
            .map(a => (a.getAttribute('href') || '').split('?')[0])[0] || null;
        posts.push({index, text: box.innerText || '', author, urn: postUrn(box)});
    });
    return posts;
}"""

_EXPAND_JS = r"""(texts) => {
    let clicked = 0;
    for (const box of document.querySelectorAll('[data-linkedin-mcp-post]')) {
        for (const button of box.querySelectorAll('button')) {
            const label = (button.innerText || '').trim().toLowerCase();
            if (texts.includes(label)) { button.click(); clicked += 1; }
        }
    }
    return clicked;
}"""

_OPEN_EDITOR_JS = r"""(arg) => {
    const box = document.querySelector(`[data-linkedin-mcp-post="${arg.index}"]`);
    if (!box) return 'missing';
    const editors = [...box.querySelectorAll('[role="textbox"][contenteditable="true"]')];
    if (editors.length === 1) return 'open';
    if (editors.length > 1) return 'ambiguous';
    const buttons = [...box.querySelectorAll('button')].filter(b =>
        arg.labels.includes((b.getAttribute('aria-label') || '').trim().toLowerCase()));
    if (buttons.length !== 1) return 'no_button';
    buttons[0].scrollIntoView({block: 'center'});
    buttons[0].click();
    return 'clicked';
}"""

_EDITOR_STATE_JS = r"""(index) => {
    const box = document.querySelector(`[data-linkedin-mcp-post="${index}"]`);
    if (!box) return {status: 'missing'};
    const editors = [...box.querySelectorAll('[role="textbox"][contenteditable="true"]')];
    if (editors.length !== 1) return {status: editors.length ? 'ambiguous' : 'none'};
    return {status: 'ok', text: editors[0].innerText || ''};
}"""

_SUBMIT_JS = r"""(arg) => {
    const box = document.querySelector(`[data-linkedin-mcp-post="${arg.index}"]`);
    if (!box) return 'missing';
    const editors = [...box.querySelectorAll('[role="textbox"][contenteditable="true"]')];
    if (editors.length !== 1) return 'editor';
    let scope = editors[0];
    for (let i = 0; i < 6 && scope.parentElement && box.contains(scope.parentElement); i++) {
        scope = scope.parentElement;
    }
    const buttons = [...scope.querySelectorAll('button')].filter(b =>
        b.offsetParent !== null &&
        !b.getAttribute('aria-label') &&
        arg.texts.includes((b.innerText || '').trim().toLowerCase()));
    if (buttons.length !== 1) return 'button';
    if (buttons[0].disabled || (buttons[0].getAttribute('aria-disabled') || '') === 'true') return 'disabled';
    buttons[0].click();
    return 'clicked';
}"""

_CONFIRMED_JS = r"""(arg) => {
    const normalize = value => (value || '').replace(/\s+/g, ' ').trim();
    const box = document.querySelector(`[data-linkedin-mcp-post="${arg.index}"]`);
    if (!box) return false;
    const editor = box.querySelector('[role="textbox"][contenteditable="true"]');
    if (editor && normalize(editor.innerText)) return false;
    const expected = normalize(arg.expected);
    return [...box.querySelectorAll('span, p, div')].some(node =>
        !(editor && (editor.contains(node) || node.contains(editor))) &&
        node.children.length <= 3 && normalize(node.innerText) === expected);
}"""

_TIME = re.compile(
    r"^(?P<n>\d+|un|una|an?|one)\s*(?P<unit>min\w*|m|h\w*|d\w*|sem\w*|w\w*|mes\w*|mo\w*|añ\w*|a|y\w*)\b",
    re.IGNORECASE,
)
_UNIT_DAYS = (
    ("h", 0.04),
    ("d", 1.0),
    ("sem", 7.0),
    ("w", 7.0),
    ("mes", 30.0),
    ("mo", 30.0),
    ("añ", 365.0),
    ("a", 365.0),
    ("y", 365.0),
)


def _normalize(value: str) -> str:
    value = unicodedata.normalize("NFC", value or "")
    return re.sub(r"\s+", " ", value).strip()


def relative_age_days(label: str) -> float | None:
    """Approximate age in days of a post from LinkedIn's relative stamp ("2 sem", "3 d")."""
    match = _TIME.match(label.strip())
    if not match:
        return None
    raw = match.group("n").lower()
    count = 1 if raw in {"un", "una", "a", "an", "one"} else int(raw)
    unit = match.group("unit").lower()
    if unit == "m" or unit.startswith("min"):
        return 0.0
    for prefix, days in _UNIT_DAYS:
        if unit.startswith(prefix):
            return count * days
    return None


# "Ana ha compartido esto" / "Ana reposted this": a plain repost, with no words of the person's own. A repost
# with a quote has no such header: the person is the author and their text comes first.
_REPOST_HEADER = re.compile(
    r"\b(?:ha|han)\s+(?:compartido|republicado|difundido|vuelto a publicar|reenviado)\s+esto\b"
    r"|\b(?:reposted|shared|reshared)\s+this\b",
    re.IGNORECASE,
)


def parse_post_block(text: str) -> dict[str, Any]:
    """Author, relative date and body of one rendered post block.

    ``repost`` is True for a plain repost: the header names the person but the post (and its text) is someone else's.
    """
    lines = [line.strip() for line in (text or "").splitlines()]
    lines = [line for line in lines if line and line != "​"]
    if lines and lines[0].lower() in _POST_HEADINGS:
        lines = lines[1:]
    repost = bool(lines) and any(_REPOST_HEADER.search(line) for line in lines[:2])
    if repost:
        index = next(i for i, line in enumerate(lines[:2]) if _REPOST_HEADER.search(line))
        lines = lines[index + 1 :]
    author = lines[0] if lines else None
    time_index = next(
        (
            index
            for index, line in enumerate(lines[:8])
            if "•" in line and relative_age_days(line.split("•")[0]) is not None
        ),
        None,
    )
    stamp = lines[time_index].split("•")[0].strip() if time_index is not None else None
    body_lines = lines[time_index + 1 :] if time_index is not None else lines[1:]
    body: list[str] = []
    for line in body_lines:
        lowered = line.lower()
        if lowered in _EXPAND_TEXTS or re.fullmatch(r"[\d.,\s]+", line):
            continue
        if lowered in {
            "seguir",
            "follow",
            "recomendar",
            "like",
            "comentar",
            "comment",
            "compartir",
            "repost",
            "enviar",
            "send",
        }:
            continue
        body.append(line)
    return {
        "author": author,
        "repost": repost,
        "posted": stamp,
        "age_days": relative_age_days(stamp) if stamp else None,
        "text": "\n".join(body).strip(),
    }


def invalid_comment_reason(comment: str) -> str | None:
    if not isinstance(comment, str) or not comment.strip():
        return "The comment is empty."
    if len(comment.strip()) > MAX_COMMENT_CHARS:
        return f"LinkedIn comments are limited to {MAX_COMMENT_CHARS} characters."
    if re.search(r"[\x00-\x09\x0b-\x1f\x7f\u0085  ]", comment):
        return "The comment holds control characters; only line breaks are allowed."
    return None


class PersonPostActions:
    """Read the person's posts tab and comment on one post in it."""

    def __init__(self, session: PageSession, navigator: PageNavigator):
        self._session = session
        self._navigator = navigator
        self._page = session.page

    async def _load_posts(self, username: str) -> tuple[str, list[dict[str, Any]]]:
        url = person_profile_url(username, "/recent-activity/shares/")
        await self._navigator._navigate_to_page(url)
        await self._session.check_rate_limit()
        deadline = time.monotonic() + 12
        posts: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            posts = await self._page.evaluate(_MARK_POSTS_JS, list(_POST_HEADINGS))
            if posts:
                break
            await anyio.sleep(0.5)
        if posts:
            if await self._page.evaluate(_EXPAND_JS, list(_EXPAND_TEXTS)):
                await anyio.sleep(0.6)
                posts = await self._page.evaluate(_MARK_POSTS_JS, list(_POST_HEADINGS))
        return url, posts

    async def get_person_posts(
        self, linkedin_username: str, limit: int = 5
    ) -> dict[str, Any]:
        username = normalize_person_identifier(linkedin_username)
        url, raw = await self._load_posts(username)
        own_path = f"/in/{unquote(username)}/".lower()
        posts = []
        for item in raw[: max(1, min(limit, 20))]:
            parsed = parse_post_block(item.get("text", ""))
            posts.append(
                {
                    "index": item["index"],
                    **parsed,
                    # A plain repost links to the person in its header, but the post is not theirs.
                    "own": not parsed["repost"]
                    and own_path in unquote(item.get("author") or "").lower(),
                    "text": parsed["text"][:3000],
                    "url": (
                        f"https://www.linkedin.com/feed/update/{item['urn']}/"
                        if item.get("urn")
                        else None
                    ),
                }
            )
        return {"url": url, "posts": posts}

    async def comment_on_person_post(
        self,
        linkedin_username: str,
        post_excerpt: str,
        comment: str,
        *,
        confirm_send: bool,
    ) -> dict[str, Any]:
        username = normalize_person_identifier(linkedin_username)
        reason = invalid_comment_reason(comment)
        if reason is not None:
            return _result(
                person_profile_url(username, "/recent-activity/shares/"),
                "invalid_comment",
                reason,
            )
        excerpt = _normalize(post_excerpt)[:160]
        if len(excerpt) < 20:
            return _result(
                person_profile_url(username, "/recent-activity/shares/"),
                "invalid_excerpt",
                "Give at least 20 characters of the post's text to identify it.",
            )
        comment = comment.strip()
        url, raw = await self._load_posts(username)
        matches = [item for item in raw if excerpt in _normalize(item.get("text", ""))]
        if not matches:
            return _result(
                url,
                "post_not_found",
                "No post in the person's posts tab contains that text.",
            )
        if len(matches) > 1:
            return _result(
                url,
                "post_ambiguous",
                "More than one post contains that text; give a longer excerpt.",
            )
        index = matches[0]["index"]

        opened = await self._page.evaluate(
            _OPEN_EDITOR_JS, {"index": index, "labels": list(_OPEN_COMMENT_LABELS)}
        )
        if opened not in {"open", "clicked"}:
            return _result(
                url,
                "comment_unavailable",
                "The post did not expose one comment action.",
            )
        state: dict[str, Any] = {}
        deadline = time.monotonic() + _EDITOR_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            state = await self._page.evaluate(_EDITOR_STATE_JS, index)
            if state.get("status") == "ok":
                break
            await anyio.sleep(0.3)
        if state.get("status") != "ok":
            return _result(
                url,
                "comment_unavailable",
                "The comment editor did not open for that post.",
            )
        if _normalize(state.get("text", "")):
            return _result(
                url,
                "editor_occupied",
                "The comment editor already holds text; it was left untouched.",
            )
        if not confirm_send:
            return _result(
                url,
                "confirmation_required",
                "The post and its comment editor were found. Nothing was typed; set confirm_send=true to comment.",
                post_found=True,
            )

        editor = self._page.locator(
            f'[data-linkedin-mcp-post="{index}"] [role="textbox"][contenteditable="true"]'
        )
        typed = False
        submitted = False
        try:
            await editor.click()
            lines = comment.split("\n")
            for number, line in enumerate(lines):
                if line:
                    await self._page.keyboard.insert_text(line)
                if number < len(lines) - 1:
                    await self._page.keyboard.press("Shift+Enter")
            typed = True
            state = await self._page.evaluate(_EDITOR_STATE_JS, index)
            if _normalize(state.get("text", "")) != _normalize(comment):
                return _result(
                    url,
                    "comment_interact_failed",
                    "The editor did not hold exactly the comment.",
                )
            outcome = "disabled"
            ready = time.monotonic() + 5
            while outcome == "disabled" and time.monotonic() < ready:
                outcome = await self._page.evaluate(
                    _SUBMIT_JS, {"index": index, "texts": list(_SUBMIT_TEXTS)}
                )
                if outcome == "disabled":
                    await anyio.sleep(0.3)
            if outcome != "clicked":
                return _result(
                    url,
                    "send_unavailable",
                    "The comment submit button was missing or ambiguous.",
                )
            submitted = True
            confirm = time.monotonic() + _CONFIRM_TIMEOUT_SECONDS
            while time.monotonic() < confirm:
                if await self._page.evaluate(
                    _CONFIRMED_JS, {"index": index, "expected": comment}
                ):
                    return _result(
                        url,
                        "sent",
                        "Comment published and shown under the post.",
                        sent=True,
                        retry_safe=False,
                        post_found=True,
                    )
                await anyio.sleep(0.5)
            return _result(
                url,
                "send_unconfirmed",
                "The comment was submitted but did not show under the post in time. "
                "Check the post before retrying; retrying may publish it twice.",
                retry_safe=False,
                post_found=True,
            )
        except Exception:
            if submitted:
                logger.debug("Comment failed after submission", exc_info=True)
                return _result(
                    url,
                    "send_unconfirmed",
                    "The comment may have been published when the call failed. Check the post before retrying.",
                    retry_safe=False,
                    post_found=True,
                )
            raise
        finally:
            if typed and not submitted:
                try:
                    await editor.click()
                    await self._page.keyboard.press("ControlOrMeta+A")
                    await self._page.keyboard.press("Backspace")
                except Exception:
                    logger.debug("Could not clear the typed comment", exc_info=True)


def _result(
    url: str,
    status: str,
    message: str,
    *,
    sent: bool = False,
    retry_safe: bool = True,
    post_found: bool = False,
) -> dict[str, Any]:
    return {
        "url": url,
        "status": status,
        "message": message,
        "post_found": post_found,
        "sent": sent,
        "retry_safe": retry_safe,
    }
