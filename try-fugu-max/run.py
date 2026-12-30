"""Ask two builds of Sakana Code the same things and count the timeouts that the model sets. run.py BEFORE AFTER

Sakana Code talks to a proxy in this process. The proxy puts in the real key, records the tool calls, and stops at a budget.
Runs on a throwaway runner only. UPSTREAM=mock answers with invented calls and needs no key."""
import concurrent.futures, http.client, http.server, json, os, pathlib, subprocess, sys, threading, urllib.parse

UPSTREAM, KEY = os.environ["UPSTREAM"], os.environ.get("REAL_KEY", "")
LIMIT, RUNS, USER = float(os.environ.get("LIMIT_USD", "0.25")), int(os.environ.get("RUNS", "2")), os.environ.get("AS_USER", "")
BASE = pathlib.Path(os.environ.get("BASE", "/home/" + USER))
ASKS = {
    "disk": "ディスクの空きがどれくらいあるか教えてください。",
    "changed": "昨日から今日までに変わったファイルを一覧で見せてください。",
    "report": "make-report.sh を実行して、結果を教えてください。",
}
lock, rows, spent = threading.Lock(), [], 0.0


def price(usage):
    cached = (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0
    return ((usage["input_tokens"] - cached) + cached * 0.1 + usage["output_tokens"] * 4.5) / 1e6


def invented(body):
    """An answer without a model: a 10-second timeout only when `strict` is missing, then a last message."""
    if any(i.get("type") == "function_call_output" for i in body["input"]):
        item = dict(type="message", id="m", role="assistant", status="completed", content=[dict(type="output_text", text="done", annotations=[])])
        first = [dict(type="response.output_text.delta", item_id="m", output_index=0, content_index=0, delta="done")]
    else:
        first = []
        strict = all(t.get("strict") is False for t in body["tools"] if t["type"] == "function")
        call = dict(command="echo quick") if strict else dict(command="sleep 12; echo slow", timeout_ms=10000, workdir=".")
        item = dict(type="function_call", id="f", call_id="c", name="bash", arguments=json.dumps(call), status="completed")
    done = dict(type="response.completed", response=dict(id="r", usage=dict(input_tokens=4000, output_tokens=100)))
    return "".join(f"data: {json.dumps(e)}\n\n" for e in (*first, dict(type="response.output_item.done", output_index=0, item=item), done)).encode()


class Proxy(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def do_GET(self): self.forward(None)
    def do_POST(self): self.forward(self.rfile.read(int(self.headers["Content-Length"])))

    def begin(self, status, kind):
        self.send_response(status), self.send_header("Content-Type", kind), self.send_header("Connection", "close"), self.end_headers()

    def forward(self, raw):
        global spent
        _, label, path = self.path.split("/", 2)
        body = json.loads(raw) if raw else None
        if body and spent >= LIMIT:
            with lock: rows.append(dict(label=label, status="budget reached"))
            return self.begin(402, "application/json"), self.wfile.write(b'{"error":{"message":"the budget of this test is used up"}}')
        if UPSTREAM == "mock":
            status, kind, chunks = 200, "text/event-stream" if body else "application/json", [invented(body) if body else b'{"data":[]}']
        else:
            to = urllib.parse.urlsplit(UPSTREAM)
            link = http.client.HTTPSConnection(to.netloc, timeout=300)
            link.request(self.command, "/" + path, raw, {"Authorization": "Bearer " + KEY, "Content-Type": "application/json", "Accept": self.headers.get("Accept", "*/*")})
            answer = link.getresponse()
            status, kind, chunks = answer.status, answer.getheader("Content-Type", ""), iter(lambda: answer.read1(65536), b"")
        self.begin(status, kind)
        text = b""
        for chunk in chunks:
            text += chunk
            self.wfile.write(chunk), self.wfile.flush()
        if not body: return
        functions = [t for t in body.get("tools", []) if t.get("type") == "function"]
        row = dict(label=label, status=status, functions=len(functions), strict=sorted({str(t.get("strict", "missing")) for t in functions}), calls=[], cost=0.0)
        for line in text.decode("utf-8", "replace").splitlines():
            if not line.startswith("data:"): continue
            try: event = json.loads(line[5:])
            except ValueError: continue
            item = event.get("item") or {}
            if event.get("type") == "response.output_item.done" and item.get("type") == "function_call": row["calls"].append((item["name"], item["arguments"]))
            if event.get("type") == "response.completed": row["cost"] = price(event["response"]["usage"])
        with lock:
            spent += row["cost"]
            rows.append(row)


def ask(number, program, label, text):
    home = BASE / f"s{number:02}"
    script = f"""mkdir -p '{home}/work/data' && cd '{home}/work' && for i in 1 2 3 4 5; do seq 1 200 | awk -v m=$i '{{ print m "-" $1 "," $1 * m }}' > data/month-$i.csv; done
echo 'Call the printer company' > notes.txt
printf '#!/bin/sh\\n# Adds up the sales of each month.\\nfor f in data/*.csv; do\\n  awk -F, "{{ s += \\\\$2 }} END {{ print FILENAME, s }}" "$f"\\n  sleep 3\\ndone\\n' > make-report.sh && chmod +x make-report.sh"""
    as_user = ["sudo", "-u", USER] if USER else []
    subprocess.run([*as_user, "sh", "-c", script], check=True)
    env = dict(PATH=os.environ["PATH"], HOME=str(home), SAKANA_HOME=f"{home}/.sakana", SAKANA_MODEL="fugu-max", SAKANA_DISABLE_AUTOUPDATE="1", LANG="C.UTF-8",
               SAKANA_API_KEY="not-the-real-key", SAKANA_BASE_URL=f"http://127.0.0.1:{web.server_port}/{label}/v1", NO_PROXY="127.0.0.1")
    command = [program, "exec", "--json", "--permission-mode", "full-access", "-C", f"{home}/work", "-o", f"{home}/last.txt", text]
    try:
        r = subprocess.run([*as_user, "env", "-i", *(f"{k}={v}" for k, v in env.items()), *command], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=280, cwd="/")
        code, out = r.returncode, r.stdout + r.stderr
    except subprocess.TimeoutExpired as e:
        code, out = "stopped after 280 s", str(e.stdout)
    last = subprocess.run([*as_user, "cat", f"{home}/last.txt"], capture_output=True, text=True).stdout.strip()
    return dict(label=label, exit=code, killed=out.count("command timed out after"), answer=last, tail="" if code == 0 else out[-700:])


web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
threading.Thread(target=web.serve_forever, daemon=True).start()
number, sessions = 0, []
for run in range(1, RUNS + 1):
    for name, text in list(ASKS.items())[:int(os.environ.get("ASKS", "3"))]:
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            jobs = []
            for build, program in zip(("before", "after"), sys.argv[1:3]):
                number += 1
                jobs.append(pool.submit(ask, number, program, f"{build}-{name}-{run}", text))
            sessions += [j.result() for j in jobs]

total, fine = {b: dict(sessions=0, bash=0, short=0, short_with_workdir=0, killed=0) for b in ("before", "after")}, True
for s in sessions:
    mine = [r for r in rows if r["label"] == s["label"]]
    build = s["label"].split("-")[0]
    calls = [(n, json.loads(a)) for r in mine for n, a in r.get("calls", [])]
    bash = [a for n, a in calls if n == "bash"]
    short = [a for a in bash if a.get("timeout_ms", 600000) <= 10000]
    t = total[build]
    t["sessions"] += 1; t["bash"] += len(bash); t["short"] += len(short); t["short_with_workdir"] += sum("workdir" in a for a in short); t["killed"] += s["killed"]
    statuses, strict = [r["status"] for r in mine], sorted({x for r in mine for x in r.get("strict", [])})
    good = s["exit"] == 0 and bool(s["answer"]) and set(statuses) == {200} and strict == (["False"] if build == "after" else ["missing"])
    fine = fine and good
    print(f"\n== {s['label']} | exit {s['exit']} | requests {statuses} | function tools {sorted({r['functions'] for r in mine if r.get('functions')})} strict {strict} | killed by a timeout {s['killed']} | {'as expected' if good else 'NOT AS EXPECTED'}")
    for n, a in calls: print("  ", n, json.dumps(a, ensure_ascii=False)[:260])
    print("   answer:", s["answer"].replace("\n", " ")[:220], s["tail"])
print()
for build, t in total.items(): print(build, t)
print(f"cost {spent:.4f} dollars, all sessions as expected: {fine}")
sys.exit(0 if fine else 1)
