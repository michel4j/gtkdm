import logging
from . import colors

__all__ = ['log', 'create_logger', 'log_to_file', 'log_to_console', 'generate_subclasses']


class NullHandler(logging.Handler):
    """
    A do-nothing log handler.
    """

    def emit(self, record):
        pass


class ColoredConsoleHandler(logging.StreamHandler):
    """
    A colored console log handler
    """

    def format(self, record):
        msg = super(ColoredConsoleHandler, self).format(record)
        if record.levelno == logging.WARNING:
            msg = colors.color(msg, fg=202)
        elif record.levelno > logging.WARNING:
            msg = colors.color(msg, fg=196)
        elif record.levelno == logging.DEBUG:
            msg = colors.color(msg, fg=57)
        return msg


def create_logger(name='gtkdm.editor'):
    """
    Create a logger
    """
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    logger.addHandler(NullHandler())
    return logger


def add_log_handler(handler, level=logging.DEBUG):
    """
    Add a log handler.
    :param handler: handler instance
    :param level: logging level
    """
    handler.setLevel(level)
    if level == logging.DEBUG:
        formatter = logging.Formatter('%(asctime)s [%(name)s] %(message)s', '%b/%d %H:%M:%S')
    else:
        formatter = logging.Formatter('%(asctime)s %(message)s', '%b/%d %H:%M:%S')
    handler.setFormatter(formatter)
    logging.getLogger('').addHandler(handler)


def log_to_file(filename, level=logging.DEBUG):
    """
    Add a log handler which logs to a file.
    :param filename: log file name
    :param level: log level
    """
    file_handler = logging.FileHandler(filename)
    add_log_handler(file_handler, level=level)


def log_to_console(level=logging.DEBUG):
    """
    Add a log handler which logs to the console.
    :param level: log level
    """

    console = ColoredConsoleHandler()
    add_log_handler(console, level=level)


log = create_logger()


def generate_subclasses(cls):
    """ Generator of all a class's subclasses. """
    try:
        for sub in cls.__subclasses__():
            yield sub
            for sub in generate_subclasses(sub):
                yield sub
    except TypeError:
        return cls

