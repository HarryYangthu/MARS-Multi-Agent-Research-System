import os


def workbench_stopping() -> bool:
    """The packaged launcher shares its local stop request with every web worker."""
    marker = os.environ.get("MARS_WORKBENCH_CONTROL")
    if not marker:
        return False
    try:
        return os.stat(marker).st_size > 0
    except FileNotFoundError:
        return True
