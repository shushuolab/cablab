"""Unit tests for the AI call helper with schema validation and retry."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from app.services.ai_call import AIResponseError, call_ai_embedding, call_ai_json
from pydantic import BaseModel


class _DummySchema(BaseModel):
    name: str
    age: int


@pytest.fixture
def mock_client():
    """Return a mock AsyncOpenAI client."""
    return MagicMock()


@pytest.mark.asyncio
async def test_call_ai_json_success(mock_client):
    """Valid JSON response passes schema validation on first attempt."""
    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.content = json.dumps({"name": "Alice", "age": 30})
    mock_client.chat.completions.create = AsyncMock(return_value=mock_response)

    result = await call_ai_json(
        client=mock_client,
        model="gpt-test",
        messages=[{"role": "system", "content": "test"}],
        schema=_DummySchema,
    )

    assert result.name == "Alice"
    assert result.age == 30
    assert mock_client.chat.completions.create.call_count == 1


@pytest.mark.asyncio
async def test_call_ai_json_retry_on_invalid_json(mock_client):
    """Invalid JSON triggers one retry, then succeeds."""
    bad_response = MagicMock()
    bad_response.choices = [MagicMock()]
    bad_response.choices[0].message.content = "not json"

    good_response = MagicMock()
    good_response.choices = [MagicMock()]
    good_response.choices[0].message.content = json.dumps({"name": "Bob", "age": 25})

    mock_client.chat.completions.create = AsyncMock(side_effect=[bad_response, good_response])

    result = await call_ai_json(
        client=mock_client,
        model="gpt-test",
        messages=[{"role": "system", "content": "test"}],
        schema=_DummySchema,
        max_retries=3,
    )

    assert result.name == "Bob"
    assert mock_client.chat.completions.create.call_count == 2


@pytest.mark.asyncio
async def test_call_ai_json_retry_on_schema_failure(mock_client):
    """Schema validation failure triggers retry with corrected response."""
    bad_response = MagicMock()
    bad_response.choices = [MagicMock()]
    bad_response.choices[0].message.content = json.dumps({"name": "Carol"})  # missing 'age'

    good_response = MagicMock()
    good_response.choices = [MagicMock()]
    good_response.choices[0].message.content = json.dumps({"name": "Carol", "age": 28})

    mock_client.chat.completions.create = AsyncMock(side_effect=[bad_response, good_response])

    result = await call_ai_json(
        client=mock_client,
        model="gpt-test",
        messages=[{"role": "system", "content": "test"}],
        schema=_DummySchema,
        max_retries=3,
    )

    assert result.age == 28
    assert mock_client.chat.completions.create.call_count == 2


@pytest.mark.asyncio
async def test_call_ai_json_raises_after_max_retries(mock_client):
    """All retries exhausted raises AIResponseError."""
    bad_response = MagicMock()
    bad_response.choices = [MagicMock()]
    bad_response.choices[0].message.content = json.dumps({"name": "Dave"})  # missing 'age'

    mock_client.chat.completions.create = AsyncMock(return_value=bad_response)

    with pytest.raises(AIResponseError):
        await call_ai_json(
            client=mock_client,
            model="gpt-test",
            messages=[{"role": "system", "content": "test"}],
            schema=_DummySchema,
            max_retries=2,
        )

    assert mock_client.chat.completions.create.call_count == 2


@pytest.mark.asyncio
async def test_call_ai_json_empty_content(mock_client):
    """Empty content from AI triggers retry."""
    bad_response = MagicMock()
    bad_response.choices = [MagicMock()]
    bad_response.choices[0].message.content = None

    good_response = MagicMock()
    good_response.choices = [MagicMock()]
    good_response.choices[0].message.content = json.dumps({"name": "Eve", "age": 22})

    mock_client.chat.completions.create = AsyncMock(side_effect=[bad_response, good_response])

    result = await call_ai_json(
        client=mock_client,
        model="gpt-test",
        messages=[{"role": "system", "content": "test"}],
        schema=_DummySchema,
    )

    assert result.name == "Eve"
    assert mock_client.chat.completions.create.call_count == 2


@pytest.mark.asyncio
async def test_call_ai_embedding_success(mock_client):
    """Embedding call returns vector on success."""
    mock_response = MagicMock()
    mock_response.data = [MagicMock()]
    mock_response.data[0].embedding = [0.1, 0.2, 0.3]
    mock_client.embeddings.create = AsyncMock(return_value=mock_response)

    result = await call_ai_embedding(
        client=mock_client,
        model="text-embedding-test",
        text="hello",
        dimensions=3,
    )

    assert result == [0.1, 0.2, 0.3]
    mock_client.embeddings.create.assert_awaited_once()


@pytest.mark.asyncio
async def test_call_ai_embedding_raises_on_failure(mock_client):
    """Embedding call raises on any failure."""
    mock_client.embeddings.create = AsyncMock(side_effect=ConnectionError("embedding down"))

    with pytest.raises(ConnectionError, match="embedding down"):
        await call_ai_embedding(
            client=mock_client,
            model="text-embedding-test",
            text="hello",
            dimensions=3,
        )
