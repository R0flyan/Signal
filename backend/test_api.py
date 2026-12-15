import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import httpx
from fastapi.testclient import TestClient

from .app import create_app


API = "/api/v1"
WRITE = {"X-Signal-Request": "1"}
OZON_KEY = "fake-ozon-test-key"
WB_KEY = "fake-wb-test-key"


class ApiTest(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.data_dir = Path(directory)
        self.transport = httpx.MockTransport(self.marketplace_request)
        self.client = self.enterContext(self.open_app())
        self.requests = []
        self.ozon_first = self.ozon_row("same-id", "ЧАШКА крепкая", 5)
        self.ozon_last = self.ozon_row("older", "Упаковка мятая", 2, "2026-10-25T06:00:00Z")
        self.ozon_error = None
        self.wb_error = None

    def open_app(self):
        return TestClient(create_app(self.data_dir, transport=self.transport, model_dir=self.data_dir / "no-model"),
                          base_url="http://127.0.0.1:8000")

    @staticmethod
    def ozon_row(identifier, text, rating, date="2026-10-26T06:00:00Z"):
        return {"id": identifier, "sku": "100000000000000001", "text": text, "rating": rating, "published_at": date}

    def marketplace_request(self, request):
        self.requests.append(request)
        if request.url.host == "api-seller.ozon.ru":
            self.assertEqual((request.method, request.url.path), ("POST", "/v2/review/list"))
            self.assertEqual(request.headers["Api-Key"], OZON_KEY)
            self.assertEqual(request.headers["Client-Id"], "48152")
            body = json.loads(request.content)
            self.assertEqual(body["sort_dir"], "DESC")
            if body.get("last_id") == "next-page":
                if self.ozon_error:
                    return self.ozon_error
                return httpx.Response(200, json={"reviews": [self.ozon_last], "has_next": False})
            self.assertNotIn("last_id", body)
            return httpx.Response(200, json={"reviews": [self.ozon_first], "has_next": True, "last_id": "next-page"})

        self.assertEqual(request.url.host, "feedbacks-api.wildberries.ru")
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.headers["Authorization"], WB_KEY)
        self.assertEqual(request.url.params["order"], "dateDesc")
        if self.wb_error:
            return self.wb_error
        if request.url.path == "/api/v1/feedbacks/archive":
            self.assertNotIn("isAnswered", request.url.params)
            identifier = "archived"
        else:
            self.assertEqual(request.url.path, "/api/v1/feedbacks")
            identifier = "same-id" if request.url.params["isAnswered"] == "false" else "archived"
        row = {"id": identifier, "text": "Удобно", "pros": "Крепкая", "cons": "Нет", "productValuation": 4,
               "createdDate": "2026-10-26T10:00:00.123456789+03:00",
               "productDetails": {"nmId": 507, "productName": "Чашка походная"}}
        return httpx.Response(200, json={"data": {"feedbacks": [row]}, "error": False})

    def connect_ozon(self):
        return self.client.put(f"{API}/connections/ozon", headers=WRITE,
                               json={"api_key": OZON_KEY, "client_id": "48152"})

    def test_import_both_marketplaces_and_filter_reviews(self):
        ozon = self.connect_ozon()
        self.assertEqual(ozon.status_code, 200, ozon.text)
        self.assertNotIn(OZON_KEY, ozon.text)
        wb = self.client.put(f"{API}/connections/wb", headers=WRITE, json={"api_key": WB_KEY})
        self.assertEqual(wb.status_code, 200, wb.text)
        self.assertEqual([row["review_count"] for row in wb.json()["items"]], [2, 2])
        self.assertEqual(len(self.requests), 5)
        self.assertEqual([r.url.params.get("isAnswered") for r in self.requests[2:]], ["false", "true", None])

        all_reviews = self.client.get(f"{API}/reviews").json()
        self.assertEqual(all_reviews["total"], 4)
        wb_review = all_reviews["items"][0]
        self.assertEqual(wb_review["published_at"], "2026-10-26T07:00:00.123456+00:00")
        self.assertEqual(wb_review["text"], "Удобно\nДостоинства: Крепкая\nНедостатки: Нет")
        filtered = self.client.get(f"{API}/reviews", params={"q": "чашка", "rating": 5, "marketplace": "ozon"}).json()
        self.assertEqual(filtered["total"], 1)
        self.assertEqual(filtered["items"][0]["sku"], "100000000000000001")
        page = self.client.get(f"{API}/reviews?limit=1&offset=1").json()
        self.assertEqual(page, {"items": all_reviews["items"][1:2], "total": 4})

    def test_restart_update_and_disconnect(self):
        self.assertEqual(self.connect_ozon().status_code, 200)
        self.assertEqual(self.connect_ozon().status_code, 409)
        self.assertNotIn(OZON_KEY.encode(), (self.data_dir / "signal.sqlite3").read_bytes())
        self.ozon_first["text"] = "Исправленный отзыв"
        with self.open_app() as client:
            self.assertEqual(client.post(f"{API}/connections/ozon/sync", headers=WRITE).status_code, 200)
            reviews = client.get(f"{API}/reviews").json()
            self.assertEqual(reviews["total"], 2)
            self.assertEqual(reviews["items"][0]["text"], "Исправленный отзыв")
            self.assertEqual(client.delete(f"{API}/connections/ozon", headers=WRITE).status_code, 204)
            self.assertEqual(client.get(f"{API}/reviews").json()["total"], 0)
            self.assertEqual(client.post(f"{API}/connections/ozon/sync", headers=WRITE).status_code, 404)

    def test_failed_import_is_atomic_and_has_safe_errors(self):
        self.ozon_error = httpx.Response(403, json={"message": OZON_KEY})
        response = self.connect_ozon()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["code"], "reviews_forbidden")
        self.assertNotIn(OZON_KEY, response.text)
        self.assertEqual(self.client.get(f"{API}/reviews").json()["total"], 0)
        self.ozon_error = None
        self.assertEqual(self.connect_ozon().status_code, 200)

        self.ozon_first["text"] = "Ещё не сохранено"
        self.ozon_error = httpx.Response(429, headers={"Retry-After": "15"}, text=OZON_KEY)
        response = self.client.post(f"{API}/connections/ozon/sync", headers=WRITE)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "15")
        self.assertNotIn(OZON_KEY, response.text)
        self.assertEqual(self.client.get(f"{API}/reviews").json()["items"][0]["text"], "ЧАШКА крепкая")
        status = self.client.get(f"{API}/connections").json()["items"][1]
        self.assertEqual(status["review_count"], 2)
        self.assertIn("15", status["sync_error"])

    def test_request_validation_and_browser_boundary(self):
        url = f"{API}/connections/wb"
        self.assertEqual(self.client.put(url, json={"api_key": WB_KEY}).status_code, 403)
        self.assertEqual(self.client.put(url, headers={**WRITE, "Origin": "http://elsewhere.test"},
                                         json={"api_key": WB_KEY}).status_code, 403)
        response = self.client.put(url, headers=WRITE, json={"api_key": WB_KEY + "\ninvalid"})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn(WB_KEY, response.text)
        self.assertFalse(self.requests)
        self.assertEqual(self.client.get(f"{API}/reviews?limit=101").status_code, 422)
        self.assertEqual(self.client.get(f"{API}/reviews").headers["cache-control"], "no-store")
        self.assertEqual(self.client.get(f"{API}/reviews", headers={"Host": "elsewhere.test"}).status_code, 400)
