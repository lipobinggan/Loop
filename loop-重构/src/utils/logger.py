# src/utils/logger.py

import logging
import sys

from loguru import logger


def setup_logger(log_file_path: str) -> None:
    """
    Configures the Loguru logger for the application.
    - Removes default handlers.
    - Adds a handler for console output with colorization.
    - Adds a handler for file output in JSON format.
    """
    logger.remove()  # Remove the default handler to prevent duplicate logs

    # Console logger for interactive development
    logger.add(
        sys.stderr,
        level="INFO",
        format="<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
        "<level>{level: <8}</level> | "
        "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
        "<level>{message}</level>",
        colorize=True,
    )

    # File logger for production/auditing (structured JSON)
    logger.add(
        log_file_path,
        level="DEBUG",  # Capture all levels of detail in the file
        format="{message}",  # The record will be serialized to JSON
        serialize=True,  # Key feature for structured logging
        rotation="100 MB",  # Rotate the log file when it reaches 10 MB
        retention="10 days",  # Keep logs for 10 days
        enqueue=True,  # Make logging non-blocking (important for performance)
        backtrace=True,  # Show full stack trace on exceptions
        diagnose=True,  # Add exception variable values for easier debugging
    )

    logging.info(f"Logger configured. Console level: INFO, File level: DEBUG. Log file at: {log_file_path}")

    # Intercept standard logging calls from other libraries (like kbio)
    class InterceptHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            try:
                level = logger.level(record.levelname).name
            except ValueError:
                level = record.levelno

            frame, depth = logging.currentframe(), 2
            while frame and frame.f_code.co_filename == logging.__file__:
                frame = frame.f_back # type: ignore
                depth += 1

            logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())

    logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)
