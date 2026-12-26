from .db import connect

def add_memory(content: str):
    clean = content.strip()
    if not clean:
        return
    with connect() as c:
        c.execute("INSERT INTO memories(content) VALUES (?)", (clean,))

def retrieve_memories(query: str, limit: int = 5):
    # استرجاع نصي أولي؛ سيتم استبداله لاحقاً ببحث دلالي محلي.
    words = [w for w in query.split() if len(w) > 2][:8]
    with connect() as c:
        rows = c.execute("SELECT content FROM memories ORDER BY id DESC LIMIT 100").fetchall()
    scored = []
    for row in rows:
        content = row["content"]
        score = sum(1 for w in words if w.lower() in content.lower())
        if score:
            scored.append((score, content))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in scored[:limit]]
