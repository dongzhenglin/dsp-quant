import sys
try:
    import baostock as bs
    lg = bs.login()
    ok = (str(lg.error_code) == "0")
    try: bs.logout()
    except Exception: pass
except Exception:
    ok = False
sys.exit(0 if ok else 1)
