"""The service tests run against the original 5-application prototype seed, not the 50-application demo seed."""
import os
from pathlib import Path

os.environ["MOCK_SEED_PATH"] = str(Path(__file__).parent / "fixtures" / "seed_prototype.json")
