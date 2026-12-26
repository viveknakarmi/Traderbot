import logging
import re
import sys
import structlog

_SENSITIVE_PATTERNS = [
    re.compile(r"(private_key|api_key|secret_key|password|authorization)[\"']?\s*[:=]\s*[\"']?([^\s,\"'}]+)", re.IGNORECASE),
    re.compile(r"0x[a-fA-F0-9]{64}"),
]


def _redact_value(value):
    if isinstance(value, str):
        redacted = value
        for pat in _SENSITIVE_PATTERNS:
            redacted = pat.sub("[REDACTED]", redacted)
        return redacted
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if any(s in str(k).lower() for s in ("private_key", "secret", "password", "api_key", "token")):
                out[k] = "[REDACTED]"
            else:
                out[k] = _redact_value(v)
        return out
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    return value


def redact_secrets_processor(logger, method_name, event_dict):
    return _redact_value(event_dict)


def configure_logging(log_level: str = "INFO") -> None:
    level = getattr(logging, log_level.upper(), logging.INFO)
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=level,
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            redact_secrets_processor,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )


def get_logger(name: str):
    return structlog.get_logger(name)
