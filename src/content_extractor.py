import asyncio
from datetime import date, datetime, timezone
from typing import Awaitable, Callable, List, Dict, Any, Optional
import httpx
import logfire
from tenacity import retry, stop_after_attempt, wait_exponential

from .config import settings
from .metrics import NewsMetrics
from .http_utils import create_http_client
from .link_quality import (
    LinkAccessStatus,
    LinkQualityOutcome,
    classify_tavily_result,
)

def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


class ContentExtractionError(Exception):
    pass

class TavilyExtractor:
    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        today: Callable[[], date] = _utc_today,
    ):
        if not settings.tavily_api_key:
            raise ValueError("Tavily API key not configured")

        self.api_key = settings.tavily_api_key
        self.base_url = "https://api.tavily.com/extract"
        self.semaphore = asyncio.Semaphore(settings.extract_max_concurrent)
        self._request_count = 0
        self._request_limit = 100
        self.client = client or create_http_client(
            read_timeout=settings.extract_timeout or 25.0
        )
        self._owns_client = client is None
        self._sleep = sleep
        self._today = today
        self._rate_limited_on: date | None = None
    
    @NewsMetrics.track_content_extraction
    async def extract_articles(
        self,
        articles: List[Dict[str, Any]],
        priority_indices: Optional[List[int]] = None
    ) -> List[Dict[str, Any]]:
        if self._request_count >= self._request_limit:
            logfire.warn("Tavily request limit reached, skipping extraction")
            return self._add_preview_content(articles)
        
        if priority_indices:
            priority_articles = [articles[i] for i in priority_indices if i < len(articles)]
            other_articles = [a for i, a in enumerate(articles) if i not in priority_indices]
            ordered_articles = priority_articles + other_articles
        else:
            ordered_articles = articles
        
        max_to_extract = min(
            settings.news_max_extract,
            self._request_limit - self._request_count,
            len(ordered_articles)
        )
        
        to_extract = ordered_articles[:max_to_extract]
        not_extracted = ordered_articles[max_to_extract:]
        
        extracted = await self._batch_extract(to_extract)
        
        not_extracted = self._add_preview_content(not_extracted)
        
        result = []
        extracted_map = {a['url']: a for a in extracted}
        not_extracted_map = {a['url']: a for a in not_extracted}
        
        for article in articles:
            url = article['url']
            if url in extracted_map:
                result.append(extracted_map[url])
            elif url in not_extracted_map:
                result.append(not_extracted_map[url])
            else:
                result.append(article)
        
        return result
    
    async def extract_single(self, url: str) -> Optional[Dict[str, Any]]:
        outcome = await self.extract_single_with_quality(url)
        if not outcome.extraction_success:
            return None
        return {"content": outcome.content, "extraction_success": True}

    async def extract_single_with_quality(self, url: str) -> LinkQualityOutcome:
        if self._rate_limited_on == self._today():
            return LinkQualityOutcome(LinkAccessStatus.UNKNOWN, False)

        for attempt in range(2):
            try:
                response = await self.client.post(
                    self.base_url,
                    json={
                        "api_key": self.api_key,
                        "urls": [url],
                        "include_images": False,
                        "include_links": False,
                        "include_formatting": False,
                    },
                )
                self._request_count += 1

                if (response.status_code == 429 or response.status_code >= 500) and attempt == 0:
                    await self._sleep(1)
                    continue
                if response.status_code == 429:
                    self._rate_limited_on = self._today()
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict):
                    return LinkQualityOutcome(LinkAccessStatus.UNKNOWN, False)

                results = data.get("results") or []
                if not isinstance(results, list):
                    return LinkQualityOutcome(LinkAccessStatus.UNKNOWN, False)
                content = ""
                if results:
                    first = results[0]
                    if not isinstance(first, dict):
                        return LinkQualityOutcome(LinkAccessStatus.UNKNOWN, False)
                    content = first.get("raw_content", "") or first.get("content", "")
                    if not isinstance(content, str):
                        content = ""

                failed_results = data.get("failed_results") or []
                failure_error = None
                if isinstance(failed_results, list) and failed_results:
                    first_failure = failed_results[0]
                    if isinstance(first_failure, dict):
                        failure_error = str(first_failure.get("error") or "")

                return classify_tavily_result(
                    content=content,
                    failure_error=failure_error,
                )
            except httpx.TransportError:
                if attempt == 0:
                    await self._sleep(1)
                    continue
            except (httpx.HTTPStatusError, ValueError, TypeError):
                pass
            return LinkQualityOutcome(LinkAccessStatus.UNKNOWN, False)

        return LinkQualityOutcome(LinkAccessStatus.UNKNOWN, False)
    
    async def _batch_extract(self, articles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        tasks = []
        for article in articles:
            task = self._extract_with_semaphore(article)
            tasks.append(task)
        
        results = await asyncio.gather(*tasks, return_exceptions=True)
        
        extracted_articles = []
        for article, result in zip(articles, results):
            if isinstance(result, Exception):
                logfire.error("Failed to extract content", extra={"url": article['url'], "error": str(result)})
                article['full_content'] = article.get('content_preview', '')
                article['extraction_error'] = str(result)
            else:
                article['full_content'] = result
                article['extraction_success'] = True
            extracted_articles.append(article)
        
        successful = sum(1 for a in extracted_articles if a.get('extraction_success'))
        self._request_count += successful
        logfire.info("Content extraction completed", extra={"successful": successful, "total": len(articles)})
        
        return extracted_articles
    
    async def _extract_with_semaphore(self, article: Dict[str, Any]) -> str:
        async with self.semaphore:
            await asyncio.sleep(0.5)
            return await self._extract_single(article['url'])
    
    @retry(
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=1, max=5)
    )
    async def _extract_single(self, url: str) -> str:
        try:
            response = await self.client.post(
                self.base_url,
                json={
                    "api_key": self.api_key,
                    "urls": [url],
                    "include_images": False,
                    "include_links": False,
                    "include_formatting": False
                }
            )
            response.raise_for_status()
            
            data = response.json()
            
            if data.get('results') and len(data['results']) > 0:
                result = data['results'][0]
                content = result.get('raw_content', '') or result.get('content', '')
                
                if len(content) < 100:
                    raise ContentExtractionError(f"Extracted content too short: {len(content)} chars for {url}")
                
                logfire.info("Successfully extracted content", extra={
                    "url": url,
                    "content_length": len(content)
                })
                
                return content
            else:
                raise ContentExtractionError(f"No content extracted for {url}")
                
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 429:
                self._request_limit = self._request_count
                raise ContentExtractionError("Rate limit exceeded")
            raise
    
    def _add_preview_content(self, articles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        for article in articles:
            if not article.get('full_content'):
                preview = article.get('content_preview', '')
                desc = article.get('description', '')
                article['full_content'] = f"{desc}\n\n{preview}" if desc else preview
                article['extraction_success'] = False
        return articles
    
    async def close(self):
        if self._owns_client:
            await self.client.aclose()
