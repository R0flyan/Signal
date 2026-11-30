import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

import httpx


Marketplace = Literal["wb", "ozon"]
MARKETPLACES = ("wb", "ozon")
OZON_URL = "https://api-seller.ozon.ru/v2/review/list"
WB_URL = "https://feedbacks-api.wildberries.ru/api/v1/feedbacks"
WB_PAGE_SIZE = 1000
OZON_PAGE_SIZE = 100
OZON_PAGE_LIMIT = 5


class MarketplaceError(Exception):
    def __init__(self, code: str, message: str, status: int = 502, retry_after: str | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retry_after = retry_after


@dataclass(frozen=True)
class Review:
    external_id: str
    sku: str
    product_name: str
    rating: int
    text: str
    published_at: str


async def request_json(client: httpx.AsyncClient, method: str, url: str, **kwargs) -> dict:
    try:
        response = await client.request(method, url, follow_redirects=False, **kwargs)
    except httpx.TimeoutException:
        raise MarketplaceError("timeout", "Площадка не ответила вовремя. Повторите загрузку позже.", 504) from None
    except httpx.RequestError:
        raise MarketplaceError("unavailable", "Площадка временно недоступна. Повторите загрузку позже.") from None

    status = response.status_code
    if status == 401:
        raise MarketplaceError("credentials_rejected", "Площадка отклонила реквизиты. Проверьте ключ и срок его действия.", 422)
    if status in (402, 403):
        raise MarketplaceError("reviews_forbidden", "Проверьте права ключа на чтение отзывов и условия подписки кабинета.", 422)
    if status == 429:
        retry_after = response.headers.get("Retry-After") or response.headers.get("X-Ratelimit-Retry", "")
        retry_after = retry_after if retry_after.isascii() and retry_after.isdecimal() and len(retry_after) <= 8 else None
        message = "Площадка ограничила частоту запросов. Повторите загрузку позже."
        if retry_after:
            message = f"Площадка ограничила частоту запросов. Повторите загрузку через {retry_after} сек."
        raise MarketplaceError("rate_limited", message, 429, retry_after)
    if not response.is_success:
        raise MarketplaceError("upstream_error", "Площадка вернула ошибку при загрузке отзывов.")
    return response.json()


def review(identifier, sku, product_name, rating, text, published_at) -> Review:
    if not isinstance(identifier, str) or not identifier.strip():
        raise ValueError("Missing review ID")
    if isinstance(sku, bool) or not isinstance(sku, (int, str)) or not str(sku).strip():
        raise ValueError("Missing SKU")
    if type(rating) is not int or not 1 <= rating <= 5:
        raise ValueError("Invalid rating")
    if any(value is not None and not isinstance(value, str) for value in (product_name, text)):
        raise ValueError("Invalid review text or product name")
    date = datetime.fromisoformat(published_at)
    if date.tzinfo is None:
        raise ValueError("Missing review timezone")
    return Review(identifier, str(sku), product_name or "", rating, text or "",
                  date.astimezone(timezone.utc).isoformat(timespec="microseconds"))


async def load_ozon(client: httpx.AsyncClient, api_key: str, client_id: str) -> tuple[list[Review], bool]:
    headers = {"Client-Id": client_id, "Api-Key": api_key}
    reviews = []
    cursor = ""
    seen_cursors = set()
    for _ in range(OZON_PAGE_LIMIT):
        body = {"limit": OZON_PAGE_SIZE, "sort_dir": "DESC"}
        if cursor:
            body["last_id"] = cursor
        page = await request_json(client, "POST", OZON_URL, headers=headers, json=body)
        rows = page.get("reviews")
        has_next = page.get("has_next", False)
        if rows is None and not has_next and ("reviews" in page or "has_next" in page or "last_id" in page):
            rows = []
        if not isinstance(rows, list) or type(has_next) is not bool:
            raise ValueError("Unrecognized Ozon response")
        for row in rows:
            reviews.append(review(row["id"], row["sku"], "", row["rating"], row.get("text"), row["published_at"]))
        if not has_next:
            return reviews, False
        cursor = page["last_id"]
        if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
            raise ValueError("Invalid Ozon cursor")
        seen_cursors.add(cursor)
    return reviews, True


async def load_wb(client: httpx.AsyncClient, api_key: str) -> tuple[list[Review], bool]:
    reviews = []
    partial = False
    for index, (url, filters) in enumerate([
        (WB_URL, {"isAnswered": "false"}),
        (WB_URL, {"isAnswered": "true"}),
        (f"{WB_URL}/archive", {}),
    ]):
        if index:
            await asyncio.sleep(0.35)
        page = await request_json(client, "GET", url, headers={"Authorization": api_key},
                                  params={"take": WB_PAGE_SIZE, "skip": 0, "order": "dateDesc", **filters})
        if page.get("error"):
            raise ValueError("Wildberries rejected the request")
        rows = page["data"]["feedbacks"]
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            raise ValueError("Unrecognized Wildberries response")
        partial |= len(rows) >= WB_PAGE_SIZE
        for row in rows:
            product = row["productDetails"]
            text = "\n".join(part for part in (
                row.get("text"),
                f"Достоинства: {row['pros']}" if row.get("pros") else "",
                f"Недостатки: {row['cons']}" if row.get("cons") else "",
            ) if part)
            reviews.append(review(row["id"], product["nmId"], product.get("productName"),
                                  row["productValuation"], text, row["createdDate"]))
    return reviews, partial


async def load_reviews(client: httpx.AsyncClient, marketplace: Marketplace, api_key: str,
                       client_id: str | None) -> tuple[list[Review], bool]:
    try:
        async with asyncio.timeout(50):
            if marketplace == "ozon":
                return await load_ozon(client, api_key, client_id or "")
            return await load_wb(client, api_key)
    except TimeoutError:
        raise MarketplaceError("timeout", "Истекло время загрузки. Повторите попытку позже.", 504) from None
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        raise MarketplaceError("invalid_response", "Площадка вернула отзывы в неожиданном формате.") from None
