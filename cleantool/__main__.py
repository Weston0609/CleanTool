from .cli import main
from .logs import setup_logging

setup_logging()
raise SystemExit(main())
