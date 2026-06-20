import pytest
import json
import redis
from django.conf import settings
from django.http import JsonResponse, HttpResponse
from django.test import RequestFactory, override_settings
from vault.middleware import IdempotencyMiddleware

class MockRedis:
    def __init__(self, *args, **kwargs):
        self.store = {}
        self.should_fail = False

    def set(self, name, value, ex=None, px=None, nx=False, xx=False, keepttl=False):
        if self.should_fail:
            raise redis.RedisError("Redis connection down")
        if nx and name in self.store:
            return False
        self.store[name] = str(value)
        return True

    def get(self, name):
        if self.should_fail:
            raise redis.RedisError("Redis connection down")
        return self.store.get(name)

    def delete(self, *names):
        if self.should_fail:
            raise redis.RedisError("Redis connection down")
        count = 0
        for name in names:
            if name in self.store:
                del self.store[name]
                count += 1
        return count


@pytest.fixture
def mock_redis(mocker):
    client = MockRedis()
    mocker.patch('redis.Redis.from_url', return_value=client)
    return client


def test_uuid4_regex_validation():
    # Helper middleware instance
    middleware = IdempotencyMiddleware(lambda r: HttpResponse())
    
    # Valid UUIDv4 (lowercase, uppercase, variants)
    assert middleware.is_valid_uuid4("9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d") is True
    assert middleware.is_valid_uuid4("9B1DEB4D-3B7D-4BAD-9BDD-2B0D7B3DCB6D") is True
    assert middleware.is_valid_uuid4("00000000-0000-4000-8000-000000000000") is True
    assert middleware.is_valid_uuid4("00000000-0000-4000-bfff-000000000000") is True
    
    # Invalid UUIDv4: Version is 1
    assert middleware.is_valid_uuid4("e181463e-feba-11ea-adc1-0242ac120002") is False
    # Invalid UUIDv4: Version is 5
    assert middleware.is_valid_uuid4("00000000-0000-5000-8000-000000000000") is False
    # Invalid UUIDv4: Variant is invalid (must be 8, 9, a, b)
    assert middleware.is_valid_uuid4("00000000-0000-4000-c000-000000000000") is False
    assert middleware.is_valid_uuid4("00000000-0000-4000-7000-000000000000") is False
    # Invalid UUIDv4: Missing hyphens
    assert middleware.is_valid_uuid4("9b1deb4d3b7d4bad9bdd2b0d7b3dcb6d") is False
    # Invalid UUIDv4: Arbitrary string
    assert middleware.is_valid_uuid4("not-a-uuid") is False
    # Invalid UUIDv4: Too long/short
    assert middleware.is_valid_uuid4("9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d-extra") is False


def test_idempotent_flow_success(mock_redis):
    # First request
    middleware = IdempotencyMiddleware(lambda r: HttpResponse("Response Content", content_type="text/plain"))
    
    rf = RequestFactory()
    request = rf.post('/wallets', HTTP_IDEMPOTENCY_KEY='9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d')
    
    response = middleware.process_request(request)
    assert response is None
    assert hasattr(request, 'idempotency_key')
    
    view_response = HttpResponse("Response Content", content_type="text/plain")
    final_response = middleware.process_response(request, view_response)
    
    # Verify cached value in Redis
    cached = mock_redis.get(request.idempotency_key)
    assert cached is not None
    cached_data = json.loads(cached)
    assert cached_data['content'] == "Response Content"
    assert cached_data['status'] == 200
    
    # Second request (returns cached response)
    request2 = rf.post('/wallets', HTTP_IDEMPOTENCY_KEY='9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d')
    response2 = middleware.process_request(request2)
    assert isinstance(response2, HttpResponse)
    assert response2.status_code == 200
    assert response2.content == b"Response Content"
    assert response2.headers['X-Cache-Lookup'] == 'HIT - Idempotent Request'


def test_invalid_uuid4_header_format(mock_redis):
    middleware = IdempotencyMiddleware(lambda r: HttpResponse())
    
    rf = RequestFactory()
    request = rf.post('/wallets', HTTP_IDEMPOTENCY_KEY='invalid-uuid-format')
    
    response = middleware.process_request(request)
    assert isinstance(response, JsonResponse)
    assert response.status_code == 400
    data = json.loads(response.content)
    assert data == {"error": "Invalid Idempotency-Key header format. Must be a valid UUIDv4."}


def test_in_progress_request(mock_redis):
    middleware = IdempotencyMiddleware(lambda r: HttpResponse())
    
    # Simulate a lock in progress
    key = "idempotency:vault:/wallets:9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d"
    mock_redis.set(key, "IN_PROGRESS")
    
    rf = RequestFactory()
    request = rf.post('/wallets', HTTP_IDEMPOTENCY_KEY='9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d')
    
    response = middleware.process_request(request)
    assert isinstance(response, JsonResponse)
    assert response.status_code == 409
    data = json.loads(response.content)
    assert data == {"error": "A request with this idempotency key is already in progress."}


def test_redis_down_fail_closed(mock_redis):
    middleware = IdempotencyMiddleware(lambda r: HttpResponse())
    mock_redis.should_fail = True
    
    rf = RequestFactory()
    request = rf.post('/wallets', HTTP_IDEMPOTENCY_KEY='9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d')
    
    response = middleware.process_request(request)
    assert isinstance(response, JsonResponse)
    assert response.status_code == 503
    data = json.loads(response.content)
    assert data == {"error": "Idempotency service unavailable. Transaction rejected for safety."}


@override_settings(
    IDEMPOTENCY_LOCK_TTL=120,
    IDEMPOTENCY_RESPONSE_TTL=4200,
    IDEMPOTENCY_ERROR_INVALID_FORMAT={"error": "Custom Invalid UUID Format Error"},
    IDEMPOTENCY_STATUS_INVALID_FORMAT=422,
    IDEMPOTENCY_ERROR_IN_PROGRESS={"error": "Custom Request In Progress"},
    IDEMPOTENCY_STATUS_IN_PROGRESS=423,
    IDEMPOTENCY_ERROR_SERVICE_UNAVAILABLE={"error": "Custom Redis Failure"},
    IDEMPOTENCY_STATUS_SERVICE_UNAVAILABLE=504,
)
def test_settings_override(mocker, mock_redis):
    middleware = IdempotencyMiddleware(lambda r: HttpResponse())
    
    # Verify settings are parsed correctly on middleware init
    assert middleware.lock_ttl == 120
    assert middleware.response_ttl == 4200
    assert middleware.err_invalid_format == {"error": "Custom Invalid UUID Format Error"}
    assert middleware.status_invalid_format == 422
    assert middleware.err_in_progress == {"error": "Custom Request In Progress"}
    assert middleware.status_in_progress == 423
    assert middleware.err_service_unavailable == {"error": "Custom Redis Failure"}
    assert middleware.status_service_unavailable == 504

    rf = RequestFactory()

    # Test overridden invalid format response
    req_invalid = rf.post('/wallets', HTTP_IDEMPOTENCY_KEY='invalid-format')
    res_invalid = middleware.process_request(req_invalid)
    assert res_invalid.status_code == 422
    assert json.loads(res_invalid.content) == {"error": "Custom Invalid UUID Format Error"}

    # Test overridden in-progress response
    key = "idempotency:vault:/wallets:9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d"
    mock_redis.set(key, "IN_PROGRESS")
    req_in_progress = rf.post('/wallets', HTTP_IDEMPOTENCY_KEY='9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d')
    res_in_progress = middleware.process_request(req_in_progress)
    assert res_in_progress.status_code == 423
    assert json.loads(res_in_progress.content) == {"error": "Custom Request In Progress"}

    # Test overridden service unavailable response
    mock_redis.should_fail = True
    req_fail = rf.post('/wallets', HTTP_IDEMPOTENCY_KEY='9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d')
    res_fail = middleware.process_request(req_fail)
    assert res_fail.status_code == 504
    assert json.loads(res_fail.content) == {"error": "Custom Redis Failure"}
