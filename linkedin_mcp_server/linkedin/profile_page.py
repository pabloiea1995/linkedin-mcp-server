"""Identity a loaded person page states about itself."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

from linkedin_mcp_server.linkedin.session import PageSession

logger = logging.getLogger(__name__)


class MessageTarget(Protocol):
    """The recipient identity a top-card compose action carries."""

    @property
    def profile_urn(self) -> str: ...


class MessageTargetResolution(Protocol):
    """One attempt at reading that identity off the current page."""

    @property
    def target(self) -> MessageTarget | None: ...


# The URN is read out of the same atomic top-card snapshot the messaging
# workflow resolves its recipient from, and that read still belongs to the
# facade until the message sender owns it. Taking it as a callable keeps the
# borrow explicit and one-directional: this module never learns what the
# facade is, and the day the sender owns the read, only the wiring moves.
ReadMessageTarget = Callable[[], Awaitable[MessageTargetResolution]]


class ProfilePageReader:
    """Read the profile URN and display name off the bound person page."""

    def __init__(
        self,
        session: PageSession,
        read_message_target: ReadMessageTarget,
    ):
        self._session = session
        self._read_message_target = read_message_target

    async def _extract_profile_urn(self) -> str | None:
        """Extract a profile URN only from one unambiguous top-card snapshot."""
        resolution = await self._read_message_target()
        return resolution.target.profile_urn if resolution.target else None

    async def _read_profile_display_name(self) -> str | None:
        """Read the visible profile name from the current person page."""
        display_name = await self._session.run_on_linkedin(
            """() => {
                const heading = document.querySelector('main h1');
                const normalize = value => (value || '').replace(/\\s+/g, ' ').trim();
                if (heading) {
                    const headingText = normalize(
                        heading.innerText || heading.textContent || ''
                    );
                    if (headingText) return headingText;
                }

                const main = document.querySelector('main');
                if (!main) return '';
                const lines = (main.innerText || '')
                    .split('\\n')
                    .map(normalize)
                    .filter(Boolean);
                return lines[0] || '';
            }"""
        )
        if not isinstance(display_name, str):
            return None
        display_name = display_name.strip()
        return display_name or None

    async def _read_profile_photo_url(self) -> str | None:
        """Read the top-card profile photo URL of the bound person page.

        LinkedIn renders the owner's photo inside ``main`` at 200 px or more
        (usually ``shrink_800_800``); the viewer's own avatar lives outside
        ``main`` and the photos of mutual connections and suggested profiles
        are 100 px thumbnails. The page carries no alt text or heading to tie
        a photo to its owner, so size is the discriminator: the largest
        profile photo asset of at least 200 px in ``main``. The asset name
        varies (``profile-displayphoto-shrink_…``, ``-scale_…``, ``-crop_…``
        and ``profile-framedphoto-…`` for photos with a frame), so any
        ``profile-*photo-<op>_<size>_`` counts. When no asset name carries a
        size, the photo drawn at 100 px or more on screen is the owner's: the
        thumbnails are drawn at 32 px or less. A member without a photo shows
        a placeholder that is neither, so the result is None; the asset names
        seen are then logged, to diagnose a format the page has changed to.
        """
        found = await self._session.run_on_linkedin(
            """() => {
                const main = document.querySelector('main');
                if (!main) return {url: '', seen: []};
                const size = src => {
                    const match = src.match(/profile-[a-z]*photo-[a-z]+_(\\d+)_/);
                    return match ? Number(match[1]) : 0;
                };
                const images = [...main.querySelectorAll('img')]
                    .map(img => ({
                        src: img.currentSrc || img.src || '',
                        width: img.getBoundingClientRect().width || 0,
                    }))
                    .filter(image => image.src.startsWith('https://'));
                const sized = images
                    .filter(image => size(image.src) >= 200)
                    .sort((a, b) => size(b.src) - size(a.src));
                if (sized.length) return {url: sized[0].src, seen: []};
                const drawn = images
                    .filter(image => /profile-[a-z]*photo/.test(image.src) && image.width >= 100)
                    .sort((a, b) => b.width - a.width);
                if (drawn.length) return {url: drawn[0].src, seen: []};
                const seen = images.map(image => {
                    const name = image.src.split('?')[0].split('/').slice(-3, -1).join('/');
                    return name + ' @' + Math.round(image.width) + 'px';
                });
                return {url: '', seen: seen.slice(0, 12)};
            }"""
        )
        if isinstance(found, dict):
            url = found.get("url")
            if not url and found.get("seen"):
                logger.info("Profile photo not found; images in main: %s", found["seen"])
        else:
            url = found
        if not isinstance(url, str) or not url.startswith("https://"):
            return None
        return url
