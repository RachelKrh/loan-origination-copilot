from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]
CONFIG_DIR = PROJECT_ROOT / "config"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", extra="ignore")

    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = ""
    azure_openai_api_version: str = "2024-10-21"
    azure_openai_chat_deployment: str = ""
    azure_openai_vision_deployment: str = ""
    azure_openai_embedding_deployment: str = ""   # text-embedding model used by the policy RAG

    # Policy RAG: R3's service over the 412-page credit policy manual (services/policy_rag).
    rag_base_url: str = "http://127.0.0.1:8200"
    rag_api_key: str = ""
    rag_top_k: int = 4

    # Force the offline (template) LLM even when Azure keys are present. Useful for tests.
    llm_offline: bool = False

    # Bank systems: services/mock_services (one app: /los, /bureau, /core-banking, /scorecard, /admin)
    mock_api_key: str = "dev-key"
    los_base_url: str = "http://127.0.0.1:8000"
    bureau_base_url: str = "http://127.0.0.1:8000"
    core_banking_base_url: str = "http://127.0.0.1:8000"
    scorecard_base_url: str = "http://127.0.0.1:8000"

    scorecard_connect_timeout_s: float = 3.0
    scorecard_read_timeout_s: float = 5.0
    scorecard_deadline_s: float = 20.0
    scorecard_max_attempts: int = 3

    # Loop guardrails (enforced in code per request / application)
    max_steps: int = 40
    max_tool_calls: int = 30
    max_llm_tokens: int = 60000
    request_timeout_s: float = 300.0

    data_dir: Path = PROJECT_ROOT / "var"
    checkpoint_db: Path = PROJECT_ROOT / "var" / "checkpoints.sqlite"
    applications_dir: Path = PROJECT_ROOT / "data" / "applications"     # the 50 supplied dossiers
    demo_uploads_dir: Path = PROJECT_ROOT / "data" / "demo_uploads"     # prepared "applicant re-uploads"
    workbench_db: Path = PROJECT_ROOT / "var" / "copilot.db"           # read by the underwriter workbench
    session_secret: str = "change-me-demo-only"                         # signs workbench login tokens
    # Pin "today" for reproducible demos/tests (document recency, vintage). Empty => real date.
    as_of_date: date | None = None

    def today(self) -> date:
        return self.as_of_date or date.today()

    @property
    def llm_online(self) -> bool:
        return bool(not self.llm_offline and self.azure_openai_endpoint
                    and self.azure_openai_api_key and self.azure_openai_chat_deployment)


@lru_cache
def get_settings() -> Settings:
    return Settings()
