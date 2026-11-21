"""Print all questions of the newest ready quiz for each given source filename. Run in backend container."""
import json, sqlite3, sys, os
db = sqlite3.connect(os.environ.get("DB_PATH", "/data/quizmaster.db")); db.row_factory = sqlite3.Row
for fn in sys.argv[1:]:
    q = db.execute("SELECT id FROM quizzes WHERE source_filename=? AND status='ready' ORDER BY rowid DESC", (fn,)).fetchone()
    print("==", fn)
    for r in db.execute("SELECT * FROM questions WHERE quiz_id=? ORDER BY number", (q["id"],)):
        hints = [h["text"] for h in db.execute("SELECT text FROM hints WHERE question_id=? ORDER BY level", (r["id"],))]
        print(r["number"], r["text"], "| opts", json.loads(r["options"]), "| ans", r["correct_index"], "| loc", r["source_location"], "\n    QUOTE:", r["source_quote"], "\n    HINTS:", hints)
