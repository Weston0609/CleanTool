from cleantool.cli import main
from cleantool.logs import setup_logging

if __name__ == "__main__":
    setup_logging()
    raise SystemExit(main())
