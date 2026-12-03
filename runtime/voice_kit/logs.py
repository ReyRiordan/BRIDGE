"""
Make the kit's own INFO logs visible in a deployed process.

Nothing else configures stdlib logging in either host: uvicorn sets up only its
own loggers, so the root logger stays at WARNING and every ``voice_kit`` INFO
line (the KVS channel each ICE fetch used, the TURN URI the runtime picked, the
candidate histogram) is dropped. :func:`enable_logging` gives the ``voice_kit``
logger one stderr handler at INFO. Records still propagate, so a host that does
configure the root logger (or pytest's ``caplog``) sees them too; with no root
handler there is no duplicate line.
"""

import logging
import sys

_HANDLER_NAME = "voice_kit.stderr"
_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s - %(message)s"


def enable_logging(level: int = logging.INFO) -> None:
    """Attach the kit's stderr handler to the ``voice_kit`` logger. Idempotent."""
    logger = logging.getLogger("voice_kit")
    logger.setLevel(level)
    if any(h.get_name() == _HANDLER_NAME for h in logger.handlers):
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.set_name(_HANDLER_NAME)
    handler.setFormatter(logging.Formatter(_FORMAT))
    logger.addHandler(handler)
