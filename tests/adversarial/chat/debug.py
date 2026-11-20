import sys, os
sys.path.insert(0, "/srv")
from app import ai
from app.ai import llm
ai.init("/tmp/qa.db")
orig = llm._parse_json
def p(c):
    print("RAW_CONTENT:", repr(c)[:600]); r = orig(c); print("PARSED:", r); return r
llm._parse_json = p
import sqlite3
print("model:", llm.model())
try: print(ai.chat_reply("dbg", "deadpan", "/qa/cells.txt", "txt", "What do mitochondria do?"))
except Exception as e: print("ERR", e)
c = sqlite3.connect("/tmp/qa.db")
print(c.execute("select status,count(*) from ai_calls group by status").fetchall())
