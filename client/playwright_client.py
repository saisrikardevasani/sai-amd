"""
Playwright browser client — standalone smoke test for the BROWSER track.
Run directly to verify Playwright is installed and working.
"""
import asyncio
import logging

logger = logging.getLogger("sai.playwright_client")


async def test_browser() -> None:
    """Smoke test: open Google and log the accessibility tree."""
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        logger.error("Playwright not installed. Run: pip install playwright && playwright install chromium")
        return

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        page = await browser.new_page()
        await page.goto("https://google.com")
        title = await page.title()
        logger.info("Page title: %s", title)
        snapshot = await page.accessibility.snapshot()
        logger.info("Accessibility tree (first 500 chars):\n%s", str(snapshot)[:500])
        await browser.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(test_browser())
