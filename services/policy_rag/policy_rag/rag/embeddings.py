from __future__ import annotations

import os

from chromadb.utils.embedding_functions import OpenAIEmbeddingFunction

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSIONS = 1536


def azure_configured() -> bool:
    return all(os.getenv(k) for k in ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_EMBEDDING_DEPLOYMENT"))


def default_embedding_function(api_key: str | None) -> OpenAIEmbeddingFunction:
    """OpenAI text-embedding-3-small (R3's original), or the same model as an Azure OpenAI deployment
    (combined build: the team's LLM provider is Azure). Both give the same 1536-dimension vectors."""
    if not api_key and azure_configured():
        return OpenAIEmbeddingFunction(
            api_key=os.environ["AZURE_OPENAI_API_KEY"], model_name=EMBEDDING_MODEL,
            api_base=os.environ["AZURE_OPENAI_ENDPOINT"], api_type="azure",
            api_version=os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21"),
            deployment_id=os.environ["AZURE_OPENAI_EMBEDDING_DEPLOYMENT"], dimensions=EMBEDDING_DIMENSIONS,
        )
    if not api_key:
        raise ValueError(
            "OPENAI_API_KEY is required for text-embedding-3-small indexing and retrieval."
        )
    return OpenAIEmbeddingFunction(
        api_key=api_key,
        model_name=EMBEDDING_MODEL,
        dimensions=EMBEDDING_DIMENSIONS,
    )
