"""Launch the virtual viewer with its own packaged Python dependencies."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Python'))

from app import main

if __name__ == '__main__':
    main()
