"""
LinkedIn post/content search tool.

Performs LinkedIn's global content search (the "Posts" results tab) using
innerText extraction, so informal "we're hiring" / "Buscamos ..." posts can
be found before a formal job listing is published. Mirrors search_people:
build a /search/results/content/ URL, scroll to load results, and return the
raw innerText for the LLM to parse, plus post-permalink references.
"""

import logging
from typing import Annotated, Any

from fastmcp import Context, FastMCP
from pydantic import Field

from linkedin_mcp_server.config.schema import DEFAULT_TOOL_TIMEOUT_SECONDS
from linkedin_mcp_server.dependencies import get_ready_extractor, tool_errors
from linkedin_mcp_server.error_handler import CodedToolError, ErrorCode
from linkedin_mcp_server.linkedin.contracts import FilterValidationError
from linkedin_mcp_server.linkedin.search_urls import build_content_search_url

logger = logging.getLogger(__name__)


def register_post_tools(
    mcp: FastMCP, *, tool_timeout: float = DEFAULT_TOOL_TIMEOUT_SECONDS
) -> None:
    """Register post/content-search tools with the MCP server."""

    @mcp.tool(
        timeout=tool_timeout,
        title="Search Posts",
        annotations={"readOnlyHint": True, "openWorldHint": True},
        tags={"post", "search"},
    )
    @tool_errors
    async def search_posts(
        keywords: str,
        ctx: Context,
        date_posted: str | None = None,
        max_pages: Annotated[int, Field(ge=1, le=10)] = 3,
        content_type: str | None = None,
    ) -> dict[str, Any]:
        """
        Search LinkedIn posts/content globally by keyword (the "Posts" tab).

        Use this to catch informal hiring posts ("we're hiring", "Buscamos
        ...", "estamos contratando", "join our team") that often appear before
        a formal job listing exists. This is global content search, distinct
        from get_feed (your own home feed) and get_company_posts (one
        company's page).

        Args:
            keywords: Search keywords (e.g., "Buscamos Unity", "AI automation hiring")
            ctx: FastMCP context for progress reporting
            date_posted: Optional recency filter. One of "past-24h",
                "past-week", "past-month"; the "past_24_hours" / "past_week" /
                "past_month" spellings used by search_jobs are accepted too.
                Omit for any time.
            content_type: Optional "Content type" filter. One of
                "documents" (PDFs and slide decks people upload), "images",
                "videos", "live_videos", "job_posts". Omit for all posts.
            max_pages: Scroll depth as result "pages" of ~5 scrolls each
                (1-10, default 3). Content search is an infinite scroll, so
                this caps how far the page is scrolled rather than fetching
                discrete pages.

        Returns:
            Dict with url, sections (search_results -> raw text), and optional
            references (post authors, companies, linked jobs, and kind
            "feed_post" permalinks read from the page's payload responses —
            /feed/update/<urn>/ or /posts/<slug>, both valid permalinks) and
            section_errors. The DOM carries no per-post permalink anchors;
            captured permalinks are not aligned to result order. The LLM
            should parse the raw text to extract each post's author,
            headline/role, company, body, posted date, and reaction/comment
            counts.
        """
        try:
            # Refused before the browser, as in search_people.
            build_content_search_url(
                keywords, date_posted=date_posted, content_type=content_type
            )
        except FilterValidationError as e:
            raise CodedToolError(str(e), ErrorCode.INVALID_ARGUMENT) from e

        extractor = await get_ready_extractor(ctx, tool_name="search_posts")
        logger.info(
            "Searching posts: keywords='%s', date_posted='%s', content_type='%s', "
            "max_pages=%d",
            keywords,
            date_posted,
            content_type,
            max_pages,
        )

        await ctx.report_progress(progress=0, total=100, message="Starting post search")

        try:
            result = await extractor.search_posts(
                keywords,
                date_posted=date_posted,
                content_type=content_type,
                max_pages=max_pages,
            )
        except FilterValidationError as e:
            # Validation messages carry actionable detail; surface them as
            # ToolError so mask_error_details doesn't reduce them to a
            # generic "Error calling tool 'search_posts'".
            raise CodedToolError(str(e), ErrorCode.INVALID_ARGUMENT) from e

        await ctx.report_progress(progress=100, total=100, message="Complete")

        return result

    @mcp.tool(
        timeout=tool_timeout,
        title="Get Person Posts",
        annotations={"readOnlyHint": True, "openWorldHint": True},
        tags={"post", "person"},
    )
    @tool_errors
    async def get_person_posts(
        linkedin_username: str,
        ctx: Context,
        limit: Annotated[int, Field(ge=1, le=20)] = 5,
    ) -> dict[str, Any]:
        """
        Read the most recent posts on a person's "Posts" activity tab.

        Each post comes with its position (``index``), ``author`` as shown,
        ``posted`` (LinkedIn's relative stamp, e.g. "2 sem") and an
        approximate ``age_days``, its visible ``text`` (expanded where LinkedIn
        offers "…more"), and ``own``: whether the block links to the person as
        its author (False for a plain repost, flagged ``repost``), and ``url``:
        the post's own page when its URN is on the page, else None.
        Reposts of other people's or companies' posts appear too.
        Use the opening of ``text`` as ``post_excerpt`` for
        comment_on_person_post.

        Args:
            linkedin_username: LinkedIn username of the person; a full profile URL is accepted too
            ctx: FastMCP context for progress reporting
            limit: How many posts to return (1-20, default 5).

        Returns:
            Dict with url and posts.
        """
        extractor = await get_ready_extractor(ctx, tool_name="get_person_posts")
        logger.info("Reading posts of %s (limit=%d)", linkedin_username, limit)
        return await extractor.get_person_posts(linkedin_username, limit)

    @mcp.tool(
        timeout=tool_timeout,
        title="Comment On Person Post",
        annotations={"destructiveHint": True, "openWorldHint": True},
        tags={"post", "actions"},
    )
    @tool_errors
    async def comment_on_person_post(
        linkedin_username: str,
        post_excerpt: str,
        comment: str,
        confirm_send: bool,
        ctx: Context,
    ) -> dict[str, Any]:
        """
        Publish a comment on one of a person's posts.

        Opens the person's "Posts" activity tab, finds the one post whose
        text contains ``post_excerpt`` (whitespace-insensitive), opens that
        post's own comment editor and, only with confirm_send, types the
        comment and submits it. It fails closed when no post or more than one
        matches, when the editor already holds text, or when the submit button
        is missing or ambiguous; typed text is removed on any failure before
        submission. This is a public write operation when confirm_send is True.

        Args:
            linkedin_username: LinkedIn username of the post's author; a full profile URL is accepted too
            post_excerpt: At least 20 characters from the post's text, as get_person_posts returned it
            comment: Comment text, at most 1250 characters. Line breaks are kept; other control characters are refused.
            confirm_send: Must be True to publish. False finds the post and its editor and types nothing.
            ctx: FastMCP context for progress reporting

        Returns:
            Dict with url, status, message, post_found, sent and retry_safe.
            ``sent`` is true only after the comment shows under the post;
            ``retry_safe`` is false from the moment it was submitted.
        """
        extractor = await get_ready_extractor(ctx, tool_name="comment_on_person_post")
        logger.info(
            "Commenting on a post of %s (confirm_send=%s)",
            linkedin_username,
            confirm_send,
        )
        return await extractor.comment_on_person_post(
            linkedin_username, post_excerpt, comment, confirm_send=confirm_send
        )
