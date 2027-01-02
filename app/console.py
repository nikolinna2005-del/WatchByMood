"""Помощна функция за изписване на кирилица в конзолата."""

import sys


def use_utf8_output() -> None:
    """Превключва stdout и stderr на UTF-8, когато това е възможно.

    В IDE, тестове или при пренасочване потокът може да е None или да няма
    reconfigure(). Тогава го оставяме както е: скриптът пак трябва да работи.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
