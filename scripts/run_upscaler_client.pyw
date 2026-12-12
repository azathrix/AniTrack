"""Native client entry point; does not start the GPU service."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from upscaler.client_gui import main

if __name__ == "__main__":
    main()
