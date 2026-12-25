# -*- coding: utf-8 -*-
"""Файловое логирование ProMaster — схема как в Рекламации:
logs/app.log (общий) + logs/error.log (ошибки).
Формат: YYYY-MM-DD HH:MM:SS [LEVEL] logger: message
"""
import logging
import os
from logging.handlers import RotatingFileHandler

_LOGGER_SET = False


def _default_base():
    return os.path.dirname(os.path.abspath(__file__))


def setup_file_logging(base_dir=None, max_bytes=2_000_000, backup_count=5):
    """Инициализация один раз. Пишет в <base>/logs/app.log и error.log."""
    global _LOGGER_SET
    if _LOGGER_SET:
        return logging.getLogger('app')
    base = base_dir or _default_base()
    log_dir = os.path.join(base, 'logs')
    try:
        os.makedirs(log_dir, exist_ok=True)
    except Exception:
        pass

    fmt = logging.Formatter('%(asctime)s [%(levelname)s] %(name)s: %(message)s')
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    app_h = RotatingFileHandler(os.path.join(log_dir, 'app.log'), maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8')
    app_h.setLevel(logging.INFO)
    app_h.setFormatter(fmt)
    root.addHandler(app_h)

    err_h = RotatingFileHandler(os.path.join(log_dir, 'error.log'), maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8')
    err_h.setLevel(logging.ERROR)
    err_h.setFormatter(fmt)
    root.addHandler(err_h)

    # в консоль (если есть)
    try:
        ch = logging.StreamHandler()
        ch.setLevel(logging.INFO)
        ch.setFormatter(fmt)
        root.addHandler(ch)
    except Exception:
        pass

    _LOGGER_SET = True
    log = logging.getLogger('app')
    log.info('Логирование инициализировано')
    return log


def log_info(msg, name='app'):
    logging.getLogger(name).info(msg)


def log_error(msg, name='app'):
    logging.getLogger(name).error(msg)


def log_warning(msg, name='app'):
    logging.getLogger(name).warning(msg)


def read_log_tail(filename='app.log', lines=200, base_dir=None):
    """Последние N строк лога (читает хвост без загрузки гигантского файла в RAM)."""
    base = base_dir or _default_base()
    path = os.path.join(base, 'logs', os.path.basename(filename))
    if not os.path.exists(path):
        return []
    try:
        n = max(1, int(lines))
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            if size == 0:
                return []
            chunk = min(size, max(65536, n * 256))
            f.seek(size - chunk)
            data = f.read().decode('utf-8', errors='ignore')
        all_lines = data.splitlines()
        if chunk < size and all_lines:
            all_lines = all_lines[1:]
        return all_lines[-n:]
    except Exception:
        return []


def log_file_path(filename='app.log', base_dir=None):
    base = base_dir or _default_base()
    return os.path.join(base, 'logs', os.path.basename(filename))
