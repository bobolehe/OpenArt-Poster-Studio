from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from open_source_engine.storage import configure_environment

configure_environment(PROJECT_ROOT)

from open_source_engine.runner import main
import provider


if __name__ == "__main__":
    main(provider)
