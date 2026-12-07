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
    # ruleid: no-broad-except
    try:
        work()
    except Exception as err:
        if err.args:
            raise
    # ruleid: no-broad-except
    try:
        work()
    except Exception as err:
        if err.args:
            raise RuntimeError("x") from err
        work()
    # ok: no-broad-except
    try:
        work()
    except Exception:
        work()
        raise
    for _ in range(2):
        # ruleid: no-broad-except
        try:
            work()
        except Exception:
            work()
