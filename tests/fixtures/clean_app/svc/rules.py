STEP = 15
MAX_MINUTES = 240


def valid_length(minutes: int) -> bool:
    return 0 < minutes <= MAX_MINUTES and minutes % STEP == 0
