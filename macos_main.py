"""Point d'entrée de l'app autonome (PyInstaller) : équivaut à `python -m app.main`."""

from app.main import main

raise SystemExit(main())
