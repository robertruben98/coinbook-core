import pytest
import os
from django.test import Client
from django.db import OperationalError
from unittest.mock import patch
from config.settings import check_environment

@pytest.mark.django_db
def test_health_check_endpoint():
    client = Client()
    response = client.get('/api/health')
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}

@pytest.mark.django_db
def test_health_check_endpoint_unhealthy():
    client = Client()
    # Mock connection.ensure_connection to raise an exception
    with patch('django.db.connection.ensure_connection') as mock_ensure:
        mock_ensure.side_effect = OperationalError("Database not reachable")
        response = client.get('/api/health')
        assert response.status_code == 500
        assert response.json()['status'] == "unhealthy"
        assert "Database not reachable" in response.json()['error']

def test_check_environment_valid():
    env = {
        'DATABASE_URL': 'postgres://user:pass@host:5432/db',
        'REDIS_URL': 'redis://localhost:6379/0',
        'SECRET_KEY': 'dev-key-is-fine-in-dev',
        'DEBUG': 'True'
    }
    # Should not raise any exception
    check_environment(env)

def test_check_environment_missing_vars():
    env = {
        'DATABASE_URL': 'postgres://user:pass@host:5432/db',
        'REDIS_URL': 'redis://localhost:6379/0',
        # 'SECRET_KEY' is missing
        'DEBUG': 'True'
    }
    with pytest.raises(ValueError) as exc_info:
        check_environment(env)
    assert "Missing required environment variables" in str(exc_info.value)
    assert "SECRET_KEY" in str(exc_info.value)

def test_check_environment_invalid_debug():
    env = {
        'DATABASE_URL': 'postgres://user:pass@host:5432/db',
        'REDIS_URL': 'redis://localhost:6379/0',
        'SECRET_KEY': 'some-secret-key',
        'DEBUG': 'invalid_value'
    }
    with pytest.raises(ValueError) as exc_info:
        check_environment(env)
    assert "DEBUG environment variable must be 'True', 'False', '1', or '0'" in str(exc_info.value)

def test_check_environment_insecure_secret_key_in_production():
    env = {
        'DATABASE_URL': 'postgres://user:pass@host:5432/db',
        'REDIS_URL': 'redis://localhost:6379/0',
        'SECRET_KEY': 'django-insecure-fallback-dev-key',
        'DEBUG': 'False'
    }
    with pytest.raises(ValueError) as exc_info:
        check_environment(env)
    assert "A secure SECRET_KEY must be provided in production" in str(exc_info.value)

def test_check_environment_secure_secret_key_in_production():
    env = {
        'DATABASE_URL': 'postgres://user:pass@host:5432/db',
        'REDIS_URL': 'redis://localhost:6379/0',
        'SECRET_KEY': 'highly-secure-production-only-secret-key',
        'DEBUG': 'False',
        'ALLOWED_HOSTS': 'myapp.example.com',
    }
    # Should succeed
    check_environment(env)

def test_check_environment_wildcard_allowed_hosts_in_production():
    env = {
        'DATABASE_URL': 'postgres://user:pass@host:5432/db',
        'REDIS_URL': 'redis://localhost:6379/0',
        'SECRET_KEY': 'highly-secure-production-only-secret-key',
        'DEBUG': 'False',
        'ALLOWED_HOSTS': '*',
    }
    with pytest.raises(ValueError) as exc_info:
        check_environment(env)
    assert "ALLOWED_HOSTS must be explicitly set" in str(exc_info.value)

def test_check_environment_empty_allowed_hosts_in_production():
    env = {
        'DATABASE_URL': 'postgres://user:pass@host:5432/db',
        'REDIS_URL': 'redis://localhost:6379/0',
        'SECRET_KEY': 'highly-secure-production-only-secret-key',
        'DEBUG': 'False',
        'ALLOWED_HOSTS': '',
    }
    with pytest.raises(ValueError) as exc_info:
        check_environment(env)
    assert "ALLOWED_HOSTS must be explicitly set" in str(exc_info.value)

