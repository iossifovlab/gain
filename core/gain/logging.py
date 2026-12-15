# pylint: disable=unused-import,useless-import-alias,wrong-import-position
# pylint: disable=wildcard-import,unused-wildcard-import,invalid-name
# pylint: disable=ungrouped-imports
"""Drop-in replacement for stdlib logging with GAIn's custom levels.

Import this instead of stdlib logging to guarantee TRACE and USER_INFO
are registered before any logger is created:

    from gain import logging
    logger = logging.getLogger(__name__)
    logger.trace("fine-grained diagnostic")
    logger.user_info("message for the end user")

Everything exported by stdlib ``logging`` is re-exported here at run time,
via a star import that honours stdlib's ``__all__``. Type checkers do not
follow that star import: they read the explicit name list under
``TYPE_CHECKING``. When a Python upgrade adds a name to stdlib ``__all__``,
add it to that list too, or mypy and pyright report it as missing. The
``config`` and ``handlers`` submodules are re-exported too, so
``from gain import logging; logging.config.dictConfig(...)`` keeps working.

The custom TRACE / USER_INFO levels and the ``trace`` / ``user_info`` logger
methods are registered as an import side effect of ``gain.utils.log_levels``;
its docstring says how, and what a later foreign ``Logger.trace`` can and
cannot displace.

The same import installs the url-userinfo log-record seam of
``gain.utils.url_redaction`` (ADR 0023, gain#1363). Both bootstraps also run
from ``gain/__init__``, so importing anything under ``gain`` is enough.

For type checkers, ``getLogger`` is declared to return ``GainLogger``. The
type checker reads the explicit imports and the typed ``getLogger`` under
``TYPE_CHECKING``. At run time the star import binds ``getLogger`` to the
stdlib function, which instantiates that same class. Call sites therefore
need no ``# type: ignore[attr-defined]`` for the custom methods.
"""
from __future__ import annotations

import logging as _logging
from logging import (  # ruff: ignore[unused-import]
    Filterer,
    RootLogger,
    config,
    handlers,
    root,
)
from typing import TYPE_CHECKING, cast

import gain.utils.log_levels  # ruff: ignore[unused-import]
import gain.utils.url_redaction  # ruff: ignore[unused-import]
from gain.utils.log_levels import (  # ruff: ignore[unused-import]
    TRACE,
    USER_INFO,
    GainLogger,
)

if TYPE_CHECKING:
    # The names of the stdlib ``logging.__all__``, but ``getLogger``. The
    # star import below binds the same names at run time.
    from logging import BASIC_FORMAT as BASIC_FORMAT
    from logging import CRITICAL as CRITICAL
    from logging import DEBUG as DEBUG
    from logging import ERROR as ERROR
    from logging import FATAL as FATAL
    from logging import INFO as INFO
    from logging import NOTSET as NOTSET
    from logging import WARN as WARN
    from logging import WARNING as WARNING
    from logging import BufferingFormatter as BufferingFormatter
    from logging import FileHandler as FileHandler
    from logging import Filter as Filter
    from logging import Formatter as Formatter
    from logging import Handler as Handler
    from logging import Logger as Logger
    from logging import LoggerAdapter as LoggerAdapter
    from logging import LogRecord as LogRecord
    from logging import NullHandler as NullHandler
    from logging import StreamHandler as StreamHandler
    from logging import addLevelName as addLevelName
    from logging import basicConfig as basicConfig
    from logging import captureWarnings as captureWarnings
    from logging import critical as critical
    from logging import debug as debug
    from logging import disable as disable
    from logging import error as error
    from logging import exception as exception
    from logging import fatal as fatal
    from logging import getHandlerByName as getHandlerByName
    from logging import getHandlerNames as getHandlerNames
    from logging import getLevelName as getLevelName
    from logging import getLevelNamesMapping as getLevelNamesMapping
    from logging import getLoggerClass as getLoggerClass
    from logging import getLogRecordFactory as getLogRecordFactory
    from logging import info as info
    from logging import lastResort as lastResort
    from logging import log as log
    from logging import makeLogRecord as makeLogRecord
    from logging import raiseExceptions as raiseExceptions
    from logging import setLoggerClass as setLoggerClass
    from logging import setLogRecordFactory as setLogRecordFactory
    from logging import shutdown as shutdown
    from logging import warn as warn
    from logging import warning as warning

    def getLogger(name: str | None = None) -> GainLogger:
        # The cast is safe: ``gain.utils.log_levels`` makes ``GainLogger``
        # the logger class and patches ``trace`` and ``user_info`` onto
        # ``logging.Logger``, so each logger has both methods. A logger made
        # before that patch is a plain ``Logger``, so no ``isinstance``
        # check can prove the type (ADR 0050).
        return cast("GainLogger", _logging.getLogger(name))

if not TYPE_CHECKING:
    # Runtime re-export of the whole stdlib ``logging`` surface, which
    # binds ``getLogger`` to the stdlib function.
    from logging import *  # ruff: ignore[undefined-local-with-import-star]
