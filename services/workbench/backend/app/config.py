"""Settings for the workbench backend. The engine's settings (loan_agents.common.settings) are the single
source: copilot.db path, data directory, bank API and RAG URLs all come from the same environment."""
from pathlib import Path

from loan_agents.common.settings import PROJECT_ROOT, get_settings

BASE = Path(__file__).resolve().parent.parent          # services/workbench/backend
ROOT = BASE.parent                                     # services/workbench
FRONTEND_DIST = ROOT / "frontend" / "dist"
DB_PATH = get_settings().workbench_db
REPO_ROOT = PROJECT_ROOT
RM_USER_ID = "RM-201"
SESSION_HOURS = 10
