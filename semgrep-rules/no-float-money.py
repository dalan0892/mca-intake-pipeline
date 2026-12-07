from decimal import Decimal


def examples(raw):
    # ruleid: no-float-money, no-float-in-money-code
    a = Decimal(0.1)
    # ruleid: no-float-money, no-float-in-money-code
    b = Decimal(float(raw))
    # ruleid: no-float-in-money-code
    c = float(raw)
    # ruleid: no-float-money, no-float-in-money-code
    f = Decimal(1e-3)
    # ruleid: no-float-money, no-float-in-money-code
    g = Decimal(.1)
    # ruleid: no-float-in-money-code
    h = 2.5
    # ruleid: no-float-money, no-float-in-money-code
    j = Decimal(1_000.50)
    # ruleid: no-float-in-money-code
    k = 1e1_0
    # ok: no-float-money, no-float-in-money-code
    m = 1_000
    # ok: no-float-money, no-float-in-money-code
    i = 10
    # ok: no-float-money, no-float-in-money-code
    d = Decimal("0.10")
    # ok: no-float-money, no-float-in-money-code
    e = Decimal(raw)
    return a, b, c, d, e, f, g, h, i, j, k, m
