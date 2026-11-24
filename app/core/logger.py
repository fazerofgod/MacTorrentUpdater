# app/core/logger.py
import logging
import os

LOG_PATH = "data/logs/app.log"


def setup_logger() -> None:
    os.makedirs("data/logs", exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[
            logging.FileHandler(LOG_PATH, encoding="utf-8"),
            logging.StreamHandler()
        ]
    )
    logging.info("Logger initialized")
