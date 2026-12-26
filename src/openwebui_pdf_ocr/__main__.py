"""Console entry point for the OCR service."""

from .config import Settings
from .server import serve


def main() -> None:
    serve(Settings.from_env())


if __name__ == "__main__":
    main()
