"""voice_kit.enable_logging: the kit's INFO lines reach stderr, exactly once."""

import logging

import pytest
from voice_kit import enable_logging


@pytest.fixture
def kit_logger():
    logger = logging.getLogger("voice_kit")
    saved = (logger.level, list(logger.handlers))
    logger.handlers = [h for h in logger.handlers if h.get_name() != "voice_kit.stderr"]
    yield logger
    logger.setLevel(saved[0])
    logger.handlers = saved[1]


def test_info_from_a_kit_module_reaches_stderr(kit_logger, capsys):
    enable_logging()
    logging.getLogger("voice_kit.kvs").info(
        "Fetched 1 KVS ICE server(s) for channel p-7"
    )

    assert "Fetched 1 KVS ICE server(s) for channel p-7" in capsys.readouterr().err


def test_it_is_idempotent(kit_logger, capsys):
    enable_logging()
    enable_logging()
    logging.getLogger("voice_kit.kvs").info("once")

    assert capsys.readouterr().err.count("once") == 1


def test_records_still_propagate_to_caplog(kit_logger, caplog):
    enable_logging()
    with caplog.at_level("INFO"):
        logging.getLogger("voice_kit.kvs").info("seen by the root")

    assert "seen by the root" in caplog.text


def test_both_entrypoints_enable_it():
    import bridge.app  # noqa: F401

    import api.main  # noqa: F401

    names = [h.get_name() for h in logging.getLogger("voice_kit").handlers]
    assert "voice_kit.stderr" in names
