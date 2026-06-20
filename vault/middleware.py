import json
import logging
import redis
from django.conf import settings
from django.http import JsonResponse, HttpResponse
from django.utils.deprecation import MiddlewareMixin

logger = logging.getLogger(__name__)

class IdempotencyMiddleware(MiddlewareMixin):
    def __init__(self, get_response=None):
        super().__init__(get_response)
        redis_url = getattr(settings, 'REDIS_URL', 'redis://localhost:6379/0')
        self.redis_client = redis.Redis.from_url(redis_url, decode_responses=True)
        self.lock_ttl = 60  # seconds for in-progress lock
        self.response_ttl = 86400  # 24 hours to cache responses

    def process_request(self, request):
        if request.method not in ['POST', 'PUT', 'PATCH']:
            return None

        idempotency_key = request.headers.get('Idempotency-Key')
        if not idempotency_key:
            return None

        # Scope key prefix by endpoint to avoid collisions
        redis_key = f"idempotency:vault:{request.path}:{idempotency_key}"

        try:
            # Atomic lock acquisition
            is_new = self.redis_client.set(
                name=redis_key,
                value="IN_PROGRESS",
                ex=self.lock_ttl,
                nx=True
            )

            if not is_new:
                stored_value = self.redis_client.get(redis_key)
                
                if stored_value == "IN_PROGRESS":
                    return JsonResponse(
                        {"error": "A request with this idempotency key is already in progress."},
                        status=409
                    )
                
                try:
                    cached_data = json.loads(stored_value)
                    response = HttpResponse(
                        content=cached_data['content'],
                        content_type=cached_data.get('content_type', 'application/json'),
                        status=cached_data['status']
                    )
                    for k, v in cached_data.get('headers', {}).items():
                        response[k] = v
                    response['X-Cache-Lookup'] = 'HIT - Idempotent Request'
                    return response
                except (json.JSONDecodeError, KeyError, TypeError) as e:
                    logger.error(f"Failed to parse cached response for key {redis_key}: {e}")
                    self.redis_client.delete(redis_key)
                    return None

            request.idempotency_key = redis_key

        except redis.RedisError as e:
            logger.error(f"Redis error in IdempotencyMiddleware (read phase): {e}")
            # Fail-closed for crypto transactions to prevent double spends
            return JsonResponse(
                {"error": "Idempotency service unavailable. Transaction rejected for safety."},
                status=503
            )

        return None

    def process_response(self, request, response):
        redis_key = getattr(request, 'idempotency_key', None)
        if not redis_key:
            return response

        if 200 <= response.status_code < 500 and response.status_code not in [409, 429]:
            try:
                headers = {}
                for header in ['Content-Type', 'Location']:
                    if header in response:
                        headers[header] = response[header]

                payload = {
                    'status': response.status_code,
                    'content': response.content.decode('utf-8'),
                    'content_type': response.headers.get('Content-Type', 'application/json'),
                    'headers': headers
                }

                self.redis_client.set(
                    name=redis_key,
                    value=json.dumps(payload),
                    ex=self.response_ttl
                )
            except (redis.RedisError, UnicodeDecodeError) as e:
                logger.error(f"Failed to cache idempotent response for key {redis_key}: {e}")
                try:
                    self.redis_client.delete(redis_key)
                except redis.RedisError:
                    pass
        else:
            try:
                self.redis_client.delete(redis_key)
            except redis.RedisError as e:
                logger.error(f"Failed to clear idempotency lock for failed request: {e}")

        return response
