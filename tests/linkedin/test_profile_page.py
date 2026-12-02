"""Tests for the profile-identity reader."""

from __future__ import annotations

from unittest.mock import AsyncMock

from linkedin_mcp_server.linkedin import message_sender as message_sender_module
from linkedin_mcp_server.linkedin.message_sender import MessageSender
from linkedin_mcp_server.linkedin.navigation import PageNavigator
from linkedin_mcp_server.linkedin.profile_page import ProfilePageReader
from linkedin_mcp_server.linkedin.session import PageSession


def _reader(page) -> ProfilePageReader:
    """Wire the reader the way the facade does."""
    session = PageSession(page)
    sender = MessageSender(session, PageNavigator(session))
    return ProfilePageReader(session, sender._read_profile_message_target)


class TestExtractProfileUrn:
    async def test_returns_urn_from_atomic_top_card_snapshot(self, mock_page):
        mock_page.evaluate = AsyncMock(
            return_value={
                "status": "resolved",
                "pageUrl": "https://www.linkedin.com/in/testuser/",
                "displayName": "Test User",
                "composeHrefs": [
                    "/messaging/compose/?recipient=ACoAAB&"
                    "profileUrn=urn%3Ali%3Afsd_profile%3AACoAAB"
                ],
            }
        )

        result = await _reader(mock_page)._extract_profile_urn()

        assert result == "ACoAAB"
        mock_page.evaluate.assert_awaited_once_with(
            message_sender_module._PROFILE_MESSAGE_TARGET_JS
        )

    async def test_returns_none_for_ambiguous_top_card_links(self, mock_page):
        mock_page.evaluate = AsyncMock(
            return_value={
                "status": "resolved",
                "pageUrl": "https://www.linkedin.com/in/testuser/",
                "displayName": "Test User",
                "composeHrefs": [
                    "/messaging/compose/?recipient=ACoAAB",
                    "/messaging/compose/?recipient=OTHER",
                ],
            }
        )

        result = await _reader(mock_page)._extract_profile_urn()

        assert result is None


class TestReadProfileDisplayName:
    """The name read the conversation lookup matches threads against.

    Nothing else in the suite drives this read: every caller stubs it, so
    without these the program could return the wrong line and stay green.
    """

    async def test_the_heading_is_preferred_over_the_body(self, mock_page):
        mock_page.evaluate = AsyncMock(return_value="  Ada   Lovelace ")

        assert await _reader(mock_page)._read_profile_display_name() == (
            "Ada   Lovelace"
        )

    async def test_a_blank_answer_is_reported_as_no_name(self, mock_page):
        mock_page.evaluate = AsyncMock(return_value="   ")

        assert await _reader(mock_page)._read_profile_display_name() is None

    async def test_a_non_string_answer_is_reported_as_no_name(self, mock_page):
        # What a page whose <main> is missing answers through a driver that
        # returns `null` rather than the empty string the program intends.
        mock_page.evaluate = AsyncMock(return_value=None)

        assert await _reader(mock_page)._read_profile_display_name() is None


class TestReadProfilePhotoUrl:
    async def test_returns_https_url_from_page(self, mock_page):
        url = "https://media.licdn.com/dms/image/v2/X/profile-displayphoto-shrink_800_800/0/1"
        mock_page.evaluate = AsyncMock(return_value=url)

        assert await _reader(mock_page)._read_profile_photo_url() == url

    async def test_returns_none_without_photo(self, mock_page):
        mock_page.evaluate = AsyncMock(return_value="")

        assert await _reader(mock_page)._read_profile_photo_url() is None

    async def test_reads_the_url_from_the_page_answer(self, mock_page):
        url = "https://media.licdn.com/dms/image/v2/X/profile-displayphoto-crop_800_800/0/1"
        mock_page.evaluate = AsyncMock(return_value={"url": url, "seen": []})

        assert await _reader(mock_page)._read_profile_photo_url() == url

    async def test_logs_the_images_seen_when_no_photo_is_found(self, mock_page, caplog):
        seen = ["profile-displayphoto-shrink_100_100/0 @24px"]
        mock_page.evaluate = AsyncMock(return_value={"url": "", "seen": seen})

        with caplog.at_level("INFO"):
            assert await _reader(mock_page)._read_profile_photo_url() is None
        assert "shrink_100_100" in caplog.text
