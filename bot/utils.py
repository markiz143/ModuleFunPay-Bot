def pluralize_days(n: int | None) -> str:
    if n is None:
        return "∞"
    if n % 100 in (11, 12, 13, 14):
        return f"{n} дней"
    elif n % 10 == 1:
        return f"{n} день"
    elif n % 10 in (2, 3, 4):
        return f"{n} дня"
    else:
        return f"{n} дней"


def pluralize_hours(n: int) -> str:
    if n % 100 in (11, 12, 13, 14):
        return f"{n} часов"
    if n % 10 == 1:
        return f"{n} час"
    if n % 10 in (2, 3, 4):
        return f"{n} часа"
    return f"{n} часов"


def pluralize_people(n: int) -> str:
    return f"{n} чел."
