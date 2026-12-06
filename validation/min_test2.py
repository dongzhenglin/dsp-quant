print("MIN1")
import sqlite3, sys
from pathlib import Path
BASE = Path(__file__).resolve().parent.parent   # 项目根（不再依赖 CWD）
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR
print("MIN2")
con = sqlite3.connect(str(CACHE_DIR / "bars.db"))
print("MIN3")
