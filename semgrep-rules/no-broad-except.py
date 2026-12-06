def examples(work):
    # ruleid: no-broad-except
    try:
        work()
    except Exception:
        pass
    # ruleid: no-broad-except
    try:
        work()
    except BaseException as err:
        print(err)
    # ok: no-broad-except
    try:
        work()
    except Exception as err:
        raise RuntimeError("work failed") from err
    # ok: no-broad-except
    try:
        work()
    except ValueError:
        pass
