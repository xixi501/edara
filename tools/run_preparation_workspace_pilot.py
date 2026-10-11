"""Repository entrypoint for the explicitly configured preparation pilot."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evaluation.preparation_workspace_pilot import main

if __name__ == '__main__':
    main()
