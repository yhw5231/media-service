import io
import re
import sys

path = r"D:\NET\ai\media-service\tvstrings.txt"
pat = re.compile(sys.argv[1], re.I)
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 60
seen = set()
out = []
with io.open(path, encoding="utf-8", errors="replace") as f:
    for line in f:
        line = line.replace("\x00", "").strip()
        if len(line) > 200:
            continue
        if pat.search(line) and line not in seen:
            seen.add(line)
            out.append(line)
for x in out[:limit]:
    print(x)
print(f"--- total {len(out)} ---")
