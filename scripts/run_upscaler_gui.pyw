"""Double-clickable desktop entry point and PyInstaller build target."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from upscaler.desktop import main

if __name__ == "__main__":
    main()
