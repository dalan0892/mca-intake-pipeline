from decimal import Decimal


def examples(raw):
    # ruleid: no-float-money, no-float-in-money-code
    a = Decimal(0.1)
    # ruleid: no-float-money, no-float-in-money-code
    b = Decimal(float(raw))
    # ruleid: no-float-in-money-code
    c = float(raw)
    # ok: no-float-money, no-float-in-money-code
    d = Decimal("0.10")
    # ok: no-float-money, no-float-in-money-code
    e = Decimal(raw)
    return a, b, c, d, e
