"""Identity a loaded person page states about itself."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

from linkedin_mcp_server.linkedin.session import PageSession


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
        ``profile-displayphoto`` asset of at least 200 px in ``main``. A member
        without a photo shows a placeholder that is not such an asset, so the
        result is None.
        """
        url = await self._session.run_on_linkedin(
            """() => {
                const main = document.querySelector('main');
                if (!main) return '';
                const size = src => {
                    const match = src.match(/profile-displayphoto-(?:shrink|scale)_(\\d+)_/);
                    return match ? Number(match[1]) : 0;
                };
                const photos = [...main.querySelectorAll('img')]
                    .map(img => img.currentSrc || img.src || '')
                    .filter(src => src.startsWith('https://') && size(src) >= 200)
                    .sort((a, b) => size(b) - size(a));
                return photos.length ? photos[0] : '';
            }"""
        )
        if not isinstance(url, str) or not url.startswith("https://"):
            return None
        return url
